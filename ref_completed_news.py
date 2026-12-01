#!/usr/bin/env python3
"""Build separate Markdown references from completed news scripts and metadata."""

from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


DEFAULT_ROOT = Path.home() / "text" / "news"
W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"
META_SUFFIX = "_標題職銜_final.docx"


@dataclass(frozen=True)
class ReferenceDocument:
    path: Path
    content: str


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
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            return data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n").strip()
        except UnicodeDecodeError:
            continue
    raise ValueError(f"unsupported text encoding: {path}")


def discover_documents(
    year_root: Path,
    months: Sequence[str],
) -> tuple[list[ReferenceDocument], list[ReferenceDocument]]:
    scripts: list[ReferenceDocument] = []
    metadata: list[ReferenceDocument] = []
    for month in months:
        month_root = year_root / month
        if not month_root.is_dir():
            continue
        for path in sorted(month_root.rglob("*_final.*")):
            if not path.is_file() or path.name.startswith("~$"):
                continue
            lower_suffix = path.suffix.lower()
            if lower_suffix not in {".docx", ".txt"}:
                continue
            item = ReferenceDocument(path, document_text(path))
            if path.name.endswith(META_SUFFIX):
                metadata.append(item)
            elif path.name.endswith(("_final.docx", "_final.txt")):
                scripts.append(item)
    return scripts, metadata


def render_bundle(
    year_root: Path,
    kind: str,
    documents: Sequence[ReferenceDocument],
) -> str:
    label = "Final Script" if kind == "scripts" else "Title and SUPER Metadata"
    year_match = re.search(r"20\d{2}", year_root.name)
    year_label = f"{year_match.group(0)}年" if year_match else year_root.name
    lines = [
        f"# {year_label} November–December News {label} References",
        "",
        f"Complete {label.lower()} content from the selected completed-news archive months.",
        f"Documents included: {len(documents)}.",
    ]
    for document in documents:
        relative = document.path.relative_to(year_root).as_posix()
        story = document.path.parent.name
        lines.extend(
            [
                "",
                "---",
                "",
                f"## {story}",
                "",
                f"Filename: `{relative}`",
                "",
                document.content,
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def output_stem(year_root: Path, months: Sequence[str]) -> str:
    year = re.search(r"\d{4}", year_root.name)
    month_numbers = [re.search(r"\.(\d{1,2})月", month) for month in months]
    if year and all(month_numbers):
        joined = "-".join(match.group(1).zfill(2) for match in month_numbers if match)
        return f"{year.group(0)}-{joined}-news"
    return "completed-news"


def update(path: Path, content: str, *, check: bool, dry_run: bool) -> bool:
    current = path.read_text(encoding="utf-8") if path.is_file() else None
    changed = current != content
    if changed and not check and not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return changed


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="cached archive year folder")
    parser.add_argument("--month", action="append", required=True, dest="months")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    year_root = args.source.expanduser().resolve()
    if not year_root.is_dir():
        print(f"[error] source year folder not found: {year_root}", file=sys.stderr)
        return 2
    scripts, metadata = discover_documents(year_root, args.months)
    if not scripts or not metadata:
        print(
            f"[error] incomplete reference inputs: {len(scripts)} scripts, {len(metadata)} metadata",
            file=sys.stderr,
        )
        return 1

    refs = args.root.expanduser().resolve() / "refs"
    stem = output_stem(year_root, args.months)
    outputs = [
        (refs / f"{stem}-scripts.md", render_bundle(year_root, "scripts", scripts)),
        (refs / f"{stem}-meta.md", render_bundle(year_root, "metadata", metadata)),
    ]
    stale = False
    for path, content in outputs:
        changed = update(path, content, check=args.check, dry_run=args.dry_run)
        stale = stale or changed
        if args.check:
            print(f"{'stale' if changed else 'current'}: {path}")
        elif args.dry_run:
            print(f"{'would update' if changed else 'current'}: {path}")
        else:
            print(f"{'updated' if changed else 'current'}: {path}")
    return 1 if args.check and stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
