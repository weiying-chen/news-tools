#!/usr/bin/env python3
"""Build script and metadata references from the latest completed news months."""

from __future__ import annotations

import argparse
import codecs
import json
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


DEFAULT_ROOT = Path.home() / "text" / "news"
DEFAULT_LATEST_BATCH_COUNT = 2
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"
META_SUFFIX = "_標題職銜_final.docx"
YEAR_RE = re.compile(r"^(20\d{2})年$")
MONTH_RE = re.compile(r"^(20\d{2})\.(\d{1,2})月$")


@dataclass(frozen=True)
class ReferenceDocument:
    path: Path
    content: str


@dataclass(frozen=True)
class Batch:
    folder: Path
    year: int
    month: int
    scripts: tuple[ReferenceDocument, ...]
    metadata: tuple[ReferenceDocument, ...]


def normalized_lines(lines: Sequence[str]) -> list[str]:
    output: list[str] = []
    for line in lines:
        line = line.rstrip()
        if line or (output and output[-1]):
            output.append(line)
    while output and not output[-1]:
        output.pop()
    return output


def docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("word/document.xml"))
    parents = {child: parent for parent in root.iter() for child in parent}

    def excluded(node: ET.Element) -> bool:
        parent = parents.get(node)
        while parent is not None:
            if parent.tag in {W + "del", W + "moveFrom"}:
                return True
            parent = parents.get(parent)
        return False

    lines: list[str] = []
    for paragraph in root.iter(W + "p"):
        parts: list[str] = []
        for node in paragraph.iter():
            if excluded(node):
                continue
            if node.tag == W + "t":
                parts.append(node.text or "")
            elif node.tag == W + "tab":
                parts.append("\t")
            elif node.tag in {W + "br", W + "cr"}:
                parts.append("\n")
        lines.extend("".join(parts).split("\n"))
    return "\n".join(normalized_lines(lines))


def document_text(path: Path) -> str:
    if path.suffix.lower() == ".docx":
        return docx_text(path)
    data = path.read_bytes()
    encodings = ["utf-8-sig", "cp950"]
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encodings.insert(0, "utf-16")
    for encoding in encodings:
        try:
            return data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n").strip()
        except UnicodeDecodeError:
            continue
    raise ValueError(f"unsupported text encoding: {path}")


def discover_documents(
    month: Path,
) -> tuple[list[ReferenceDocument], list[ReferenceDocument]]:
    scripts: list[ReferenceDocument] = []
    metadata: list[ReferenceDocument] = []
    for path in sorted(month.rglob("*_final.*")):
        if not path.is_file() or path.name.startswith("~$"):
            continue
        if path.suffix.lower() not in {".docx", ".txt"}:
            continue
        item = ReferenceDocument(path, document_text(path))
        if path.name.endswith(META_SUFFIX):
            metadata.append(item)
        elif path.name.endswith(("_final.docx", "_final.txt")):
            scripts.append(item)
    return scripts, metadata


def discover_month_folders(source: Path) -> list[tuple[int, int, Path]]:
    folders: list[tuple[int, int, Path]] = []
    year_folders = [source] if YEAR_RE.fullmatch(source.name) else list(source.iterdir())
    for year_folder in year_folders:
        year_match = YEAR_RE.fullmatch(year_folder.name)
        if not year_match or not year_folder.is_dir():
            continue
        for month_folder in year_folder.iterdir():
            month_match = MONTH_RE.fullmatch(month_folder.name)
            if not month_match or not month_folder.is_dir():
                continue
            folders.append(
                (int(year_match.group(1)), int(month_match.group(2)), month_folder)
            )
    return sorted(folders)


def batch_from_folder(year: int, month: int, folder: Path) -> Batch | None:
    scripts, metadata = discover_documents(folder)
    if not scripts or not metadata:
        return None
    return Batch(folder, year, month, tuple(scripts), tuple(metadata))


def discover_batches(source: Path) -> list[Batch]:
    return [
        batch
        for year, month, folder in discover_month_folders(source)
        if (batch := batch_from_folder(year, month, folder)) is not None
    ]


