import tempfile
import unittest
from subprocess import CompletedProcess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.youtube_playlist_e2e import (
    E2EConfigurationError,
    PlaylistResolutionError,
    load_dotenv,
    load_e2e_config,
    resolve_playlist,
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
