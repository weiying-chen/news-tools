import importlib.util
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "ref_completed_news.py"


def load_module():
    spec = importlib.util.spec_from_file_location("ref_completed_news", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write_docx(path: Path, paragraphs: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p>' for text in paragraphs
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("word/document.xml", document)


class CompletedNewsReferenceTest(unittest.TestCase):
    def test_builds_separate_script_and_meta_markdown_bundles(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "news-reference-2026-11-12"
            story = source / "2026.11月" / "1124" / "Example story"
            write_docx(story / "Example story_final.docx", ["中文旁白", "English narration."])
            write_docx(
                story / "Example story_標題職銜_final.docx",
                ["TITLE:", "English title", "PEOPLE:", "Volunteer | Example"],
            )

            scripts, metadata = module.discover_documents(
                source,
                ["2026.11月", "2026.12月"],
            )
            script_markdown = module.render_bundle(source, "scripts", scripts)
            meta_markdown = module.render_bundle(source, "metadata", metadata)

        self.assertEqual([item.path.name for item in scripts], ["Example story_final.docx"])
        self.assertEqual(
            [item.path.name for item in metadata],
            ["Example story_標題職銜_final.docx"],
        )
        self.assertIn("English narration.", script_markdown)
        self.assertTrue(script_markdown.startswith("# 2026年 November–December"))
        self.assertNotIn("English title", script_markdown)
        self.assertIn("English title", meta_markdown)
        self.assertIn(
            "2026.11月/1124/Example story/Example story_final.docx",
            script_markdown,
        )

    def test_reads_final_txt_as_a_script(self) -> None:
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "archive" / "2026年"
            story = source / "2026.12月" / "1201" / "TXT story"
            story.mkdir(parents=True)
            path = story / "TXT story_final.txt"
            path.write_text("First line\r\nSecond line\r\n", encoding="utf-8")

            scripts, metadata = module.discover_documents(source, ["2026.12月"])

        self.assertEqual(metadata, [])
        self.assertEqual(scripts[0].content, "First line\nSecond line")


if __name__ == "__main__":
    unittest.main()
