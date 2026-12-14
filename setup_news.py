#!/usr/bin/env python3
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import loose_interviews
import timestamp_vo

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W_NS}
R_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
R_NS_MAP = {"r": R_NS}

# Strip a leading date-like parenthesis block, e.g.:
# "(0312)Title.docx" -> "Title.docx"
# "（2026-03-12）Title.docx" -> "Title.docx"
LEADING_DATE_PAREN_RE = re.compile(
    r"^\s*[（(]\s*[\d]{2,8}(?:[-/.][\d]{1,2}){0,2}\s*[）)]\s*"
)
LEADING_DATE_PLAIN_RE = re.compile(
    r"^\s*[\d]{4,8}(?:[-/.][\d]{1,2}){0,2}\s*(?=[\u4e00-\u9fffA-Za-z_])"
)
TRAILING_DATE_PAREN_RE = re.compile(
    r"\s*[（(]\s*[\d]{1,8}(?:[-/.][\d]{1,2}){0,2}\s*[）)]\s*$"
)
EN_NAME_HINT_RE = re.compile(
    r'^[\s\d.,，．。:：;；!?！？~\-–—秒分]*'
    r'([A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ][A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ.\s"“”\'‘’\-]*[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ])'
    r'(?:\s*[\u4e00-\u9fff].*)?$'
)
EN_NAME_VALUE_RE = re.compile(
    r"[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ][A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ.\s\"'“”‘’\-]*[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ.]"
    r"(?:\s+\d+(?:st|nd|rd|th))?",
    re.IGNORECASE,
)
SOUND_BITE_PREFIX_RE = re.compile(
    r"^\s*(?:\d{1,3}\s*[秒分]\s*)?SB\s*[:：\-]?\s*"
)
CUE_PAREN_PREFIX_RE = re.compile(r"^\s*[（(][^（）()]*[）)]\s*(.+?)\s*$")
NUMBERED_PAREN_NAME_RE = re.compile(
    r"^\s*\d+\s*[（(]\s*([^（）()]+?)\s*[）)]\s*$"
)
EN_PHRASE_RE = re.compile(
    r"[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ][A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ.'’‘\-]*"
    r"(?:\s+(?:[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ][A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ.'’‘\-]*|\d+(?:st|nd|rd|th)))*",
    re.IGNORECASE,
)
NAME_TITLE_RE = re.compile(r"^(?:Mr|Ms|Mrs|Miss|Dr|Prof)\.?\b", re.IGNORECASE)
ORG_HINT_RE = re.compile(
    r"\b(?:School|University|College|Institute|Campus|Hospital|Foundation)\b",
    re.IGNORECASE,
)
ROLE_PHRASE_RE = re.compile(
    r"\b(?:Director|Department|Region|Province|Chairman|President|Senator|Minister|Mayor|Governor|Executive|Officer)\b",
    re.IGNORECASE,
)
ROLE_TITLE_START_RE = re.compile(
    r"\b(?:Executive\s+Director|Director|Chairman|President|Senator|Minister|Mayor|Governor|Officer)\b",
    re.IGNORECASE,
)
NON_NAME_CUE_TOKENS = {
    "OS",
    "VO",
    "SOT",
    "NAT",
    "NATSOT",
    "SB",
    "CG",
    "PKG",
}
URL_RE = re.compile(r"https?://[^\s<>()\"']+")
YOUTUBE_ID_RE = re.compile(
    r'\\"?YTID\\"?\s*:\s*\\"?([A-Za-z0-9_-]{11})\\"?'
)
NEWS_ID_RE = re.compile(r'\\"?NewsID\\"?\s*:\s*(\d+)')
NEWS_JSON_RE = re.compile(r"var\s+(?:newsJson|popupNews)\s*=\s*'([^\r\n]*)")


def strip_sound_bite_prefix(text: str) -> str:
    return SOUND_BITE_PREFIX_RE.sub("", text, count=1)


