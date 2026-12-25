import io
import ssl
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from subprocess import CompletedProcess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from urllib.parse import urlunsplit

from yt_dlp import YoutubeDL

from scripts.cast_v2_client import CastProtocolError
from scripts.youtube_playlist_e2e import (
    E2EConfigurationError,
    E2EDeviceError,
    E2EConfig,
    E2EPlaybackFailure,
    PlaylistResolutionError,
    PlaylistItem,
    assert_no_fatal_logs,
    collect_device_logs,
    connect_device,
    load_dotenv,
    load_e2e_config,
    main,
    prepare_device,
    resolve_playlist,
    run_adb,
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
    def test_prefers_http_progressive_media_over_higher_quality_hls(self):
        cases = (
            ("http", "mp4", "video/mp4"),
            ("https", "mp4", "video/mp4"),
            ("http", "webm", "video/webm"),
            ("https", "webm", "video/webm"),
        )
        for protocol, extension, content_type in cases:
            with self.subTest(protocol=protocol, extension=extension):
                progressive_url = urlunsplit(
                    (protocol, "media.invalid", f"/progressive.{extension}", "", "")
                )
                metadata = {
                    "id": "progressive-preference",
                    "title": "Progressive preferred",
                    "formats": [
                        {
                            "format_id": "progressive",
                            "url": progressive_url,
                            "ext": extension,
                            "protocol": protocol,
                            "vcodec": "h264" if extension == "mp4" else "vp9",
                            "acodec": "aac" if extension == "mp4" else "opus",
                            "height": 480,
                            "tbr": 1000,
                        },
                        {
                            "format_id": "hls",
                            "url": urlunsplit(
                                ("https", "media.invalid", "/variant.m3u8", "", "")
                            ),
                            "manifest_url": urlunsplit(
                                ("https", "media.invalid", "/master.m3u8", "", "")
                            ),
                            "ext": "mp4",
                            "protocol": "m3u8_native",
                            "vcodec": "h264",
                            "acodec": "aac",
                            "height": 2160,
                            "tbr": 8000,
                        },
                    ],
                }
                with patch.object(
                    YoutubeDL,
                    "extract_info",
                    autospec=True,
                    side_effect=lambda downloader, _url, download: (
                        downloader.process_ie_result(metadata, download=download)
                    ),
                ):
                    items = resolve_playlist("playlist", 1)

                self.assertTrue(
                    items[0].stream_url == progressive_url,
                    "HTTP/HTTPS progressive media must be preferred over HLS",
                )
                self.assertEqual(items[0].content_type, content_type)

    def test_classifies_muxed_native_hls_mp4_as_hls_master(self):
        manifest_url = urlunsplit(
            ("https", "media.invalid", "/master.m3u8", "", "")
        )
        entry = {
            "title": "Muxed HLS",
            "url": urlunsplit(
                ("https", "media.invalid", "/variant.m3u8", "", "")
            ),
            "manifest_url": manifest_url,
            "ext": "mp4",
            "protocol": "m3u8_native",
            "vcodec": "h264",
            "acodec": "aac",
        }
        with patch(
            "scripts.youtube_playlist_e2e.YoutubeDL"
        ) as downloader_type:
            downloader_type.return_value.__enter__.return_value.extract_info.return_value = (
                entry
            )
            items = resolve_playlist("playlist", 1)

        self.assertEqual(items[0].content_type, "application/x-mpegURL")
        self.assertTrue(
            items[0].stream_url == manifest_url,
            "HLS must use the master manifest rather than the selected variant",
        )

    def test_rejects_muxed_native_hls_without_a_master_manifest(self):
        entry = {
            "title": "HLS without a master",
            "url": urlunsplit(
                ("https", "media.invalid", "/variant.m3u8", "", "")
            ),
            "ext": "mp4",
            "protocol": "m3u8_native",
            "vcodec": "h264",
            "acodec": "aac",
        }
        with patch(
            "scripts.youtube_playlist_e2e.YoutubeDL"
        ) as downloader_type:
            downloader_type.return_value.__enter__.return_value.extract_info.return_value = (
                entry
            )
            with self.assertRaises(PlaylistResolutionError):
                resolve_playlist("playlist", 1)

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

    def test_resolves_hls_master_when_progressive_stream_is_unavailable(self):
        manifest_url = "https://media.invalid/master/index.m3u8?sig=secret"
        fake_result = {
            "entries": [
                {
                    "title": "Overgrown",
                    "url": "https://media.invalid/video/index.m3u8",
                    "manifest_url": manifest_url,
                    "ext": "mp4",
                    "protocol": "m3u8_native",
                    "vcodec": "h264",
                    "acodec": "none",
                }
            ]
        }

        class HlsOnlyDownloader:
            def __init__(self, options):
                if (
                    "bestvideo[protocol=m3u8_native]"
                    not in options["format"]
                ):
                    raise RuntimeError("requested format is unavailable")

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

            def extract_info(self, _url, download):
                if download is not False:
                    raise AssertionError("resolver must not download media")
                return fake_result

        with patch(
            "scripts.youtube_playlist_e2e.YoutubeDL",
            HlsOnlyDownloader,
        ):
            try:
                items = resolve_playlist(
                    "https://youtube.invalid/playlist",
                    1,
                )
            except PlaylistResolutionError as error:
                self.fail(f"HLS master should be playable: {error}")

        self.assertEqual(items[0].stream_url, manifest_url)
        self.assertEqual(items[0].content_type, "application/x-mpegURL")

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

    def test_log_collection_includes_activity_manager_process_events(self):
        with patch(
            "scripts.youtube_playlist_e2e.run_adb",
            return_value="",
        ) as adb:
            collect_device_logs("192.168.50.132:5555")

        adb.assert_called_once_with(
            "192.168.50.132:5555",
            "logcat",
            "-d",
            "-v",
            "time",
            "CastService:D",
            "CastDiscovery:D",
            "CastV2Server:D",
            "CastActivity:D",
            "CastProtocol:D",
            "DeviceAuth:D",
            "ExoPlayerImplInternal:E",
            "AndroidRuntime:E",
            "ActivityManager:I",
            "*:S",
        )

    def test_logcat_rejects_every_cast_server_error_level_path(self):
        error_messages = (
            "Error accepting client",
            "Server error",
            "Cannot handle device auth: cert or key is null",
            "Client handler error",
        )

        for message in error_messages:
            with self.subTest(message=message), self.assertRaises(AssertionError):
                assert_no_fatal_logs(
                    "12-25 15:00:00.000 "
                    f"E/CastV2Server( 8731): {message}\n"
                )

    def test_logcat_rejects_realistic_receiver_process_death(self):
        with self.assertRaises(AssertionError):
            assert_no_fatal_logs(
                "12-25 15:00:00.000 "
                "I/ActivityManager( 1024): Process "
                "cz.blackhex.castreceiver (pid 8731) has died: fg TOP\n"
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

    def test_serial_adb_timeout_becomes_a_device_error(self):
        with patch(
            "scripts.youtube_playlist_e2e.subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                ["adb", "-s", "192.168.50.132:5555", "logcat", "-c"],
                30,
            ),
        ):
            with self.assertRaisesRegex(
                E2EDeviceError,
                r"adb logcat -c timed out after 30 seconds",
            ):
                run_adb("192.168.50.132:5555", "logcat", "-c")

    def test_adb_connect_timeout_becomes_a_device_error(self):
        with patch(
            "scripts.youtube_playlist_e2e.subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                ["adb", "connect", "192.168.50.132:5555"],
                15,
            ),
        ):
            with self.assertRaisesRegex(
                E2EDeviceError,
                r"adb connect .* timed out after 15 seconds",
            ):
                connect_device("192.168.50.132:5555")

    def test_serial_adb_nonzero_exit_becomes_a_device_error(self):
        with patch(
            "scripts.youtube_playlist_e2e.subprocess.run",
            return_value=CompletedProcess(
                ["adb", "-s", "192.168.50.132:5555", "get-state"],
                1,
                "",
                "error: device offline",
            ),
        ):
            with self.assertRaisesRegex(
                E2EDeviceError,
                r"adb get-state failed: error: device offline",
            ):
                run_adb("192.168.50.132:5555", "get-state")

    def test_adb_connect_nonzero_exit_becomes_a_device_error(self):
        with patch(
            "scripts.youtube_playlist_e2e.subprocess.run",
            return_value=CompletedProcess(
                ["adb", "connect", "192.168.50.132:5555"],
                1,
                "",
                "cannot connect",
            ),
        ):
            with self.assertRaisesRegex(
                E2EDeviceError,
                r"cannot connect to .*: cannot connect",
            ):
                connect_device("192.168.50.132:5555")

    def test_failed_log_collection_redacts_url_from_partial_output(self):
        stream_url = (
            "https://media.invalid/video.mp4?"
            "expire=9999999999&signature=secret-value"
        )
        with patch(
            "scripts.youtube_playlist_e2e.subprocess.run",
            return_value=CompletedProcess(
                ["adb", "-s", "192.168.50.132:5555", "logcat", "-d"],
                1,
                f"E/CastProtocol: LOAD failed for {stream_url}\n",
                "logcat read failed",
            ),
        ):
            with self.assertRaises(E2EDeviceError) as raised:
                run_adb("192.168.50.132:5555", "logcat", "-d")

        detail = str(raised.exception)
        self.assertNotIn(stream_url, detail)
        self.assertNotIn("secret-value", detail)
        self.assertIn("<redacted-url>", detail)

    def test_adb_timeout_is_wrapped_in_the_device_phase(self):
        config = E2EConfig(
            serial="192.168.50.132:5555",
            host="192.168.50.132",
            playlist_url="https://youtube.invalid/playlist",
            item_count=1,
            repo_root=Path("."),
        )
        item = PlaylistItem(
            1,
            "First",
            "https://media.invalid/1.mp4",
            "video/mp4",
        )

        with patch(
            "scripts.youtube_playlist_e2e.resolve_playlist",
            return_value=[item],
        ), patch(
            "scripts.youtube_playlist_e2e.subprocess.run",
            side_effect=subprocess.TimeoutExpired(
                ["adb", "connect", config.serial],
                15,
            ),
        ):
            with self.assertRaises(E2EPlaybackFailure) as raised:
                run_e2e(config)

        self.assertEqual(raised.exception.phase, "device")


