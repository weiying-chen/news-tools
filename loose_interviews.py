from __future__ import annotations

import re
from dataclasses import dataclass


CJK_RE = re.compile(r"[\u3400-\u9fff]")
ENGLISH_NAME_RE = re.compile(
    r"[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ][A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ.'’‘\-]*"
    r"(?:\s+[A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ][A-Za-zÀ-ÖØ-öø-ÿĀ-žḀ-ỹ.'’‘\-]*)+"
)
ENGLISH_ROLE_RE = re.compile(
    r"\b(?:principal|teacher|student|volunteer|recipient|director|executive|"
    r"president|chair(?:man|woman|person)?|manager|supervisor|dean|doctor|"
    r"nurse|patient|resident|participant|officer|coordinator|founder|member|"
    r"mayor|minister|reporter|owner|survivor|caregiver)\b",
    re.IGNORECASE,
)
CHINESE_ROLE_RE = re.compile(
    r"(?:志工|校長|教師|學生|主任|執行長|副執行長|照顧戶|受助戶|民眾|"
    r"患者|病患|居民|災民|醫師|醫生|護理師|護士|經理|負責人|創辦人|"
    r"店家|攤商|家長|父親|母親|議員|市長|官員|代表|壽星|主持人)"
)
CHINESE_NAME_RE = re.compile(r"[\u3400-\u9fff·．]{2,20}")
BOUNDARY_RE = re.compile(
    r"^(?:/\*\s*)?(?:VO|REPORT|CHARACTER PHOTOS AND NAMES)\b",
    re.IGNORECASE,
)
INLINE_CUE_RE = re.compile(r"^[（(]?(?:NS|OS|NAT|SOT)\b", re.IGNORECASE)
REPORT_CREDIT_RE = re.compile(r"^(?:真善美志工[-－—]?[^/]*|[^/]{0,12}報導)//?$")


@dataclass(frozen=True)
class Result:
    lines: list[str]
    detected: bool
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class Header:
    start: int
    end: int
    english_name: str
    chinese_label: str


def _has_cjk(text: str) -> bool:
    return bool(CJK_RE.search(text))


def _english_header_at(lines: list[str], index: int) -> tuple[str, int] | None:
    if index + 1 >= len(lines):
        return None
    name = lines[index].strip()
    role = lines[index + 1].strip()
    if _has_cjk(name) or not ENGLISH_NAME_RE.fullmatch(name):
        return None
    if not ENGLISH_ROLE_RE.search(role):
        return None
    end = index + 2
    while end < len(lines) and not lines[end].strip():
        end += 1
    # One organization line may sit between the English role and Chinese label.
    if end < len(lines) and not _has_cjk(lines[end]) and not _is_boundary(lines[end]):
        end += 1
        while end < len(lines) and not lines[end].strip():
            end += 1
    return name, end


def _chinese_label(text: str, *, require_known_role: bool = True) -> str:
    value = text.strip().replace("│", "｜").replace("|", "｜")
    if "｜" in value:
        role, name = (part.strip() for part in value.split("｜", 1))
        if (
            (CHINESE_ROLE_RE.search(role) or not require_known_role)
            and _has_cjk(role)
            and CHINESE_NAME_RE.fullmatch(name)
        ):
            return f"{role}｜{name}"
    parts = re.split(r"\s+", value)
    if len(parts) >= 2:
        name = parts[-1]
        role = " ".join(parts[:-1]).strip()
        if (
            (CHINESE_ROLE_RE.search(role) or not require_known_role)
            and _has_cjk(role)
            and CHINESE_NAME_RE.fullmatch(name)
        ):
            return f"{role}｜{name}"
    for match in reversed(list(CHINESE_ROLE_RE.finditer(value))):
        role = value[: match.end()].strip()
        name = value[match.end() :].strip()
        if role and CHINESE_NAME_RE.fullmatch(name):
            return f"{role}｜{name}"
    return ""