def discover_latest_batches(source: Path, limit: int) -> list[Batch]:
    if limit < 1:
        raise ValueError("limit must be at least 1")
    batches: list[Batch] = []
    for year, month, folder in reversed(discover_month_folders(source)):
        batch = batch_from_folder(year, month, folder)
        if batch is not None:
            batches.append(batch)
            if len(batches) == limit:
                break
    return list(reversed(batches))


def latest_batches(batches: list[Batch], limit: int) -> list[Batch]:
    if limit < 1:
        raise ValueError("limit must be at least 1")
    return batches[-limit:]


def render_bundle(source: Path, kind: str, batches: Sequence[Batch]) -> str:
    label = "Final Script" if kind == "scripts" else "Title and SUPER Metadata"
    documents = [
        document
        for batch in batches
        for document in (batch.scripts if kind == "scripts" else batch.metadata)
    ]
    months = "–".join(f"{batch.year}.{batch.month:02d}" for batch in batches)
    lines = [
        f"# Latest {len(batches)} News Months: {label} References",
        "",
        f"Months included: {months}.",
        f"Documents included: {len(documents)}.",
    ]
    for document in documents:
        lines.extend(
            [
                "",
                "---",
                "",
                f"## {document.path.parent.name}",
                "",
                f"Filename: `{document.path.relative_to(source).as_posix()}`",
                "",
                document.content,
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def output_paths(root: Path, count: int) -> dict[str, Path]:
    refs = root / "refs"
    return {
        "scripts": refs / f"latest-{count}-news-scripts.md",
        "metadata": refs / f"latest-{count}-news-meta.md",
    }


def discover_source(root: Path) -> Path:
    manifest = root / "refs" / "manifest.json"
    if not manifest.is_file():
        raise ValueError("no source given and refs/manifest.json does not exist")
    try:
        value = json.loads(manifest.read_text(encoding="utf-8")).get("source", "")
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read source from {manifest}: {error}") from error
    if not str(value).strip():
        raise ValueError(f"no source path recorded in {manifest}")
    return Path(str(value)).expanduser().resolve()


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=DEFAULT_ROOT, help=f"news root (default: {DEFAULT_ROOT})"
    )
    parser.add_argument("--source", type=Path, help="completed-news archive root")
    parser.add_argument(
        "--latest",
        type=int,
        default=DEFAULT_LATEST_BATCH_COUNT,
        help=f"maximum number of latest complete months (default: {DEFAULT_LATEST_BATCH_COUNT})",
    )
    parser.add_argument("--check", action="store_true", help="report stale outputs without rewriting them")
    parser.add_argument("--dry-run", action="store_true", help="show outputs without rewriting them")
    args = parser.parse_args(argv)
    if args.latest < 1:
        parser.error("--latest must be at least 1")
    return args


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    root = args.root.expanduser().resolve()
    if not root.is_dir():
        print(f"[error] news root not found: {root}", file=sys.stderr)
        return 2
    try:
        source = args.source.expanduser().resolve() if args.source else discover_source(root)
    except ValueError as error:
        print(f"[error] {error}", file=sys.stderr)
        return 2
    if not source.is_dir():
        print(f"[error] completed-news source not found: {source}", file=sys.stderr)
        return 2
    batches = discover_latest_batches(source, args.latest)
    if not batches:
        print("[error] no complete news months found", file=sys.stderr)
        return 1

    outputs = output_paths(root, len(batches))
    contents = {
        "scripts": render_bundle(source, "scripts", batches),
        "metadata": render_bundle(source, "metadata", batches),
    }
    stale = False
    for kind, path in outputs.items():
        changed = not path.is_file() or path.read_text(encoding="utf-8") != contents[kind]
        stale = stale or changed
        if args.check:
            print(f"{'stale' if changed else 'current'}: {path}")
        elif args.dry_run:
            print(f"{'would update' if changed else 'current'}: {path}")
        elif changed:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(contents[kind], encoding="utf-8")
            print(f"updated: {path}")
        else:
            print("reference file is up to date")
    return 1 if args.check and stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
