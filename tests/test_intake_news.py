import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import intake_news


class NewsIntakeTest(unittest.TestCase):
    def test_import_copies_one_dated_docx_then_runs_setup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads = root / "Downloads"
            downloads.mkdir()
            workspace = root / "news"
            source = downloads / "(1207)尼社工系家訪.docx"
            source.write_bytes(b"news")
            (downloads / "unrelated.docx").touch()
            headline = "藍毘尼佛教大學 社工系實務課程"
            video = downloads / f"{headline}｜#大愛新聞 #田野調查 #貧窮陷阱 - 大愛新聞DaaiNews (720p, h264).mp4"
            video.write_bytes(b"video")
            (downloads / "unrelated.mp4").write_bytes(b"other")
            with (
                patch.object(intake_news.setup_news, "extract_docx_paragraphs", return_value=["", headline]),
                patch.object(intake_news.setup_news, "run", return_value=0) as setup,
            ):
                self.assertEqual(intake_news.intake(downloads, workspace, prepare=True), 0)
            target = workspace / "尼社工系家訪.docx"
            self.assertEqual(target.read_bytes(), b"news")
            self.assertTrue(source.exists())
            self.assertEqual(setup.call_args.args[0].input, str(target))
            self.assertEqual(setup.call_args.args[0].video, str(workspace / video.name))
            self.assertEqual((workspace / video.name).read_bytes(), b"video")
            self.assertTrue(video.exists())
            self.assertFalse((workspace / "unrelated.mp4").exists())

    def test_import_without_matching_video_leaves_download_to_setup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads = root / "Downloads"
            downloads.mkdir()
            workspace = root / "news"
            workspace.mkdir()
            (downloads / "(1207)Story.docx").touch()
            (workspace / "old-story.mp4").write_bytes(b"old video")
            with (
                patch.object(intake_news.setup_news, "extract_docx_paragraphs", return_value=["A different headline"]),
                patch.object(intake_news.setup_news, "run", return_value=0) as setup,
            ):
                self.assertEqual(intake_news.intake(downloads, workspace, prepare=True), 0)
            self.assertEqual(setup.call_args.args[0].video, "")
            self.assertTrue(setup.call_args.args[0].ignore_existing_video)

    def test_busy_workspace_blocks_import_before_copying(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads = root / "Downloads"
            workspace = root / "news"
            downloads.mkdir()
            workspace.mkdir()
            (downloads / "(1207)Story.docx").touch()
            (workspace / "body.txt").write_text("work in progress")
            with patch.object(intake_news.setup_news, "run") as setup:
                self.assertEqual(intake_news.intake(downloads, workspace, prepare=True), 1)
            setup.assert_not_called()
            self.assertFalse((workspace / "Story.docx").exists())

    def test_move_requires_one_match_or_explicit_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            downloads = root / "Downloads"
            downloads.mkdir()
            workspace = root / "news"
            first = downloads / "(1207)Story.docx"
            first.write_bytes(b"first")
            second = downloads / "（1208）Other.docx"
            second.write_bytes(b"second")
            self.assertEqual(intake_news.intake(downloads, workspace, prepare=False), 1)
            self.assertEqual(intake_news.intake(downloads, workspace, prepare=False, filename=first.name), 0)
            self.assertEqual((workspace / "Story.docx").read_bytes(), b"first")
            self.assertFalse(first.exists())
            self.assertTrue(second.exists())
