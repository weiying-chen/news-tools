#!/usr/bin/env python3
"""Detect scripted news VO and add missing timecodes using Faster-Whisper."""

from __future__ import annotations

import math
import re
import sys
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Sequence


TIMECODE_RE = re.compile(r"^\d{3,4}(?:-\d{3,4})?$")
CJK_RE = re.compile(r"[\u3400-\u9fff]")
PRODUCTION_CUE_RE = re.compile(
    r"^(?:>|NS|NAT)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class VoPassage:
    line_index: int
    text: str
    timecode: str | None


@dataclass(frozen=True)
class TranscriptWord:
    start: float
    end: float
    text: str
    probability: float


@dataclass(frozen=True)
class TranscriptSegment:
    start: float
    end: float
    text: str
    words: tuple[TranscriptWord, ...] = ()


@dataclass(frozen=True)
class VoMatch:
    passage: VoPassage
    start_seconds: float
    score: float
    end_seconds: float | None = None
    timing_anomaly: bool = False


@dataclass(frozen=True)
class SuperBlock:
    start_line_index: int
    end_line_index: int
    duration_seconds: int | None
    has_following_duration: bool = False
    needs_normalized_duration: bool = False

    @property
    def has_duration(self) -> bool:
        return self.duration_seconds is not None


@dataclass(frozen=True)
class SuperDuration:
    line_index: int
    seconds: int


def _is_chinese_source(line: str) -> bool:
    return len(CJK_RE.findall(line)) >= 2


def _is_production_cue(line: str) -> bool:
    return bool(PRODUCTION_CUE_RE.match(line))


def extract_vo_passages(body: str) -> list[VoPassage]:
    """Return Chinese VO paragraphs outside SUPER, SB, and REPORT structures."""
    lines = body.splitlines()
    passages: list[VoPassage] = []
    pending_timecode: str | None = None
    in_comment = False
    parenthetical_depth = 0

    def followed_by_orphan_comment_closer(index: int) -> bool:
        for following in lines[index + 1 :]:
            value = following.strip()
            if value:
                return value == "*/"
        return False

    for index, raw in enumerate(lines):
        line = raw.strip()
        if in_comment:
            if "*/" in line:
                in_comment = False
            continue
        if parenthetical_depth:
            parenthetical_depth += line.count("(") + line.count("（")
            parenthetical_depth -= line.count(")") + line.count("）")
            parenthetical_depth = max(0, parenthetical_depth)
            continue
        if line.startswith("/*REPORT:"):
            break
        if line.startswith("/*"):
            in_comment = "*/" not in line
            pending_timecode = None
            continue
        if not line:
            continue
        if TIMECODE_RE.fullmatch(line):
            pending_timecode = line
            continue
        if line.startswith(("(", "（")):
            parenthetical_depth = max(
                0,
                line.count("(")
                + line.count("（")
                - line.count(")")
                - line.count("）"),
            )
            continue
        if line == "~" or line.endswith("*/"):
            continue
        if "#大愛新聞" in line:
            continue
        if _is_production_cue(line):
            continue
        if not _is_chinese_source(line):
            continue
        if followed_by_orphan_comment_closer(index):
            continue

        passages.append(VoPassage(index, line, pending_timecode))
        pending_timecode = None

    return passages


def remove_existing_timecodes(body: str) -> str:
    """Return a body copy without standalone VO timecodes."""
    kept = [line for line in body.splitlines() if not TIMECODE_RE.fullmatch(line.strip())]
    rendered = "\n".join(kept)
    if body.endswith("\n"):
        rendered += "\n"
    return rendered


def _normalize_for_alignment(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    return "".join(char for char in text if char.isalnum())


def _window_score(source: str, candidate: str) -> float:
    if not source or not candidate:
        return 0.0
    similarity = SequenceMatcher(None, source, candidate).ratio()
    length_ratio = min(len(source), len(candidate)) / max(len(source), len(candidate))
    return similarity * (0.75 + 0.25 * length_ratio)


def _fuzzy_opening_offset(source: str, candidate: str) -> int | None:
    """Find the strongest approximate occurrence of the scripted opening."""
    prefix_length = min(12, max(4, math.ceil(len(source) / 2)))
    prefix = source[:prefix_length]
    minimum_length = max(2, prefix_length - 2)
    best: tuple[float, int] | None = None
    for offset in range(len(candidate)):
        maximum_length = min(prefix_length + 2, len(candidate) - offset)
        for length in range(minimum_length, maximum_length + 1):
            score = SequenceMatcher(
                None,
                prefix,
                candidate[offset : offset + length],
            ).ratio()
            if best is None or score > best[0]:
                best = (score, offset)
    if best is not None and best[0] >= 0.6:
        return best[1]
    return None


def _refined_segment_start(
    segment: TranscriptSegment,
    previous_segment: TranscriptSegment | None = None,
) -> float:
    if not segment.words or segment.words[0].probability >= 0.2:
        return segment.start
    if previous_segment is None or abs(segment.start - previous_segment.end) > 0.2:
        return segment.start
    for word in segment.words[1:]:
        if word.probability >= 0.5:
            return word.start
    return segment.start


def _refined_match_start(
    segments: Sequence[TranscriptSegment],
    start: int,
    end: int,
    source: str,
) -> float:
    """Locate the passage onset within a matched transcript window."""
    first_segment = segments[start]
    if first_segment.words and first_segment.words[0].probability < 0.2:
        first_word = first_segment.words[0]
        reliable_word = next(
            (word for word in first_segment.words[1:] if word.probability >= 0.5),
            None,
        )
        if reliable_word is not None and reliable_word.start - first_word.end >= 2.0:
            return reliable_word.start

    previous_segment = segments[start - 1] if start > 0 else None
    if previous_segment is not None and segments[start].start - previous_segment.end > 0.2:
        return segments[start].start

    normalized_words: list[str] = []
    word_starts: list[float] = []
    for segment in segments[start : end + 1]:
        for word in segment.words:
            normalized = _normalize_for_alignment(word.text)
            for char in normalized:
                normalized_words.append(char)
                word_starts.append(word.start)

    candidate = "".join(normalized_words)
    if not candidate:
        return _refined_segment_start(segments[start], previous_segment)

    exact_start = candidate.find(source)
    if exact_start >= 0:
        if exact_start == 0:
            return _refined_segment_start(segments[start], previous_segment)
        return word_starts[exact_start]

    # Whisper can substitute a few opening characters. Compare a meaningful
    # prefix so an earlier incidental word does not pull the onset backward.
    opening_offset = _fuzzy_opening_offset(source, candidate)
    if opening_offset is not None:
        if opening_offset == 0:
            return _refined_segment_start(segments[start], previous_segment)
        return word_starts[opening_offset]

    return _refined_segment_start(segments[start], previous_segment)


def align_vo_passages(
    passages: Sequence[VoPassage],
    segments: Sequence[TranscriptSegment],
    *,
    max_window_segments: int | None = None,
) -> list[VoMatch]:
    """Fuzzily match known VO text to ordered Whisper transcript windows."""
    matches: list[VoMatch] = []
    search_from = 0

    for passage in passages:
        source = _normalize_for_alignment(passage.text)
        best: tuple[float, int, int] | None = None
        for start in range(search_from, len(segments)):
            combined = ""
            end_limit = (
                len(segments)
                if max_window_segments is None
                else min(len(segments), start + max_window_segments)
            )
            for end in range(start, end_limit):
                combined += _normalize_for_alignment(segments[end].text)
                score = _window_score(source, combined)
                if best is None or score > best[0]:
                    best = (score, start, end)
                if len(combined) > len(source) * 1.8:
                    break

        if best is None:
            raise ValueError(f"no transcript remains for VO: {passage.text[:40]}")
        score, start, end = best
        matches.append(
            VoMatch(
                passage,
                _refined_match_start(segments, start, end, source),
                score,
                end_seconds=segments[end].end,
                timing_anomaly=any(
                    word.end - word.start >= 2.0
                    for segment in segments[start : end + 1]
                    for word in segment.words
                ),
            )
        )
        search_from = start + 1

    return matches

def _format_timecode(seconds: float) -> str:
    nearest_second = math.floor(seconds + 0.5 + 1e-9)
    minutes, remaining_seconds = divmod(nearest_second, 60)
    return f"{minutes:02d}{remaining_seconds:02d}"


def _format_timecode_range(match: VoMatch) -> str:
    start = _format_timecode(match.start_seconds)
    if match.end_seconds is None:
        return start
    return f"{start}-{_format_timecode(match.end_seconds)}"


def _duration_from_cue(line: str) -> int | None:
    stripped = line.strip()
    if re.fullmatch(r"\d{1,2}", stripped):
        return int(stripped)
    formatted_seconds = re.fullmatch(
        r"[（(]\s*(\d{1,3})\s*[sS]\s*[）)]",
        stripped,
    )
    if formatted_seconds:
        return int(formatted_seconds.group(1))
    explicit_seconds = re.findall(
        r"[（(][^（）()]*?(\d{1,3})\s*秒[^（）()]*[）)]",
        stripped,
    )
    if explicit_seconds:
        return int(explicit_seconds[-1])
    whitespace_named_duration = re.fullmatch(
        r"[（(]\s*(\d{1,2})\s+[^（）()]+[）)]",
        stripped,
    )
    if whitespace_named_duration:
        return int(whitespace_named_duration.group(1))
    parenthetical_contents = re.findall(r"[（(]([^（）()]*)[）)]", stripped)
    for content in reversed(parenthetical_contents):
        dotted_duration = re.search(
            r"(?:^|[.．。，,])\s*(\d{1,2})\s*[.．。，,]\s*\S",
            content,
        )
        if dotted_duration:
            return int(dotted_duration.group(1))
    bare_parenthesized = re.findall(r"[（(]\s*(\d{1,2})\s*[）)]", stripped)
    return int(bare_parenthesized[-1]) if bare_parenthesized else None


def _duration_from_preceding_cue(lines: Sequence[str], index: int) -> int | None:
    candidate = lines[index].strip()
    duration = _duration_from_cue(candidate)
    if duration is not None or not candidate.endswith((")", "）")):
        return duration
    for previous in range(index - 1, max(-1, index - 5), -1):
        part = lines[previous].strip()
        if not part or TIMECODE_RE.fullmatch(part) or part.startswith("/*"):
            break
        candidate = f"{part} {candidate}"
        duration = _duration_from_cue(candidate)
        if duration is not None:
            return duration
        if part.startswith(("(", "（")):
            break
    return None


def _preceding_cue_has_seconds_label(lines: Sequence[str], index: int) -> bool:
    for previous in range(index, max(-1, index - 5), -1):
        part = lines[previous].strip()
        if not part or TIMECODE_RE.fullmatch(part) or part.startswith("/*"):
            break
        if "秒" in part:
            return True
        if part.startswith(("(", "（")):
            break
    return False


def extract_super_blocks(body: str) -> list[SuperBlock]:
    lines = body.splitlines()
    blocks: list[SuperBlock] = []
    index = 0
    while index < len(lines):
        if lines[index].strip() != "/*SUPER:":
            index += 1
            continue
        end = index + 1
        while end < len(lines) and "*/" not in lines[end]:
            end += 1
        if end >= len(lines):
            break

        previous = index - 1
        while previous >= 0 and not lines[previous].strip():
            previous -= 1
        following_duration: int | None = None
        following = end + 1
        while following < len(lines):
            following_line = lines[following].strip()
            if TIMECODE_RE.fullmatch(following_line) or following_line.startswith("/*"):
                break
            formatted_duration = re.fullmatch(
                r"[（(]\s*(\d{1,3})\s*[sS]\s*[）)]",
                following_line,
            )
            if re.fullmatch(r"\d{1,2}", following_line):
                following_duration = int(following_line)
                break
            if formatted_duration:
                following_duration = int(formatted_duration.group(1))
                break
            following += 1
        preceding_duration = (
            _duration_from_preceding_cue(lines, previous)
            if previous >= 0
            else None
        )
        blocks.append(
            SuperBlock(
                index,
                end,
                preceding_duration
                if preceding_duration is not None
                else following_duration,
                following_duration is not None,
                preceding_duration is not None
                and following_duration is None
                and not _preceding_cue_has_seconds_label(lines, previous),
            )
        )
        index = end + 1
    return blocks


def _super_dialogue(lines: Sequence[str], block: SuperBlock) -> str:
    content = [
        line.strip().removesuffix("//").strip()
        for line in lines[block.start_line_index + 1 : block.end_line_index]
        if line.strip()
    ]
    if not content:
        return ""
    # The first SUPER line identifies the speaker; subsequent lines are the
    # spoken dialogue that can be aligned with the Whisper transcript.
    return "".join(content[1:])


def _match_consecutive_super_durations(
    body: str,
    blocks: Sequence[SuperBlock],
    speech: Sequence[TranscriptSegment],
    *,
    minimum_score: float = 0.45,
) -> tuple[list[SuperDuration], list[SuperBlock]]:
    lines = body.splitlines()
    durations: list[SuperDuration] = []
    unresolved: list[SuperBlock] = []
    search_from = 0
    previous_end: float | None = None
    for block in blocks:
        dialogue = _super_dialogue(lines, block)
        if not dialogue or search_from >= len(speech):
            unresolved.append(block)
            continue
        passage = VoPassage(block.end_line_index, dialogue, None)
        try:
            match = align_vo_passages([passage], speech[search_from:])[0]
        except ValueError:
            unresolved.append(block)
            continue
        if (
            match.score < minimum_score
            or match.end_seconds is None
            or (previous_end is not None and match.start_seconds < previous_end)
        ):
            unresolved.append(block)
            continue
        durations.append(
            SuperDuration(
                block.end_line_index,
                max(
                    1,
                    math.floor((match.end_seconds - match.start_seconds) + 0.5),
                ),
            )
        )
        previous_end = match.end_seconds
        matched_end = next(
            (
                index
                for index in range(search_from, len(speech))
                if speech[index].end >= match.end_seconds - 1e-9
            ),
            len(speech) - 1,
        )
        search_from = matched_end + 1
    return durations, unresolved


def infer_missing_super_durations(
    body: str,
    matches: Sequence[VoMatch],
    segments: Sequence[TranscriptSegment],
) -> tuple[list[SuperDuration], list[str]]:
    blocks = extract_super_blocks(body)
    ordered_matches = sorted(matches, key=lambda match: match.passage.line_index)
    grouped: dict[tuple[int | None, int], list[SuperBlock]] = {}
    unbounded: list[SuperBlock] = []
    durations: list[SuperDuration] = []

    for block in blocks:
        if block.has_duration:
            if block.needs_normalized_duration:
                assert block.duration_seconds is not None
                durations.append(
                    SuperDuration(block.end_line_index, block.duration_seconds)
                )
            continue
        previous = [
            match
            for match in ordered_matches
            if match.passage.line_index < block.start_line_index
            and match.end_seconds is not None
        ]
        following = [
            match
            for match in ordered_matches
            if match.passage.line_index > block.end_line_index
        ]
        if not following:
            unbounded.append(block)
            continue
        following_match = following[0]
        if not previous:
            key = (None, ordered_matches.index(following_match))
            grouped.setdefault(key, []).append(block)
            continue
        previous_match = previous[-1]
        key = (
            ordered_matches.index(previous_match),
            ordered_matches.index(following_match),
        )
        grouped.setdefault(key, []).append(block)

    warnings: list[str] = []
    if unbounded:
        first_unbounded = unbounded[0]
        previous_matches = [
            match
            for match in ordered_matches
            if match.passage.line_index < first_unbounded.start_line_index
            and match.end_seconds is not None
        ]
        lower = previous_matches[-1].end_seconds if previous_matches else 0.0
        assert lower is not None
        remaining_speech = [
            segment for segment in segments if segment.start >= lower - 0.2
        ]
        matched, unresolved = _match_consecutive_super_durations(
            body,
            unbounded,
            remaining_speech,
        )
        durations.extend(matched)
        warnings.extend(
            f"SUPER ending on line {block.end_line_index + 1} has no following VO anchor and could not be aligned"
            for block in unresolved
        )
    all_blocks = extract_super_blocks(body)
    for (previous_index, following_index), missing_blocks in grouped.items():
        following_match = ordered_matches[following_index]
        if previous_index is None:
            blocks_between = [
                block
                for block in all_blocks
                if block.end_line_index < following_match.passage.line_index
            ]
        else:
            previous_match = ordered_matches[previous_index]
            blocks_between = [
                block
                for block in all_blocks
                if previous_match.passage.line_index < block.start_line_index
                and block.end_line_index < following_match.passage.line_index
            ]
        unresolved_blocks = [
            block
            for block in blocks_between
            if block.duration_seconds is None
        ]
        if len(missing_blocks) != 1 or any(
            block.duration_seconds is None and block not in missing_blocks
            for block in blocks_between
        ):
            upper = following_match.start_seconds
            lower = (
                0.0
                if previous_index is None
                else ordered_matches[previous_index].end_seconds
            )
            if lower is not None and missing_blocks == unresolved_blocks:
                speech = [
                    segment
                    for segment in segments
                    if segment.start >= lower - 0.2 and segment.end <= upper + 0.2
                ]
                matched, unresolved = _match_consecutive_super_durations(
                    body,
                    missing_blocks,
                    speech,
                )
                durations.extend(matched)
                warnings.extend(
                    f"SUPER ending on line {block.end_line_index + 1} shares an ambiguous VO gap"
                    for block in unresolved
                )
                continue
            warnings.extend(
                f"SUPER ending on line {block.end_line_index + 1} shares an ambiguous VO gap"
                for block in missing_blocks
            )
            continue

        upper = following_match.start_seconds
        if previous_index is None:
            speech = [segment for segment in segments if segment.end <= upper + 0.2]
        else:
            lower = previous_match.end_seconds
            assert lower is not None
            speech = [
                segment
                for segment in segments
                if segment.start >= lower - 0.2 and segment.end <= upper + 0.2
            ]
        known_seconds = sum(
            block.duration_seconds or 0 for block in blocks_between
        )
        if not speech:
            block = missing_blocks[0]
            if previous_index is not None:
                remaining_seconds = upper - lower - known_seconds
                if remaining_seconds > 0:
                    durations.append(
                        SuperDuration(
                            block.end_line_index,
                            max(1, math.floor(remaining_seconds + 0.5)),
                        )
                    )
                    continue
            warnings.append(
                f"SUPER ending on line {block.end_line_index + 1} has no clear speech interval"
            )
            continue
        remaining_seconds = speech[-1].end - speech[0].start - known_seconds
        if remaining_seconds <= 0:
            block = missing_blocks[0]
            warnings.append(
                f"SUPER ending on line {block.end_line_index + 1} has no remaining speech time"
            )
            continue
        seconds = max(1, math.floor(remaining_seconds + 0.5))
        durations.append(SuperDuration(missing_blocks[0].end_line_index, seconds))

    return durations, warnings


def render_timestamped_body(
    body: str,
    matches: Sequence[VoMatch],
    *,
    super_durations: Sequence[SuperDuration] = (),
) -> str:
    insertions = {
        match.passage.line_index: _format_timecode_range(match)
        for match in matches
        if match.passage.timecode is None
    }
    output: list[str] = []
    durations_by_line = {
        duration.line_index: f"({duration.seconds}s)" for duration in super_durations
    }
    for index, line in enumerate(body.splitlines()):
        if index in insertions:
            output.append(insertions[index])
        output.append(line)
        if index in durations_by_line:
            output.append(durations_by_line[index])
    rendered = "\n".join(output)
    if body.endswith("\n"):
        rendered += "\n"
    return rendered


def _merge_clip_ranges(
    ranges: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    merged: list[tuple[float, float]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def require_transcription_dependencies() -> tuple[object, object]:
    try:
        from faster_whisper import WhisperModel
        from faster_whisper.audio import decode_audio
    except ImportError as error:
        raise RuntimeError(
            "faster-whisper is not installed for this Python interpreter; "
            "run this command with a virtual environment that provides it"
        ) from error
    return WhisperModel, decode_audio


def transcribe(
    video: Path,
    model_name: str,
    *,
    clip_ranges: Sequence[tuple[float, float]] | None = None,
) -> list[TranscriptSegment]:
    WhisperModel, decode_audio = require_transcription_dependencies()

    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    audio_inputs: list[tuple[object, float]] = [(str(video), 0.0)]
    if clip_ranges:
        sampling_rate = 16000
        audio = decode_audio(str(video), sampling_rate=sampling_rate)
        audio_inputs = [
            (
                audio[
                    max(0, round(start * sampling_rate)) : (
                        None if math.isinf(end) else round(end * sampling_rate)
                    )
                ],
                start,
            )
            for start, end in clip_ranges
        ]

    segments: list[TranscriptSegment] = []
    for audio_input, offset in audio_inputs:
        raw_segments, _ = model.transcribe(
            audio_input,
            language="zh",
            beam_size=1,
            vad_filter=True,
            word_timestamps=True,
        )
        segments.extend(
            TranscriptSegment(
                segment.start + offset,
                segment.end + offset,
                segment.text,
                words=tuple(
                    TranscriptWord(
                        word.start + offset,
                        word.end + offset,
                        word.word,
                        word.probability,
                    )
                    for word in (segment.words or ())
                ),
            )
            for segment in raw_segments
        )
    return segments


def refine_vo_match_timings(
    video_path: Path,
    matches: Sequence[VoMatch],
    *,
    model_name: str = "small",
    timing_min_score: float = 0.65,
) -> list[VoMatch]:
    """Recheck every VO onset in an independently decoded local clip."""
    if not matches:
        return []

    ranges: list[list[float]] = [
        [
            max(0.0, match.start_seconds - 8.0),
            (match.end_seconds or match.start_seconds) + 3.0,
        ]
        for match in matches
    ]
    # Keep clips separate so each one gets fresh Whisper context while avoiding
    # duplicate transcript segments in the flattened result.
    for index in range(len(matches) - 1):
        current_end = matches[index].end_seconds or matches[index].start_seconds
        boundary = (current_end + matches[index + 1].start_seconds) / 2
        ranges[index][1] = min(ranges[index][1], boundary)
        ranges[index + 1][0] = max(ranges[index + 1][0], boundary)

    clip_ranges = [(start, end) for start, end in ranges]
    focused_segments = transcribe(
        video_path,
        model_name,
        clip_ranges=clip_ranges,
    )

    replacements: dict[int, VoMatch] = {}
    for original, (clip_start, clip_end) in zip(matches, clip_ranges):
        local_segments = [
            segment
            for segment in focused_segments
            if segment.end > clip_start and segment.start < clip_end
        ]
        if not local_segments:
            continue
        candidate = align_vo_passages([original.passage], local_segments)[0]
        if candidate.score >= timing_min_score and not candidate.timing_anomaly:
            replacements[original.passage.line_index] = candidate

    return [replacements.get(match.passage.line_index, match) for match in matches]


def verify_suspicious_vo_matches(
    video_path: Path,
    matches: Sequence[VoMatch],
    *,
    fallback_model_name: str = "medium",
    suspicious_score: float = 0.8,
    minimum_improvement: float = 0.05,
    timing_repair_min_score: float = 0.65,
    min_score: float = 0.45,
) -> list[VoMatch]:
    suspicious = [
        match
        for match in matches
        if match.score < suspicious_score or match.timing_anomaly
    ]
    if not suspicious:
        return list(matches)

    ranges_by_line = {
        match.passage.line_index: (
            max(0.0, match.start_seconds - 8.0),
            (match.end_seconds or match.start_seconds) + 3.0,
        )
        for match in suspicious
    }
    # A weak match can land far from the speech; include the neighboring VO gap.
    for index, match in enumerate(matches):
        if match.score >= min_score:
            continue
        start, end = ranges_by_line[match.passage.line_index]
        if index:
            previous = matches[index - 1]
            start = min(start, previous.end_seconds or previous.start_seconds)
        else:
            start = 0.0
        if index + 1 < len(matches):
            end = max(end, matches[index + 1].start_seconds)
        else:
            end = math.inf
        ranges_by_line[match.passage.line_index] = (start, end)
    clip_ranges = _merge_clip_ranges(list(ranges_by_line.values()))
    fallback_segments = transcribe(
        video_path,
        fallback_model_name,
        clip_ranges=clip_ranges,
    )

    replacements: dict[int, VoMatch] = {}
    for original in suspicious:
        clip_start, clip_end = ranges_by_line[original.passage.line_index]
        local_segments = [
            segment
            for segment in fallback_segments
            if segment.end >= clip_start and segment.start <= clip_end
        ]
        if not local_segments:
            continue
        candidate = align_vo_passages([original.passage], local_segments)[0]
        materially_improved = candidate.score >= original.score + minimum_improvement
        repaired_timing = (
            original.timing_anomaly
            and not candidate.timing_anomaly
            and candidate.score >= timing_repair_min_score
        )
        repaired_onset = (
            not candidate.timing_anomaly
            and candidate.score >= original.score
            and candidate.score >= timing_repair_min_score
            and abs(candidate.start_seconds - original.start_seconds) >= 0.5
        )
        if materially_improved or repaired_timing or repaired_onset:
            replacements[original.passage.line_index] = candidate

    return [replacements.get(match.passage.line_index, match) for match in matches]


def timestamp_body(
    body_path: Path,
    video_path: Path,
    *,
    model_name: str = "small",
    min_score: float = 0.45,
) -> list[VoMatch]:
    """Add missing VO timecodes to body_path after validating every alignment."""
    body = body_path.read_text(encoding="utf-8")
    passages = extract_vo_passages(body)
    if not passages:
        raise ValueError("no VO passages detected")

    segments = transcribe(video_path, model_name)
    matches = align_vo_passages(passages, segments)
    if model_name == "small":
        matches = refine_vo_match_timings(video_path, matches, model_name=model_name)
        matches = verify_suspicious_vo_matches(video_path, matches, min_score=min_score)
    weak = [match for match in matches if match.score < min_score]
    if weak:
        raise ValueError(
            f"{len(weak)} VO alignment(s) below minimum score; body not changed"
        )

    super_durations, warnings = infer_missing_super_durations(body, matches, segments)
    for warning in warnings:
        print(f"[warn] {warning}", file=sys.stderr)
    body_path.write_text(
        render_timestamped_body(body, matches, super_durations=super_durations),
        encoding="utf-8",
    )
    return matches
