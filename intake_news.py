"""Bring a dated news DOCX into the news workspace."""

import argparse
import re
import shutil
import sys
import unicodedata
from zipfile import BadZipFile
from datetime import date
from pathlib import Path

import setup_news


DOWNLOADS = Path("/mnt/c/Users/026422/Downloads")
WORKSPACE = Path.home() / "text" / "news"
DATE_PREFIX = re.compile(r"^[（(]([0-9]{2})([0-9]{2})[）)]\s*(\S.*)$")
VIDEO_EXTENSIONS = {".mkv", ".mov", ".mp4", ".webm"}


def is_news_input(path: Path) -> bool:
    match = DATE_PREFIX.fullmatch(path.stem)
    if path.suffix.lower() != ".docx" or not match or path.is_symlink() or not path.is_file():
        return False
    try:
        date(2000, int(match[1]), int(match[2]))
    except ValueError:
        return False
    return True


def compact(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def matching_video(directory: Path, headline: str) -> Path | None:
    if not directory.is_dir() or not headline:
        return None
    matches = sorted(
        path for path in directory.iterdir()
        if path.suffix.lower() in VIDEO_EXTENSIONS
        and compact(path.stem).startswith(headline)
        and path.is_file() and path.stat().st_size > 0
    )
    if len(matches) > 1:
        names = ", ".join(path.name for path in matches)
        raise ValueError(f"multiple videos match the headline; use --video: {names}")
    return matches[0] if matches else None


def copy_new(source: Path, target: Path) -> None:
    with source.open("rb") as original:
        copied = target.open("xb")
        try:
            with copied:
                shutil.copyfileobj(original, copied)
        except OSError:
            target.unlink()
            raise


def intake(
    downloads: Path,
    workspace: Path,
    *,
    prepare: bool,
    filename: str | None = None,
    dry_run: bool = False,
    video: Path | None = None,
) -> int:
    try:
        if filename and Path(filename).name != filename:
            raise ValueError("pass a filename from Downloads or use --downloads")
        candidates = sorted(
            path for path in downloads.iterdir()
            if (filename is None or path.name == filename) and is_news_input(path)
        )
        if not candidates:
            if filename:
                raise ValueError(f"no matching dated news DOCX: {filename}")
            print(f"[skip] no dated news DOCX in {downloads}")
            return 0
        if len(candidates) > 1:
            print("[error] multiple dated news DOCX files; pass one filename", file=sys.stderr)
            for path in candidates:
                print(f"[target] {path.name}")
            return 1

        source = candidates[0]
        target = workspace / setup_news.normalize_filename(source.name)
        if prepare and not dry_run:
            occupied = [name for name in ("body.txt", "meta.txt") if (workspace / name).exists()]
            if occupied:
                raise ValueError(f"news workspace already contains {', '.join(occupied)}")
        if prepare and video is None:
            headlines = setup_news.extract_docx_paragraphs(source)
            headline = compact(next((line for line in headlines if line.strip()), ""))
            video = matching_video(workspace, headline) or matching_video(downloads, headline)
        video_target = workspace / video.name if video else None
        if video and (not video.is_file() or video.suffix.lower() not in VIDEO_EXTENSIONS):
            raise ValueError(f"expected a video file: {video}")
        copy_video = video is not None and video != video_target
        if dry_run:
            print(f"[target] {source} -> {target}")
            if copy_video:
                print(f"[target] {video} -> {video_target}")
            return 0
        if copy_video and (video_target.exists() or video_target.is_symlink()):
            raise FileExistsError(f"video already exists: {video_target}")
        workspace.mkdir(parents=True, exist_ok=True)
        copy_new(source, target)
        if prepare:
            print(f"[copied] {target}")
            if copy_video:
                copy_new(video, video_target)
                print(f"[copied] {video_target}")
            return setup_news.run(argparse.Namespace(
                input=str(target), workspace=str(workspace), keep_original=True,
                force=False, video=str(video_target) if video_target else "",
                ignore_existing_video=True,
            ))
        source.unlink()
        print(f"[moved] {target}")
        return 0
    except (OSError, ValueError, BadZipFile) as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["move", "import"])
    parser.add_argument("filename", nargs="?", help="specific dated DOCX filename in Downloads")
    parser.add_argument("--downloads", type=Path, default=DOWNLOADS)
    parser.add_argument("--workspace", type=Path, default=WORKSPACE)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--video", type=Path, help="use this local video with import-news")
    args = parser.parse_args()
    if args.video and args.action != "import":
        parser.error("--video is only available with import-news")
    raise SystemExit(intake(
        args.downloads.expanduser().resolve(), args.workspace.expanduser().resolve(),
        prepare=args.action == "import", filename=args.filename, dry_run=args.dry_run,
        video=args.video.expanduser().resolve() if args.video else None,
    ))


if __name__ == "__main__":
    main()
