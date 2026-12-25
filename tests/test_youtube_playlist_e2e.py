import subprocess
import sys
import tempfile
import unittest
from subprocess import CompletedProcess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from scripts.youtube_playlist_e2e import (
    E2EConfigurationError,
    E2EDeviceError,
    E2EConfig,
    PlaylistResolutionError,
    PlaylistItem,
    assert_no_fatal_logs,
    connect_device,
    load_dotenv,
    load_e2e_config,
    resolve_playlist,
    run_e2e,
)


class DotenvTest(unittest.TestCase):
    def test_loads_quoted_values_and_ignores_comments(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "ANDROID_SERIAL=\"192.168.50.132:5555\"\n"
                "# comment\n"
                "YOUTUBE_PLAYLIST_ITEMS=2\n",
                encoding="utf-8",
            )

            self.assertEqual(
                load_dotenv(env_file),
                {
                    "ANDROID_SERIAL": "192.168.50.132:5555",
                    "YOUTUBE_PLAYLIST_ITEMS": "2",
                },
            )

    def test_rejects_missing_playlist_url(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "ANDROID_SERIAL=192.168.50.132:5555\n",
                encoding="utf-8",
            )
            args = SimpleNamespace(
                env_file=str(env_file),
                serial=None,
                host=None,
                playlist=None,
                items=None,
            )

            with self.assertRaisesRegex(
                E2EConfigurationError,
                "YOUTUBE_PLAYLIST_URL",
            ):
                load_e2e_config(args)

    def test_rejects_non_positive_playlist_item_count(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "ANDROID_SERIAL=192.168.50.132:5555\n"
                "YOUTUBE_PLAYLIST_URL=https://youtube.invalid/list\n"
                "YOUTUBE_PLAYLIST_ITEMS=0\n",
                encoding="utf-8",
            )
            args = SimpleNamespace(
                env_file=str(env_file),
                serial=None,
                host=None,
                playlist=None,
                items=None,
            )

            with self.assertRaisesRegex(
                E2EConfigurationError,
                "greater than zero",
            ):
                load_e2e_config(args)


class PlaylistResolverTest(unittest.TestCase):
    def test_resolves_requested_number_of_progressive_entries(self):
        fake_result = {
            "entries": [
                {
                    "title": "Spring",
                    "url": "https://media.invalid/spring.mp4?sig=secret-one",
                    "ext": "mp4",
                    "vcodec": "h264",
                    "acodec": "aac",
                },
                {
                    "title": "Sintel",
                    "url": "https://media.invalid/sintel.mp4?sig=secret-two",
                    "ext": "mp4",
                    "vcodec": "h264",
                    "acodec": "aac",
                },
            ]
        }

        with patch(
            "scripts.youtube_playlist_e2e.YoutubeDL"
        ) as downloader_type:
            downloader_type.return_value.__enter__.return_value.extract_info.return_value = (
                fake_result
            )
            items = resolve_playlist("https://youtube.invalid/playlist", 2)

        self.assertEqual([item.title for item in items], ["Spring", "Sintel"])
        self.assertEqual([item.content_type for item in items], [
            "video/mp4",
            "video/mp4",
        ])

    def test_rejects_too_few_playable_entries(self):
        with patch(
            "scripts.youtube_playlist_e2e.YoutubeDL"
        ) as downloader_type:
            downloader_type.return_value.__enter__.return_value.extract_info.return_value = {
                "entries": [{"title": "Unavailable", "url": None}]
            }

            with self.assertRaises(PlaylistResolutionError):
                resolve_playlist("https://youtube.invalid/playlist", 2)

    def test_reports_missing_yt_dlp_dependency(self):
        with patch("scripts.youtube_playlist_e2e.YoutubeDL", None):
            with self.assertRaisesRegex(
                PlaylistResolutionError,
                "requirements-dev.txt",
            ):
                resolve_playlist("https://youtube.invalid/playlist", 2)


class DeviceEvidenceTest(unittest.TestCase):
    def test_clean_logcat_has_no_fatal_events(self):
        assert_no_fatal_logs(
            "D/CastV2Server: Client connected\n"
            "D/CastProtocol: Media: LOAD\n"
        )

    def test_logcat_rejects_exoplayer_failure(self):
        with self.assertRaises(AssertionError):
            assert_no_fatal_logs(
                "12-25 15:00:00.000 "
                "E/ExoPlayerImplInternal( 8731): Playback error\n"
            )


class DeviceConnectionTest(unittest.TestCase):
    def test_rejects_an_unauthorized_adb_target(self):
        with patch(
            "scripts.youtube_playlist_e2e.subprocess.run",
            return_value=CompletedProcess(
                ["adb", "connect"], 0, "connected\n", ""
            ),
        ), patch(
            "scripts.youtube_playlist_e2e.run_adb",
            return_value="unauthorized",
        ):
            with self.assertRaisesRegex(E2EDeviceError, "not authorized"):
                connect_device("192.168.50.132:5555")


class E2ERunTest(unittest.TestCase):
    def test_builds_cast_sequence_for_each_playlist_item(self):
        config = E2EConfig(
            serial="192.168.50.132:5555",
            host="192.168.50.132",
            playlist_url="https://youtube.invalid/playlist",
            item_count=2,
            repo_root=Path("."),
        )
        items = [
            PlaylistItem(1, "First", "https://media.invalid/1.mp4", "video/mp4"),
            PlaylistItem(2, "Second", "https://media.invalid/2.mp4", "video/mp4"),
        ]
        client = Mock()
        client.launch.return_value = "transport-0"

        with patch(
            "scripts.youtube_playlist_e2e.run_adb"
        ) as adb, patch(
            "scripts.youtube_playlist_e2e.connect_device"
        ) as connect_device, patch(
            "scripts.youtube_playlist_e2e.resolve_playlist",
            return_value=items,
        ), patch(
            "scripts.youtube_playlist_e2e.CastV2Client.connect",
            return_value=client,
        ), patch(
            "scripts.youtube_playlist_e2e.collect_device_logs",
            return_value="D/CastProtocol: Media: LOAD\n",
        ):
            run_e2e(config)

        self.assertEqual(client.load_and_wait.call_count, 2)
        client.load_and_wait.assert_has_calls(
            [
                call("https://media.invalid/1.mp4", "video/mp4"),
                call("https://media.invalid/2.mp4", "video/mp4"),
            ]
        )
        connect_device.assert_called_once_with(config.serial)
        client.verify_device_auth.assert_called_once_with()
        client.launch.assert_called_once_with("94D6EAF4")
        self.assertIn(
            call(
                "192.168.50.132:5555",
                "shell",
                "am",
                "force-stop",
                "cz.blackhex.castreceiver",
            ),
            adb.mock_calls,
        )


class CliEntryPointTest(unittest.TestCase):
    def test_direct_script_entry_point_exposes_help(self):
        repo_root = Path(__file__).resolve().parents[1]

        completed = subprocess.run(
            [
                sys.executable,
                str(repo_root / "scripts" / "youtube_playlist_e2e.py"),
                "--help",
            ],
            cwd=repo_root,
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--env-file", completed.stdout)