def _split_chinese_name_and_role(lines: list[str], index: int) -> tuple[str, int] | None:
    if index + 1 >= len(lines):
        return None
    name = lines[index].strip()
    role = lines[index + 1].strip()
    if CHINESE_NAME_RE.fullmatch(name) and CHINESE_ROLE_RE.search(role):
        return f"{role}｜{name}", index + 2
    return None


def _is_boundary(text: str) -> bool:
    value = text.strip()
    return value in {"*/", ">"} or bool(
        BOUNDARY_RE.match(value) or REPORT_CREDIT_RE.fullmatch(value)
    )


def _known_speakers(lines: list[str]) -> dict[str, str]:
    speakers: dict[str, str] = {}
    for index in range(len(lines)):
        english = _english_header_at(lines, index)
        if not english:
            continue
        english_name, cursor = english
        if cursor >= len(lines):
            continue
        label = _chinese_label(lines[cursor], require_known_role=False)
        if label:
            speakers[label] = english_name
            continue
        split_label = _split_chinese_name_and_role(lines, cursor)
        if split_label:
            speakers[split_label[0]] = english_name
    return speakers


def _header_at(
    lines: list[str], index: int, known_speakers: dict[str, str]
) -> Header | None:
    english = _english_header_at(lines, index)
    if english:
        english_name, cursor = english
        if cursor < len(lines):
            chinese_label = _chinese_label(lines[cursor], require_known_role=False)
            if chinese_label:
                return Header(index, cursor + 1, english_name, chinese_label)
            split_label = _split_chinese_name_and_role(lines, cursor)
            if split_label:
                chinese_label, end = split_label
                return Header(index, end, english_name, chinese_label)

    chinese_label = _chinese_label(lines[index])
    if not chinese_label:
        candidate = _chinese_label(lines[index], require_known_role=False)
        if candidate in known_speakers:
            chinese_label = candidate
    if not chinese_label:
        return None
    cursor = index + 1
    while cursor < len(lines) and not lines[cursor].strip():
        cursor += 1
    english = _english_header_at(lines, cursor)
    if english:
        english_name, end = english
        return Header(index, end, english_name, chinese_label)
    return None


def _next_header(
    lines: list[str], start: int, known_speakers: dict[str, str]
) -> tuple[int, Header | None]:
    for index in range(start, len(lines)):
        if _is_boundary(lines[index]):
            return index, None
        header = _header_at(lines, index, known_speakers)
        if header:
            return index, header
    return len(lines), None


def _render_block(header: Header, content: list[str]) -> list[str]:
    chinese: list[str] = []
    english: list[str] = []
    for raw in content:
        line = raw.strip()
        if not line:
            continue
        repeated_label = _chinese_label(line, require_known_role=False)
        if repeated_label == header.chinese_label:
            continue
        if _has_cjk(line):
            chinese.append(line.rstrip("/") + "//")
        elif INLINE_CUE_RE.match(line):
            chinese.append(line)
        else:
            english.append(line)
    return [
        f"({header.english_name})",
        "/*SUPER:",
        f"{header.chinese_label}//",
        *chinese,
        "*/",
        *english,
    ]


def normalize(lines: list[str]) -> Result:
    """Convert paired loose interview headers into ordinary SUPER blocks."""
    if any("/*SUPER" in line.upper() for line in lines):
        return Result(list(lines), False)

    known_speakers = _known_speakers(lines)
    first_index, first_header = _next_header(lines, 0, known_speakers)
    if first_header is None:
        return Result(list(lines), False)

    output = list(lines[:first_index])
    cursor = first_index
    converted = 0
    while cursor < len(lines):
        header = _header_at(lines, cursor, known_speakers)
        if not header:
            next_index, next_header = _next_header(lines, cursor + 1, known_speakers)
            output.extend(lines[cursor:next_index])
            if next_header is None:
                output.extend(lines[next_index:])
                break
            cursor = next_index
            continue

        end, _ = _next_header(lines, header.end, known_speakers)
        output.extend(_render_block(header, lines[header.end:end]))
        converted += 1
        cursor = end

    return Result(output, bool(converted))