def pick_best_english_phrase(text: str) -> str:
    phrases = [p.strip().rstrip(" .,;:-") for p in EN_PHRASE_RE.findall(text)]
    phrases = [p for p in phrases if p]
    if not phrases:
        return ""

    def score(phrase: str) -> tuple[int, int]:
        words = len(phrase.split())
        rank = 0
        if NAME_TITLE_RE.match(phrase):
            rank += 3
        if words >= 2:
            rank += 2
        if ORG_HINT_RE.search(phrase):
            rank -= 2
        return (rank, words)

    return max(phrases, key=score)


def extract_name_from_cue_segment(text: str) -> str:
    cue = strip_sound_bite_prefix(text).strip()
    if not cue:
        return ""

    # Heuristic 0: cues often look like "<name>, <role/title/location>".
    if "," in cue or "，" in cue:
        left, right = [part.strip() for part in re.split(r"[,，]", cue, maxsplit=1)]
        if ROLE_PHRASE_RE.fullmatch(left):
            best_right = pick_best_english_phrase(right)
            if looks_like_english_name(best_right):
                return best_right
        if left:
            best_left = pick_best_english_phrase(left)
            if looks_like_english_name(best_left):
                return best_left

    # Heuristic 1: if cue has double spaces, tail often carries the person's name.
    if re.search(r"\s{2,}", cue):
        normalized_cue = re.sub(r"\s+", " ", cue)
        if (
            not has_cjk(cue)
            and not ROLE_TITLE_START_RE.search(cue)
            and looks_like_english_name(normalized_cue)
        ):
            return normalized_cue

        tail = re.split(r"\s{2,}", cue)[-1].strip()
        if tail:
            best_tail = pick_best_english_phrase(tail)
            if looks_like_english_name(best_tail):
                return best_tail

    # Heuristic 2: if Chinese role text appears, name is often after it.
    if re.search(r"[\u4e00-\u9fff]", cue):
        tail_after_cjk = re.split(r"[\u4e00-\u9fff]+", cue)[-1].strip()
        if tail_after_cjk:
            best_tail = pick_best_english_phrase(tail_after_cjk)
            if looks_like_english_name(best_tail):
                return best_tail

    role_start = ROLE_TITLE_START_RE.search(cue)
    if role_start:
        before_role = cue[: role_start.start()].strip()
        best_before_role = pick_best_english_phrase(before_role)
        if looks_like_english_name(best_before_role):
            return best_before_role

    best = pick_best_english_phrase(cue)
    if looks_like_english_name(best):
        return best
    return ""


def extract_docx_paragraphs(docx_path: Path) -> list[str]:
    with zipfile.ZipFile(docx_path) as zf:
        xml = zf.read("word/document.xml")
    root = ET.fromstring(xml)

    paragraphs: list[str] = []
    for para in root.findall(".//w:p", NS):
        texts = [t.text or "" for t in para.findall(".//w:t", NS)]
        text = "".join(texts)
        if text.strip():
            paragraphs.append(text.strip())
        else:
            paragraphs.append("")
    return paragraphs


def extract_docx_hyperlink_urls(docx_path: Path) -> list[str]:
    with zipfile.ZipFile(docx_path) as zf:
        try:
            rels_xml = zf.read("word/_rels/document.xml.rels")
        except KeyError:
            return []

    root = ET.fromstring(rels_xml)
    urls: list[str] = []
    for rel in root.findall(".//r:Relationship", R_NS_MAP):
        target = (rel.get("Target") or "").strip()
        target_mode = (rel.get("TargetMode") or "").strip()
        if target_mode.lower() != "external":
            continue
        if target.lower().startswith(("http://", "https://")):
            urls.append(target)
    return urls