class DevicePreparationTest(unittest.TestCase):
    def test_connects_clears_logs_stops_and_starts_in_order(self):
        config = E2EConfig(
            serial="192.168.50.132:5555",
            host="192.168.50.132",
            playlist_url="https://youtube.invalid/playlist",
            item_count=1,
            repo_root=Path("."),
        )
        calls = Mock()

        with patch(
            "scripts.youtube_playlist_e2e.connect_device",
        ) as connect, patch(
            "scripts.youtube_playlist_e2e.run_adb",
        ) as adb:
            calls.attach_mock(connect, "connect")
            calls.attach_mock(adb, "adb")
            prepare_device(config)

        self.assertEqual(
            calls.mock_calls,
            [
                call.connect(config.serial),
                call.adb(config.serial, "logcat", "-c"),
                call.adb(
                    config.serial,
                    "shell",
                    "am",
                    "force-stop",
                    "cz.blackhex.castreceiver",
                ),
                call.adb(
                    config.serial,
                    "shell",
                    "am",
                    "start",
                    "-n",
                    "cz.blackhex.castreceiver/.CastActivity",
                ),
            ],
        )


class E2ERunTest(unittest.TestCase):
    def run_with_client(self, client):
        config = E2EConfig(
            serial="192.168.50.132:5555",
            host="192.168.50.132",
            playlist_url="https://youtube.invalid/playlist",
            item_count=1,
            repo_root=Path("."),
        )
        item = PlaylistItem(
            1,
            "First",
            "https://media.invalid/1.mp4?sig=secret",
            "video/mp4",
        )
        with patch(
            "scripts.youtube_playlist_e2e.resolve_playlist",
            return_value=[item],
        ), patch(
            "scripts.youtube_playlist_e2e.prepare_device",
        ), patch(
            "scripts.youtube_playlist_e2e.connect_cast_client",
            return_value=client,
        ), patch(
            "scripts.youtube_playlist_e2e.collect_device_logs",
            return_value="D/CastProtocol: Media: LOAD\n",
        ):
            run_e2e(config)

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
        self.assertEqual(
            client.method_calls,
            [
                call.verify_device_auth(),
                call.launch("94D6EAF4"),
                call.load_and_wait(
                    "https://media.invalid/1.mp4",
                    "video/mp4",
                ),
                call.load_and_wait(
                    "https://media.invalid/2.mp4",
                    "video/mp4",
                ),
                call.close(),
            ],
        )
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

    def test_auth_protocol_failure_uses_protocol_phase(self):
        client = Mock()
        client.verify_device_auth.side_effect = CastProtocolError(
            "malformed device-auth response"
        )

        with self.assertRaises(E2EPlaybackFailure) as raised:
            self.run_with_client(client)

        self.assertEqual(raised.exception.phase, "protocol")
        client.launch.assert_not_called()
        client.close.assert_called_once_with()

    def test_launch_protocol_failure_uses_protocol_phase(self):
        client = Mock()
        client.launch.side_effect = CastProtocolError(
            "malformed receiver status"
        )

        with self.assertRaises(E2EPlaybackFailure) as raised:
            self.run_with_client(client)

        self.assertEqual(raised.exception.phase, "protocol")
        client.load_and_wait.assert_not_called()
        client.close.assert_called_once_with()

    def test_load_protocol_failure_uses_item_phase(self):
        client = Mock()
        client.load_and_wait.side_effect = CastProtocolError(
            "malformed media status"
        )

        with self.assertRaises(E2EPlaybackFailure) as raised:
            self.run_with_client(client)

        self.assertEqual(raised.exception.phase, "item-1")
        client.close.assert_called_once_with()

    def test_load_os_error_uses_item_phase(self):
        client = Mock()
        client.load_and_wait.side_effect = ConnectionResetError(
            "Cast socket reset"
        )

        with self.assertRaises(E2EPlaybackFailure) as raised:
            self.run_with_client(client)

        self.assertEqual(raised.exception.phase, "item-1")
        client.close.assert_called_once_with()

    def test_load_ssl_error_uses_item_phase(self):
        client = Mock()
        client.load_and_wait.side_effect = ssl.SSLError(
            "TLS connection closed"
        )

        with self.assertRaises(E2EPlaybackFailure) as raised:
            self.run_with_client(client)

        self.assertEqual(raised.exception.phase, "item-1")
        client.close.assert_called_once_with()

    def test_item_failure_redacts_stream_url_from_detail(self):
        stream_url = (
            "https://media.invalid/1.mp4?"
            "expire=9999999999&signature=secret-value"
        )
        client = Mock()
        client.load_and_wait.side_effect = ConnectionResetError(
            f"connection reset while loading {stream_url}"
        )

        with self.assertRaises(E2EPlaybackFailure) as raised:
            self.run_with_client(client)

        detail = str(raised.exception)
        self.assertNotIn(stream_url, detail)
        self.assertNotIn("secret-value", detail)
        self.assertIn("<redacted-url>", detail)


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

    def test_failure_output_redacts_urls_and_request_signatures(self):
        config = E2EConfig(
            serial="192.168.50.132:5555",
            host="192.168.50.132",
            playlist_url="https://youtube.invalid/playlist",
            item_count=1,
            repo_root=Path("."),
        )
        failure = E2EPlaybackFailure(
            "item-1",
            "request failed for https://media.invalid/video.mp4?"
            "expire=9999999999&signature=secret-value",
        )
        parser = Mock()
        parser.parse_args.return_value = SimpleNamespace()
        stderr = io.StringIO()

        with patch(
            "scripts.youtube_playlist_e2e.build_parser",
            return_value=parser,
        ), patch(
            "scripts.youtube_playlist_e2e.load_e2e_config",
            return_value=config,
        ), patch(
            "scripts.youtube_playlist_e2e.run_e2e",
            side_effect=failure,
        ), redirect_stderr(stderr):
            result = main()

        output = stderr.getvalue()
        self.assertEqual(result, 1)
        self.assertIn("E2E FAILED: item-1:", output)
        self.assertIn("<redacted-url>", output)
        self.assertNotIn("media.invalid", output)
        self.assertNotIn("secret-value", output)
