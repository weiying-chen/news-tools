import tempfile
import unittest
import zipfile
from pathlib import Path

import ref_news


def write_docx(path: Path, paragraphs: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document)


class RefNewsTests(unittest.TestCase):
    def test_default_root_is_news_folder(self) -> None:
        self.assertEqual(ref_news.DEFAULT_ROOT, Path.home() / "text" / "news")
        self.assertEqual(ref_news.DEFAULT_LATEST_BATCH_COUNT, 2)

    def test_selects_latest_complete_months_and_builds_two_bundles(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "翻譯完成稿"
            for month, story_name in [
                ("2026.10月", "Old story"),
                ("2026.11月", "November story"),
                ("2026.12月", "December story"),
            ]:
                story = source / "2026年" / month / "1201" / story_name
                write_docx(
                    story / f"{story_name}_final.docx",
                    ["中文旁白", f"{story_name} English narration."],
                )
                write_docx(
                    story / f"{story_name}_標題職銜_final.docx",
                    ["TITLE:", f"{story_name} English title"],
                )

            batches = ref_news.latest_batches(ref_news.discover_batches(source), 2)
            scripts = ref_news.render_bundle(source, "scripts", batches)
            metadata = ref_news.render_bundle(source, "metadata", batches)

        self.assertEqual(
            [batch.folder.name for batch in batches], ["2026.11月", "2026.12月"]
        )
        self.assertNotIn("Old story", scripts)
        self.assertIn("December story English narration.", scripts)
        self.assertNotIn("English title", scripts)
        self.assertIn("December story English title", metadata)

    def test_latest_discovery_skips_incomplete_months(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "翻譯完成稿"
            complete = source / "2026年" / "2026.11月" / "Story"
            write_docx(complete / "Story_final.docx", ["Script"])
            write_docx(complete / "Story_標題職銜_final.docx", ["Metadata"])
            incomplete = source / "2026年" / "2026.12月" / "New story"
            write_docx(incomplete / "New story_final.docx", ["Script only"])

            batches = ref_news.discover_latest_batches(source, 1)

        self.assertEqual([batch.folder.name for batch in batches], ["2026.11月"])

    def test_reads_final_txt_as_script(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            month = Path(temporary) / "2026年" / "2026.12月"
            story = month / "1201" / "TXT story"
            story.mkdir(parents=True)
            (story / "TXT story_final.txt").write_text(
                "First line\r\nSecond line\r\n", encoding="utf-8"
            )

            scripts, metadata = ref_news.discover_documents(month)

        self.assertEqual(metadata, [])
        self.assertEqual(scripts[0].content, "First line\nSecond line")

    def test_reads_legacy_big5_final_txt(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "Legacy_final.txt"
            path.write_bytes("中文內容\r\nEnglish line".encode("cp950"))

            content = ref_news.document_text(path)

        self.assertEqual(content, "中文內容\nEnglish line")

    def test_output_names_match_other_latest_generators(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outputs = ref_news.output_paths(root, 2)

        self.assertEqual(
            outputs,
            {
                "scripts": root / "refs" / "latest-2-news-scripts.md",
                "metadata": root / "refs" / "latest-2-news-meta.md",
            },
        )


if __name__ == "__main__":
    unittest.main()