def body_lines_after_marker(lines: list[str], marker: str = "<") -> list[str]:
    start_idx = 0
    for idx, line in enumerate(lines):
        if line.rstrip().endswith(marker):
            start_idx = idx + 1
            break

    body = lines[start_idx:]
    while body and not body[0].strip():
        body = body[1:]
    if body and URL_RE.fullmatch(body[0].strip()):
        body = body[1:]
        while body and not body[0].strip():
            body = body[1:]
    while body and not body[-1].strip():
        body = body[:-1]
    while body and body[-1].strip() in {"<", ">"}:
        body = body[:-1]
        while body and not body[-1].strip():
            body = body[:-1]
    return body


def normalize_filename(name: str) -> str:
    stem = Path(name).stem
    suffix = Path(name).suffix
    cleaned_stem = LEADING_DATE_PAREN_RE.sub("", stem).strip()
    cleaned_stem = LEADING_DATE_PLAIN_RE.sub("", cleaned_stem).strip()
    cleaned_stem = TRAILING_DATE_PAREN_RE.sub("", cleaned_stem).strip()
    if not cleaned_stem:
        return name
    return f"{cleaned_stem}{suffix}"


def find_first_url_in_lines(lines: list[str]) -> str:
    for line in lines:
        match = URL_RE.search(line)
        if not match:
            continue
        return match.group(0).rstrip(".,;:!?)）]}")
    return ""


def warn_if_source_url_missing(source_url: str) -> bool:
    if source_url:
        return False
    print(
        "[warn] source URL not found; video download and VO timestamping skipped",
        file=sys.stderr,
    )
    return True


def copy_to_clipboard(text: str, copy_cmd: str = "wl-copy") -> bool:
    try:
        subprocess.run([copy_cmd], input=(text + "\n").encode("utf-8"), check=True)
        return True
    except (FileNotFoundError, subprocess.CalledProcessError):
        return False


def extract_youtube_url_from_daai_html(
    html_text: str,
    news_id: str | None = None,
) -> str:
    news_objects = NEWS_JSON_RE.findall(html_text)
    candidates = news_objects or [html_text]
    for candidate in candidates:
        if news_id:
            id_match = NEWS_ID_RE.search(candidate)
            if not id_match or id_match.group(1) != news_id:
                continue
        youtube_match = YOUTUBE_ID_RE.search(candidate)
        if youtube_match:
            return f"https://www.youtube.com/watch?v={youtube_match.group(1)}"
    return ""


