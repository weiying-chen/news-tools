import importlib.util
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


REVIEW_MODULE_PATH = Path(__file__).resolve().parents[1] / 'review_news.py'


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


review_module = load_module('review_news', REVIEW_MODULE_PATH)


class ReviewNewsTest(unittest.TestCase):
    def test_terminal_q_interrupts_player_wait_and_restores_terminal(self) -> None:
        player = mock.Mock()
        player.poll.return_value = None
        stdin = mock.Mock()
        stdin.isatty.return_value = True
        stdin.fileno.return_value = 9
        original_settings = ['terminal settings']

        with (
            mock.patch.object(review_module.termios, 'tcgetattr', return_value=original_settings),
            mock.patch.object(review_module.termios, 'tcsetattr') as restore,
            mock.patch.object(review_module.tty, 'setcbreak'),
            mock.patch.object(review_module.select, 'select', return_value=([9], [], [])),
            mock.patch.object(review_module.os, 'read', return_value=b'q'),
        ):
            with self.assertRaises(KeyboardInterrupt):
                review_module.wait_for_player(player, stdin=stdin)

        restore.assert_called_once_with(9, review_module.termios.TCSADRAIN, original_settings)

    def test_review_prepares_untimed_narration_mp3s_from_body_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            (directory / 'body.txt').write_text(
                '0016\nFirst spoken narration line\n',
                encoding='utf-8',
            )
            original = directory / 'First spoken narration line.mp3'
            original.touch()

            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                renamed = review_module.prepare_narration_files(directory)

            self.assertEqual(renamed, 1)
            self.assertEqual(output.getvalue(), '')
            self.assertFalse(original.exists())
            self.assertTrue((directory / '1_0016.mp3').is_file())

    def test_review_retimes_existing_mp3_from_body_ordinal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            (directory / 'body.txt').write_text(
                '0030\nFirst line\n0057\nSecond line\n0123\nThird line\n',
                encoding='utf-8',
            )
            (directory / '1_0030.mp3').touch()
            (directory / '2_0057.mp3').touch()
            stale = directory / '3_0124.mp3'
            stale.touch()

            renamed = review_module.prepare_narration_files(directory)

            self.assertEqual(renamed, 1)
            self.assertFalse(stale.exists())
            self.assertTrue((directory / '3_0123.mp3').is_file())

    def test_review_stops_when_body_timecodes_and_mp3s_do_not_match(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            (directory / 'body.txt').write_text(
                '0016\nFirst line\n0035\nSecond line\n',
                encoding='utf-8',
            )
            (directory / '1_0016.mp3').touch()
            (directory / '3_0100.mp3').touch()

            with self.assertRaisesRegex(
                ValueError,
                'missing MP3.*2_0035.*extra MP3.*3_0100.mp3',
            ):
                review_module.prepare_narration_files(directory)

    def test_timestamped_mp3_filename_becomes_timeline_clip(self) -> None:
        clip = review_module.parse_narration_clip(Path('2_0118.mp3'))

        self.assertEqual(clip.start_seconds, 78)
        self.assertEqual(clip.path, Path('2_0118.mp3'))

    def test_invalid_seconds_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, 'seconds'):
            review_module.parse_narration_clip(Path('1_0168.mp3'))

    def test_current_directory_discovers_video_and_orders_clips_by_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            (directory / 'story.webm').touch()
            (directory / '2_0118.mp3').touch()
            (directory / '1_0034.mp3').touch()
            (directory / 'notes.mp3').touch()

            video, clips = review_module.discover_media(directory)

        self.assertEqual(video.name, 'story.webm')
        self.assertEqual([clip.path.name for clip in clips], ['1_0034.mp3', '2_0118.mp3'])

    def test_multiple_videos_require_an_explicit_choice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            (directory / 'first.mp4').touch()
            (directory / 'second.webm').touch()
            (directory / '1_0015.mp3').touch()

            with self.assertRaisesRegex(ValueError, 'multiple video'):
                review_module.discover_media(directory)

    def test_ffmpeg_command_places_and_trims_each_clip(self) -> None:
        clips = [
            review_module.NarrationClip(Path('/story/1_0015.mp3'), 15),
            review_module.NarrationClip(Path('/story/2_0042.mp3'), 42),
        ]

        command = review_module.build_ffmpeg_command(
            ffmpeg='ffmpeg',
            video=Path('/story/video.webm'),
            clips=clips,
            video_duration=70.0,
            output=Path('/cache/mixed.flac'),
            english_volume=0.8,
        )

        self.assertEqual(command[:7], [
            'ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i',
            '/story/video.webm',
        ])
        self.assertIn('/story/1_0015.mp3', command)
        self.assertIn('/story/2_0042.mp3', command)
        graph = command[command.index('-filter_complex') + 1]
        self.assertIn('[0:a]aresample=48000', graph)
        self.assertIn('atrim=duration=27', graph)
        self.assertIn('adelay=15000:all=1', graph)
        self.assertIn('atrim=duration=28', graph)
        self.assertIn('adelay=42000:all=1', graph)
        self.assertIn('volume=0.8[english]', graph)
        self.assertIn(
            '[original][english]amix=inputs=2:duration=first:normalize=0[out]',
            graph,
        )
        self.assertEqual(command[command.index('-c:a') + 1], 'flac')
        self.assertNotIn('-b:a', command)
        self.assertEqual(command[-1], '/cache/mixed.flac')

    def test_chapter_file_marks_each_narration_start_with_its_filename(self) -> None:
        clips = [
            review_module.NarrationClip(Path('/story/1_0015.mp3'), 15),
            review_module.NarrationClip(Path('/story/2_0042.mp3'), 42),
        ]
        with tempfile.TemporaryDirectory() as tmp_dir:
            chapters = Path(tmp_dir) / 'chapters.ffmetadata'

            review_module.write_chapter_file(chapters, clips, video_duration=70.0)

            content = chapters.read_text(encoding='utf-8')

        self.assertIn('START=15000\nEND=42000\ntitle=1_0015.mp3', content)
        self.assertIn('START=42000\nEND=70000\ntitle=2_0042.mp3', content)

    def test_review_shortcuts_move_between_narration_chapters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            input_config = Path(tmp_dir) / 'input.conf'

            review_module.write_input_config(input_config)

            self.assertEqual(
                input_config.read_text(encoding='utf-8'),
                ''.join(
                    [
                        'LEFT seek -5 relative+exact\n',
                        'RIGHT seek 5 relative+exact\n',
                        'Ctrl+LEFT add chapter -1\n',
                        'Ctrl+RIGHT add chapter 1\n',
                    ]
                ),
            )

    def test_unchanged_sources_reuse_cached_timeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            directory = Path(tmp_dir)
            video = directory / 'story.webm'
            mp3 = directory / '1_0015.mp3'
            output = directory / 'english.m4a'
            manifest = directory / 'manifest.json'
            video.write_bytes(b'video')
            mp3.write_bytes(b'audio')
            output.write_bytes(b'timeline')
            fingerprint = review_module.source_fingerprint(
                video,
                [review_module.NarrationClip(mp3, 15)],
            )
            manifest.write_text(json.dumps(fingerprint), encoding='utf-8')

            self.assertTrue(
                review_module.cache_is_current(
                    output,
                    manifest,
                    fingerprint,
                )
            )

    def test_mpv_command_selects_the_pre_mixed_external_timeline(self) -> None:
        command = review_module.build_mpv_command(
            mpv='mpv',
            video=Path('/story/video.webm'),
            timeline=Path('/cache/english.m4a'),
            chapters=Path('/cache/chapters.ffmetadata'),
            input_config=Path('/cache/input.conf'),
            window_title='review-news-123',
        )

        self.assertEqual(command[0], 'mpv')
        self.assertIn('--external-file=/cache/english.m4a', command)
        self.assertIn('--chapters-file=/cache/chapters.ffmetadata', command)
        self.assertIn('--input-conf=/cache/input.conf', command)
        self.assertIn('--aid=2', command)
        self.assertNotIn('--vo=sdl', command)
        self.assertNotIn('--ao=pulse', command)
        self.assertNotIn('--hwdec=auto', command)
        self.assertIn('--profile=fast', command)
        self.assertIn('--autofit=1280x720', command)
        self.assertIn('--geometry=50%:50%', command)
        self.assertIn('--focus-on=all', command)
        self.assertIn('--no-window-minimized', command)
        self.assertIn('--keep-open=yes', command)
        self.assertIn('--title=review-news-123', command)
        self.assertFalse(any(arg.startswith('--lavfi-complex=') for arg in command))
        self.assertEqual(command[-1], '/story/video.webm')

    def test_windows_center_command_targets_named_window(self) -> None:
        command = review_module.build_windows_center_command(
            powershell='powershell.exe',
            window_title='review-news-123',
        )

        self.assertEqual(command[:3], [
            'powershell.exe', '-NoProfile', '-NonInteractive',
        ])
        script = command[command.index('-Command') + 1]
        self.assertIn("$title = 'review-news-123'", script)
        self.assertNotIn('$args[0]', script)
        self.assertIn('FindWindow', script)
        self.assertIn('ShowWindow', script)
        self.assertIn('SetForegroundWindow', script)
        self.assertIn('SwitchToThisWindow', script)
        self.assertIn('SetWindowPos', script)
        self.assertIn('new IntPtr(-1)', script)
        self.assertIn('new IntPtr(-2)', script)
        self.assertIn('SystemParametersInfo', script)

    def test_windows_stop_command_terminates_named_window_process(self) -> None:
        command = review_module.build_windows_stop_command(
            powershell='powershell.exe',
            window_title='review-news-123',
        )

        self.assertEqual(command[:3], [
            'powershell.exe', '-NoProfile', '-NonInteractive',
        ])
        script = command[command.index('-Command') + 1]
        self.assertIn("$title = 'review-news-123'", script)
        self.assertNotIn('$args[0]', script)
        self.assertIn('FindWindow', script)
        self.assertIn('GetWindowThreadProcessId', script)
        self.assertIn('Stop-Process', script)

    def test_windows_stop_finds_player_after_window_title_changes(self) -> None:
        command = review_module.build_windows_stop_command(
            powershell='powershell.exe',
            window_title='review-news-123',
        )

        script = command[command.index('-Command') + 1]
        self.assertIn('Get-CimInstance Win32_Process', script)
        self.assertIn("$_.Name -ieq 'mpv.exe'", script)
        self.assertIn('$_.CommandLine', script)
        self.assertIn('--title=$title', script)
        self.assertIn('Stop-Process -Id $targetProcessId', script)

    def test_wsl_center_helper_does_not_share_mpv_terminal(self) -> None:
        player = mock.Mock()
        player.wait.return_value = 0
        with (
            mock.patch.object(review_module, 'running_in_wsl', return_value=True),
            mock.patch.object(
                review_module,
                'find_windows_mpv',
                return_value='/mnt/c/Program Files/MPV Player/mpv.exe',
            ),
            mock.patch.object(
                review_module,
                'to_windows_path',
                side_effect=[
                    r'\\wsl.localhost\Ubuntu\story\video.webm',
                    r'\\wsl.localhost\Ubuntu\cache\english.m4a',
                    r'\\wsl.localhost\Ubuntu\cache\chapters.ffmetadata',
                    r'\\wsl.localhost\Ubuntu\cache\input.conf',
                ],
            ),
            mock.patch.object(
                review_module.shutil,
                'which',
                side_effect=lambda name: (
                    'powershell.exe' if name == 'powershell.exe' else None
                ),
            ),
            mock.patch.object(
                review_module.subprocess,
                'Popen',
                return_value=player,
            ) as popen,
            mock.patch.object(
                review_module.subprocess,
                'run',
            ) as run,
        ):
            review_module.play_video(
                mpv='mpv',
                video=Path('/story/video.webm'),
                timeline=Path('/cache/english.m4a'),
                chapters=Path('/cache/chapters.ffmetadata'),
                input_config=Path('/cache/input.conf'),
            )

        player_command = popen.call_args.args[0]
        self.assertEqual(
            player_command[0],
            '/mnt/c/Program Files/MPV Player/mpv.exe',
        )
        self.assertIn(
            r'--external-file=\\wsl.localhost\Ubuntu\cache\english.m4a',
            player_command,
        )
        self.assertIn(
            r'--chapters-file=\\wsl.localhost\Ubuntu\cache\chapters.ffmetadata',
            player_command,
        )
        self.assertIn(
            r'--input-conf=\\wsl.localhost\Ubuntu\cache\input.conf',
            player_command,
        )
        self.assertEqual(
            player_command[-1],
            r'\\wsl.localhost\Ubuntu\story\video.webm',
        )
        self.assertEqual(run.call_args.kwargs['stdout'], review_module.subprocess.DEVNULL)
        self.assertEqual(run.call_args.kwargs['stderr'], review_module.subprocess.DEVNULL)

    def test_ctrl_c_taskkills_the_named_windows_player(self) -> None:
        player = mock.Mock()
        player.wait.side_effect = [KeyboardInterrupt, 0]
        run_results = [
            review_module.subprocess.CompletedProcess([], 0),
            review_module.subprocess.CompletedProcess([], 0),
            review_module.subprocess.CompletedProcess([], 0),
        ]
        with (
            mock.patch.object(review_module, 'running_in_wsl', return_value=True),
            mock.patch.object(review_module, 'find_windows_mpv', return_value='mpv.exe'),
            mock.patch.object(review_module, 'to_windows_path', side_effect=lambda path: str(path)),
            mock.patch.object(
                review_module.shutil,
                'which',
                side_effect=lambda name: name,
            ),
            mock.patch.object(review_module.subprocess, 'Popen', return_value=player),
            mock.patch.object(
                review_module.subprocess,
                'run',
                side_effect=run_results,
            ) as run,
        ):
            with self.assertRaises(KeyboardInterrupt):
                review_module.play_video(
                    mpv='mpv',
                    video=Path('/story/video.webm'),
                    timeline=Path('/cache/english.m4a'),
                    chapters=Path('/cache/chapters.ffmetadata'),
                    input_config=Path('/cache/input.conf'),
                )

        taskkill_commands = [
            call.args[0]
            for call in run.call_args_list
            if call.args[0][0] == 'taskkill.exe'
        ]
        self.assertEqual(
            taskkill_commands,
            [['taskkill.exe', '/FI', mock.ANY, '/T', '/F']],
        )
        self.assertRegex(
            taskkill_commands[0][2],
            r'^WINDOWTITLE eq review-news-\d+$',
        )
        player.terminate.assert_called_once_with()
        self.assertEqual(player.wait.call_args_list, [mock.call(), mock.call(timeout=5)])

    def test_ctrl_c_always_stops_the_actual_windows_player_pid(self) -> None:
        player = mock.Mock()
        player.wait.side_effect = [KeyboardInterrupt, 0]
        with (
            mock.patch.object(review_module, 'running_in_wsl', return_value=True),
            mock.patch.object(review_module, 'find_windows_mpv', return_value='mpv.exe'),
            mock.patch.object(review_module, 'to_windows_path', side_effect=lambda path: str(path)),
            mock.patch.object(review_module.shutil, 'which', side_effect=lambda name: name),
            mock.patch.object(review_module.subprocess, 'Popen', return_value=player),
            mock.patch.object(
                review_module.subprocess,
                'run',
                return_value=review_module.subprocess.CompletedProcess([], 0),
            ) as run,
        ):
            with self.assertRaises(KeyboardInterrupt):
                review_module.play_video(
                    mpv='mpv',
                    video=Path('/story/video.webm'),
                    timeline=Path('/cache/english.m4a'),
                    chapters=Path('/cache/chapters.ffmetadata'),
                    input_config=Path('/cache/input.conf'),
                )

        stop_commands = [
            call.args[0]
            for call in run.call_args_list
            if 'GetWindowThreadProcessId' in ' '.join(call.args[0])
        ]
        self.assertEqual(len(stop_commands), 1)

    def test_ctrl_c_uses_windows_stop_when_taskkill_is_unavailable(self) -> None:
        player = mock.Mock()
        player.wait.side_effect = [KeyboardInterrupt, 0]
        run_results = [
            review_module.subprocess.CompletedProcess([], 0),
            review_module.subprocess.CompletedProcess([], 0),
        ]
        with (
            mock.patch.object(review_module, 'running_in_wsl', return_value=True),
            mock.patch.object(review_module, 'find_windows_mpv', return_value='mpv.exe'),
            mock.patch.object(review_module, 'to_windows_path', side_effect=lambda path: str(path)),
            mock.patch.object(
                review_module.shutil,
                'which',
                side_effect=lambda name: (
                    'powershell.exe' if name == 'powershell.exe' else None
                ),
            ),
            mock.patch.object(review_module.subprocess, 'Popen', return_value=player),
            mock.patch.object(
                review_module.subprocess,
                'run',
                side_effect=run_results,
            ) as run,
        ):
            with self.assertRaises(KeyboardInterrupt):
                review_module.play_video(
                    mpv='mpv',
                    video=Path('/story/video.webm'),
                    timeline=Path('/cache/english.m4a'),
                    chapters=Path('/cache/chapters.ffmetadata'),
                    input_config=Path('/cache/input.conf'),
                )

        stop_command = run.call_args_list[1].args[0]
        stop_script = stop_command[stop_command.index('-Command') + 1]
        self.assertIn('GetWindowThreadProcessId', stop_script)
        self.assertRegex(stop_script, r"\$title = 'review-news-\d+'")
        self.assertNotIn('$args[0]', stop_script)
        player.terminate.assert_called_once_with()
        self.assertEqual(player.wait.call_args_list, [mock.call(), mock.call(timeout=5)])

    def test_ctrl_c_exits_review_quietly_with_status_130(self) -> None:
        error = io.StringIO()
        with (
            mock.patch.object(review_module, 'prepare_narration_files', side_effect=KeyboardInterrupt),
            contextlib.redirect_stderr(error),
        ):
            result = review_module.main([])

        self.assertEqual(result, 130)
        self.assertEqual(error.getvalue(), '[stopped] review closed\n')

    def test_cache_uses_fast_lossless_mixed_audio(self) -> None:
        output, manifest = review_module.cache_paths(
            Path('/story'),
            Path('/cache'),
        )

        self.assertEqual(output.name, 'mixed-timeline.mka')
        self.assertEqual(manifest.name, 'manifest.json')


if __name__ == '__main__':
    unittest.main()