def resolve_youtube_url(source_url: str, timeout: float = 30.0) -> str:
    hostname = (urllib.parse.urlparse(source_url).hostname or "").lower()
    if hostname == "youtu.be" or hostname == "youtube.com" or hostname.endswith(
        ".youtube.com"
    ):
        return source_url
    if hostname != "daai.tv" and not hostname.endswith(".daai.tv"):
        return ""

    request = urllib.request.Request(
        source_url,
        headers={"User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            html_text = response.read().decode("utf-8", errors="replace")
    except (OSError, urllib.error.URLError) as error:
        raise RuntimeError(f"failed to load Da Ai page: {error}") from error

    path_parts = urllib.parse.urlparse(source_url).path.rstrip("/").split("/")
    news_id = path_parts[-1] if path_parts[-1].isdigit() else None
    youtube_url = extract_youtube_url_from_daai_html(html_text, news_id=news_id)
    if not youtube_url:
        raise RuntimeError("Da Ai page does not contain a YouTube video ID")
    return youtube_url


def build_youtube_download_command(
    youtube_url: str,
    workspace: Path,
    format_selector: str | None = None,
    temp_directory: Path | None = None,
    cookies_path: Path | None = None,
    player_clients: str = "mweb,tv,web_safari",
    use_token_provider: bool = True,
) -> list[str]:
    token_script = (
        Path.home()
        / ".local/share/bgutil-ytdlp-pot-provider/server/build/generate_once.js"
    )
    command = [
        "yt-dlp",
        "--no-playlist",
        "--js-runtimes",
        "node",
    ]
    if use_token_provider:
        command.extend(
            [
                "--extractor-args",
                f"youtubepot-bgutilscript:script_path={token_script}",
            ]
        )
    command.extend(
        ["--extractor-args", f"youtube:player_client={player_clients}"]
    )
    if cookies_path is not None:
        command.extend(["--cookies", str(cookies_path)])
    if format_selector:
        command.extend(["--format", format_selector])
    command.extend(["--paths", str(workspace)])
    if temp_directory is not None:
        command.extend(["--paths", f"temp:{temp_directory}"])
    command.append(youtube_url)
    return command


def youtube_video_id(youtube_url: str) -> str:
    parsed = urllib.parse.urlparse(youtube_url)
    if parsed.hostname == "youtu.be":
        return parsed.path.strip("/")
    return urllib.parse.parse_qs(parsed.query).get("v", [""])[0]


def find_downloaded_youtube_video(workspace: Path, youtube_url: str) -> Path:
    video_id = youtube_video_id(youtube_url)
    candidates = sorted(
        path
        for path in workspace.iterdir()
        if path.is_file()
        and f"[{video_id}]" in path.name
        and path.suffix.lower() in {".mkv", ".mov", ".mp4", ".webm"}
    )
    if not candidates:
        raise RuntimeError(f"downloaded YouTube video not found for ID: {video_id}")
    return candidates[-1]


def find_existing_workspace_video(workspace: Path) -> Path | None:
    candidates = sorted(
        path
        for path in workspace.iterdir()
        if path.is_file()
        and path.suffix.lower() in {".mkv", ".mov", ".mp4", ".webm"}
    )
    return candidates[0] if len(candidates) == 1 else None


def download_youtube_video(youtube_url: str, workspace: Path) -> Path:
    if not shutil.which("yt-dlp"):
        raise RuntimeError("required program not found in PATH: yt-dlp")
    temp_directory = Path(
        tempfile.mkdtemp(prefix=".setup-news-download-", dir=workspace)
    )
    configured_cookies = Path.home() / ".config/yt-dlp/youtube-cookies.txt"
    cookies_path = configured_cookies if configured_cookies.is_file() else None
    try:
        try:
            subprocess.run(
                build_youtube_download_command(
                    youtube_url,
                    workspace,
                    temp_directory=temp_directory,
                    cookies_path=cookies_path,
                ),
                check=True,
            )
        except subprocess.CalledProcessError:
            print("[youtube] Best-quality download failed; retrying format 18")
            try:
                subprocess.run(
                    build_youtube_download_command(
                        youtube_url,
                        workspace,
                        format_selector="18",
                        temp_directory=temp_directory,
                        cookies_path=cookies_path,
                        player_clients="android",
                        use_token_provider=False,
                    ),
                    check=True,
                )
            except subprocess.CalledProcessError as error:
                if cookies_path is None:
                    raise RuntimeError(
                        "YouTube rejected the unauthenticated download. Export "
                        "logged-in YouTube cookies in Netscape format to "
                        f"{configured_cookies} and retry."
                    ) from error
                raise
    finally:
        shutil.rmtree(temp_directory, ignore_errors=True)
    return find_downloaded_youtube_video(workspace, youtube_url)


def download_and_timestamp_video(
    youtube_url: str,
    workspace: Path,
    body_path: Path,
    *,
    existing_video: Path | None = None,
) -> Path:
    if body_path.exists() and not body_has_vo(body_path):
        return existing_video or download_youtube_video(youtube_url, workspace)
    timestamp_vo.require_transcription_dependencies()
    video_path = existing_video or download_youtube_video(youtube_url, workspace)
    timestamp_vo.timestamp_body(body_path, video_path)
    return video_path


def body_has_vo(body_path: Path) -> bool:
    body = body_path.read_text(encoding="utf-8")
    if loose_interviews.normalize(body.splitlines()).detected:
        return False
    return bool(timestamp_vo.extract_vo_passages(body))


def extract_english_name_hint(text: str) -> str:
    def finalize_name(name: str) -> str:
        cleaned = (
            unicodedata.normalize("NFKC", name)
            .replace("“", '"')
            .replace("”", '"')
            .replace("‘", "'")
            .replace("’", "'")
            .strip()
        )
        return cleaned if looks_like_english_name(cleaned) else ""

    stripped = unicodedata.normalize("NFKC", text).strip()
    if not stripped:
        return ""

    numbered_name_match = NUMBERED_PAREN_NAME_RE.match(stripped)
    if numbered_name_match:
        candidate = extract_name_from_cue_segment(numbered_name_match.group(1))
        return finalize_name(candidate)

    # Support lines that start with one/more parenthesized cues, even if text follows.
    # Example: "(17．Gayansa嘉彥薩)紫衣"
    leading_chunks_match = re.match(r"^\s*(?:[（(][^（）()]*[）)]\s*)+", stripped)
    if leading_chunks_match:
        for chunk in re.findall(r"[（(]([^（）()]*)[）)]", leading_chunks_match.group(0)):
            candidate = extract_name_from_cue_segment(chunk.strip())
            if candidate.isupper() and len(candidate) <= 3:
                continue
            if ORG_HINT_RE.search(candidate):
                continue
            if looks_like_english_name(candidate):
                return finalize_name(candidate)

    if stripped[0] in {"(", "（"} and stripped[-1] in {")", "）"}:
        # Prefer chunk parsing first; it handles composite cues and mixed CJK/English better.
        chunks = re.findall(r"[（(]([^（）()]*)[）)]", stripped)
        for chunk in chunks:
            candidate = extract_name_from_cue_segment(chunk.strip())
            if candidate.isupper() and len(candidate) <= 3:
                continue
            if ORG_HINT_RE.search(candidate):
                continue
            if looks_like_english_name(candidate):
                return finalize_name(candidate)

        inner = strip_sound_bite_prefix(stripped[1:-1].strip())
        match = EN_NAME_HINT_RE.match(inner)
        if match:
            name = extract_name_from_cue_segment(match.group(1).strip())
            if not name:
                name = match.group(1).strip().rstrip(" .,;:-")
            return finalize_name(name)

    # Support cues like "(13) Rabina" where name follows a parenthesized timing.
    prefix_match = CUE_PAREN_PREFIX_RE.match(stripped)
    if prefix_match:
        name = extract_name_from_cue_segment(prefix_match.group(1).strip())
        if not name:
            name = prefix_match.group(1).strip().rstrip(" .,;:-")
        return finalize_name(name)
    return ""


def looks_like_english_name(text: str) -> bool:
    candidate = unicodedata.normalize("NFKC", text).strip()
    if not candidate:
        return False
    if " of " in candidate.lower() and ROLE_PHRASE_RE.search(candidate):
        return False
    compact_upper = re.sub(r"[^A-Za-z]", "", candidate).upper()
    if compact_upper in NON_NAME_CUE_TOKENS:
        return False
    # Reject short all-caps cue codes like "OS", "VO", etc.
    if compact_upper and candidate == candidate.upper():
        if len(compact_upper) <= 3 and " " not in candidate:
            return False
    return bool(EN_NAME_VALUE_RE.fullmatch(candidate))


def has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def next_non_empty_line(lines: list[str], idx: int) -> str:
    for i in range(idx + 1, len(lines)):
        s = lines[i].strip()
        if s:
            return s
    return ""


def split_label_name(label: str) -> tuple[str, str]:
    if "｜" in label:
        return tuple(part.strip() for part in label.split("｜", 1))
    if "|" in label:
        return tuple(part.strip() for part in label.split("|", 1))

    parts = re.split(r"\s{2,}", label, maxsplit=1)
    if len(parts) == 2:
        left, right = [part.strip() for part in parts]
        if has_cjk(left) and (has_cjk(right) or looks_like_english_name(right)):
            return left, right

    return label.strip(), ""


def normalize_super_label(label: str) -> str:
    normalized = (
        unicodedata.normalize("NFKC", label)
        .replace("│", "｜")
        .replace("|", "｜")
        .strip()
        .rstrip("｜:：")
        .rstrip()
    )
    role, name = split_label_name(normalized)
    if name:
        return f"{role}｜{name}"
    return normalized


def looks_like_named_super_label(text: str) -> bool:
    candidate = text.strip().replace("│", "｜")
    if not candidate.endswith("//"):
        return False
    label = candidate[:-2].rstrip()
    role, name = split_label_name(label)
    return bool(role and name and ("｜" in label or "|" in label))


def normalize_voice_only_super_header(text: str) -> str:
    stripped = text.strip()
    if not stripped.endswith("//"):
        return text
    fields = [field.strip() for field in re.split(r"\s{2,}", stripped[:-2])]
    if len(fields) != 3 or fields[0] != "聲音" or not all(fields):
        return text
    return "｜".join(fields) + "//"


def detect_people_entries(lines: list[str]) -> list[dict[str, str]]:
    seen: set[str] = set()
    entries: list[dict[str, str]] = []
    pending_english_names: list[str] = []
    in_super = False
    consumed_super_header = False
    multiline_cue_end = -1

    for idx, line in enumerate(lines):
        if idx <= multiline_cue_end:
            continue
        s = normalize_voice_only_super_header(line).strip()
        if not s:
            continue

        if s.startswith(("(", "（")) and not s.endswith((")", "）")):
            closing_index = next(
                (
                    following
                    for following in range(idx + 1, len(lines))
                    if lines[following].strip().endswith((")", "）"))
                ),
                None,
            )
            if closing_index is not None and not any(
                lines[between].strip() == "/*SUPER:"
                for between in range(idx + 1, closing_index + 1)
            ):
                closing = "）" if s.startswith("（") else ")"
                english_name = extract_english_name_hint(s + closing)
                if not english_name:
                    english_name = extract_english_name_hint(
                        " ".join(
                            lines[part].strip()
                            for part in range(idx, closing_index + 1)
                        )
                    )
                if english_name:
                    pending_english_names.append(english_name)
                    multiline_cue_end = closing_index
                    continue

        english_name = extract_english_name_hint(s)
        if english_name:
            pending_english_names.append(english_name)
            continue
        if looks_like_english_name(s) and next_non_empty_line(lines, idx) == "/*SUPER:":
            pending_english_names.append(s.strip())
            continue

        if s == "/*SUPER:":
            in_super = True
            consumed_super_header = False
            continue

        if not in_super:
            continue

        if s.startswith("*/"):
            in_super = False
            consumed_super_header = False
            continue

        if consumed_super_header and not looks_like_named_super_label(s):
            continue

        label = s
        if label.endswith("//"):
            label = label[:-2].rstrip()
        label = label.rstrip("｜|:：").rstrip()
        label = normalize_super_label(label)
        if not label:
            consumed_super_header = True
            continue
        left, right = split_label_name(label)
        if right and looks_like_english_name(right) and not has_cjk(left):
            consumed_super_header = True
            continue
        if label in seen:
            # Duplicate label blocks (same person repeated later) should not leak
            # their nearest cue into the next distinct SUPER entry.
            if pending_english_names:
                pending_english_names.pop()
            consumed_super_header = True
            continue

        seen.add(label)
        # Use the most recent cue nearest to this SUPER block.
        right_name = ""
        _, right = split_label_name(label)
        if looks_like_english_name(right):
            right_name = right
        elif looks_like_english_name(label):
            right_name = label

        if pending_english_names and right_name:
            pending_english_names.pop()
            name_en = right_name
        else:
            name_en = pending_english_names.pop() if pending_english_names else ""
        if not name_en:
            name_en = right_name
        entries.append({"label": label, "name_en": name_en.strip()})
        consumed_super_header = True
    return entries


def find_super_labels_missing_english_names(lines: list[str]) -> list[str]:
    return [
        entry["label"]
        for entry in detect_people_entries(lines)
        if not entry["name_en"] and bool(split_label_name(entry["label"])[1])
    ]


def render_body_txt(lines: list[str]) -> str:
    if not lines:
        return ""
    return "\n".join(normalize_voice_only_super_header(line) for line in lines) + "\n"


def prepare_body_lines(lines: list[str]) -> list[str]:
    return loose_interviews.normalize(lines).lines


def prepare_news_lines(lines: list[str]) -> tuple[list[str], list[str]]:
    normalized = loose_interviews.normalize(lines)
    if normalized.detected:
        return list(lines), normalized.lines
    return normalized.lines, normalized.lines


def render_meta_txt(lines: list[str]) -> str:
    people_entries = detect_people_entries(lines)
    out: list[str] = [
        "TITLE:",
        "",
        "OVERVIEW:",
        "",
    ]
    if people_entries:
        out.append("PEOPLE:")
        out.append("")
        for idx, entry in enumerate(people_entries):
            label = entry["label"].strip()
            name_en = entry["name_en"].strip()
            rendered_label = label

            left, right = split_label_name(label)
            if looks_like_english_name(right) and has_cjk(left):
                rendered_label = left
                if not name_en:
                    name_en = right
            elif has_cjk(left) and has_cjk(right):
                rendered_label = f"{left}｜{right}"

            out.append(rendered_label)
            if name_en:
                out.append(name_en)
            if idx < len(people_entries) - 1:
                out.append("")
    return "\n".join(out).rstrip() + "\n"


def safe_write(path: Path, content: str, force: bool) -> None:
    if path.exists() and not force:
        raise FileExistsError(f"Refusing to overwrite existing file: {path}")
    path.write_text(content, encoding="utf-8")


def move_or_copy(src: Path, dst: Path, keep_original: bool) -> None:
    if src.resolve() == dst.resolve():
        return
    if keep_original:
        shutil.copy2(src, dst)
    else:
        shutil.move(src, dst)


def run(args: argparse.Namespace) -> int:
    input_value = args.input
    if not input_value:
        cwd_docx = sorted(Path.cwd().glob("*.docx"))
        if len(cwd_docx) != 1:
            print(
                f"[error] expected exactly one .docx in current directory, found {len(cwd_docx)}",
                file=sys.stderr,
            )
            print(
                "[info] pass input explicitly: setup-news /path/to/file.docx",
                file=sys.stderr,
            )
            return 1
        input_path = cwd_docx[0].resolve()
    else:
        input_path = Path(input_value).expanduser().resolve()
    if not input_path.exists():
        print(f"[error] input file not found: {input_path}", file=sys.stderr)
        return 1
    if input_path.suffix.lower() != ".docx":
        print(f"[error] input must be a .docx file: {input_path}", file=sys.stderr)
        return 1

    workspace = Path(args.workspace).expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    normalized_name = normalize_filename(input_path.name)
    normalized_input_path = input_path
    if normalized_name != input_path.name:
        candidate = input_path.with_name(normalized_name)
        if candidate.exists() and candidate != input_path:
            # If normalized target already exists, reuse it instead of failing.
            normalized_input_path = candidate
        else:
            input_path.rename(candidate)
            normalized_input_path = candidate

    target_docx = workspace / normalized_name
    same_target = (
        target_docx.exists()
        and normalized_input_path.exists()
        and target_docx.resolve() == normalized_input_path.resolve()
    )
    if target_docx.exists() and not args.force and not same_target:
        print(f"[error] target docx already exists: {target_docx}", file=sys.stderr)
        return 1

    move_or_copy(normalized_input_path, target_docx, keep_original=args.keep_original)

    paragraphs = extract_docx_paragraphs(target_docx)
    first_url = find_first_url_in_lines(paragraphs)
    source_lines = body_lines_after_marker(paragraphs)
    body_lines, meta_lines = prepare_news_lines(source_lines)
    if not first_url:
        docx_urls = extract_docx_hyperlink_urls(target_docx)
        first_url = docx_urls[0] if docx_urls else ""
    body_txt = workspace / "body.txt"
    meta_txt = workspace / "meta.txt"
    safe_write(body_txt, render_body_txt(body_lines), force=args.force)
    safe_write(meta_txt, render_meta_txt(meta_lines), force=args.force)

    print(f"[created] {target_docx.name}")
    print(f"[created] {body_txt.name}")
    print(f"[created] {meta_txt.name}")
    for label in find_super_labels_missing_english_names(meta_lines):
        print(f"[warn] SUPER missing English name: {label}", file=sys.stderr)

    manual_video_value = getattr(args, "video", "")
    manual_video = (
        Path(manual_video_value).expanduser().resolve()
        if manual_video_value
        else None if getattr(args, "ignore_existing_video", False)
        else find_existing_workspace_video(workspace)
    )
    if manual_video is None:
        warn_if_source_url_missing(first_url)
    if manual_video is not None:
        if not manual_video.is_file():
            print(f"[error] video file not found: {manual_video}", file=sys.stderr)
            return 1
        if not manual_video_value:
            print(f"[info] using existing video: {manual_video.name}")
        try:
            video_path = download_and_timestamp_video(
                "",
                workspace,
                body_txt,
                existing_video=manual_video,
            )
        except (RuntimeError, ValueError) as error:
            print(f"[error] video preparation failed: {error}", file=sys.stderr)
            return 1
        if body_has_vo(body_txt):
            print(f"[timestamped] {body_txt.name} using {video_path.name}")
        else:
            print("[info] no VO passages; timestamping skipped")
        return 0

    if first_url:
        try:
            youtube_url = resolve_youtube_url(first_url)
        except RuntimeError as error:
            print(f"[error] {error}", file=sys.stderr)
            return 1

        clipboard_url = youtube_url or first_url
        if copy_to_clipboard(clipboard_url):
            print(f"[copied] {clipboard_url}")
        else:
            print("[warn] URL found but failed to copy with wl-copy", file=sys.stderr)

        if youtube_url:
            try:
                video_path = download_and_timestamp_video(
                    youtube_url,
                    workspace,
                    body_txt,
                )
            except (RuntimeError, ValueError, subprocess.CalledProcessError) as error:
                print(f"[error] video preparation failed: {error}", file=sys.stderr)
                return 1
            print(f"[downloaded] {youtube_url}")
            if body_has_vo(body_txt):
                print(f"[timestamped] {body_txt.name} using {video_path.name}")
            else:
                print("[info] no VO passages; timestamping skipped")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Prepare news intake files in workspace root: normalize filename, place DOCX in "
            "workspace, and generate body.txt/meta.txt from DOCX content."
        )
    )
    parser.add_argument(
        "input",
        nargs="?",
        default="",
        help="Path to the input .docx file. If omitted, use the only .docx in cwd.",
    )
    parser.add_argument(
        "--workspace",
        default="~/text/news",
        help="Workspace root where case folder is created (default: ~/text/news)",
    )
    parser.add_argument(
        "--keep-original",
        action="store_true",
        help="Copy instead of move the input file into the case folder",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing target/body/meta files if present",
    )
    parser.add_argument(
        "--video",
        default="",
        help="Use an existing video for timestamps instead of downloading YouTube",
    )
    args = parser.parse_args()
    raise SystemExit(run(args))


if __name__ == "__main__":
    main()
