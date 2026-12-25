import argparse
import re
import ssl
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

try:
    from yt_dlp import YoutubeDL
except ModuleNotFoundError:
    YoutubeDL = None

if __package__:
    from scripts.cast_v2_client import (
        CastProtocolError,
        CastV2Client,
    )
else:
    from cast_v2_client import (
        CastProtocolError,
        CastV2Client,
    )


@dataclass(frozen=True)
class E2EConfig:
    serial: str
    host: str
    playlist_url: str
    item_count: int
    repo_root: Path


@dataclass(frozen=True)
class PlaylistItem:
    index: int
    title: str
    stream_url: str
    content_type: str


class E2EConfigurationError(RuntimeError):
    pass


_URL_PATTERN = re.compile(
    r"\b(?:https?|rtsp)://[^\s<>'\"]+",
    re.IGNORECASE,
)


def _redact_urls(detail: str) -> str:
    return _URL_PATTERN.sub("<redacted-url>", detail)


class E2EDeviceError(RuntimeError):
    def __init__(self, detail: str):
        super().__init__(_redact_urls(detail))


class E2EPlaybackFailure(RuntimeError):
    def __init__(self, phase: str, detail: str):
        self.phase = phase
        super().__init__(_redact_urls(detail))


class PlaylistResolutionError(RuntimeError):
    pass


def run_adb(serial: str, *args: str) -> str:
    try:
        completed = subprocess.run(
            ["adb", "-s", serial, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )
    except subprocess.TimeoutExpired as error:
        raise E2EDeviceError(
            f"adb {' '.join(args)} timed out after "
            f"{error.timeout} seconds"
        ) from error
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise E2EDeviceError(
            f"adb {' '.join(args)} failed: {output[:300]}"
        )
    return completed.stdout.strip()


def connect_device(serial: str) -> None:
    try:
        completed = subprocess.run(
            ["adb", "connect", serial],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired as error:
        raise E2EDeviceError(
            f"adb connect to {serial} timed out after "
            f"{error.timeout} seconds"
        ) from error
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise E2EDeviceError(f"cannot connect to {serial}: {output[:200]}")
    state = run_adb(serial, "get-state")
    if state != "device":
        raise E2EDeviceError(
            f"{serial} is not authorized and ready; state={state!r}"
        )


def prepare_device(config: E2EConfig) -> None:
    connect_device(config.serial)
    run_adb(config.serial, "logcat", "-c")
    run_adb(
        config.serial,
        "shell",
        "am",
        "force-stop",
        "cz.blackhex.castreceiver",
    )
    run_adb(
        config.serial,
        "shell",
        "am",
        "start",
        "-n",
        "cz.blackhex.castreceiver/.CastActivity",
    )


def connect_cast_client(config: E2EConfig) -> CastV2Client:
    deadline = time.monotonic() + 30.0
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return CastV2Client.connect(config.host, 8009, timeout=3.0)
        except (OSError, TimeoutError, ssl.SSLError) as error:
            last_error = error
            time.sleep(0.5)
    raise E2EDeviceError(
        f"Cast port 8009 did not become ready: {last_error}"
    )


def load_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise E2EConfigurationError(f"missing environment file: {path}")
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise E2EConfigurationError(
                f"{path}:{line_number}: expected KEY=VALUE"
            )
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key.replace("_", "a").isalnum():
            raise E2EConfigurationError(
                f"{path}:{line_number}: invalid key {key!r}"
            )
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def load_e2e_config(args: argparse.Namespace) -> E2EConfig:
    env = load_dotenv(Path(args.env_file))
    serial = (
        args.serial
        if args.serial is not None
        else env.get("ANDROID_SERIAL", "")
    )
    playlist_url = (
        args.playlist
        if args.playlist is not None
        else env.get("YOUTUBE_PLAYLIST_URL", "")
    )
    raw_item_count = (
        args.items
        if args.items is not None
        else env.get("YOUTUBE_PLAYLIST_ITEMS", "2")
    )
    if not serial:
        raise E2EConfigurationError("ANDROID_SERIAL is required")
    if not playlist_url:
        raise E2EConfigurationError("YOUTUBE_PLAYLIST_URL is required")
    try:
        item_count = int(raw_item_count)
    except ValueError as error:
        raise E2EConfigurationError(
            "YOUTUBE_PLAYLIST_ITEMS must be an integer"
        ) from error
    if item_count <= 0:
        raise E2EConfigurationError(
            "YOUTUBE_PLAYLIST_ITEMS must be greater than zero"
        )
    host = args.host
    if not host:
        serial_host, separator, serial_port = serial.rpartition(":")
        if not separator or not serial_port.isdigit() or not serial_host:
            raise E2EConfigurationError(
                "ANDROID_SERIAL is not a host:port target; pass --host"
            )
        host = serial_host
    return E2EConfig(
        serial=serial,
        host=host,
        playlist_url=playlist_url,
        item_count=item_count,
        repo_root=Path(__file__).resolve().parents[1],
    )


FORMAT = (
    "best[ext=mp4][protocol~='^https?$'][vcodec!=none][acodec!=none]/"
    "best[ext=webm][protocol~='^https?$'][vcodec!=none][acodec!=none]/"
    "bestvideo[protocol=m3u8_native]"
)


def resolve_playlist(url: str, item_count: int) -> list[PlaylistItem]:
    if YoutubeDL is None:
        raise PlaylistResolutionError(
            "yt-dlp is unavailable; install requirements-dev.txt"
        )
    options = {
        "format": FORMAT,
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "playlistend": item_count,
    }
    try:
        with YoutubeDL(options) as downloader:
            result = downloader.extract_info(url, download=False)
    except Exception as error:
        raise PlaylistResolutionError(
            "yt-dlp could not extract the configured playlist"
        ) from error

    entries = result.get("entries") if isinstance(result, dict) else None
    if entries is None:
        entries = [result]
    items: list[PlaylistItem] = []
    for index, entry in enumerate(entries, start=1):
        if entry is None:
            raise PlaylistResolutionError(
                f"playlist entry {index} is unavailable"
            )
        if not entry.get("title") or entry.get("vcodec") in (None, "none"):
            raise PlaylistResolutionError(
                f"playlist entry {index} has no supported A/V stream"
            )
        if str(entry.get("protocol", "")).startswith("m3u8"):
            if not entry.get("manifest_url"):
                raise PlaylistResolutionError(
                    f"playlist entry {index} has no supported A/V stream"
                )
            stream_url = str(entry["manifest_url"])
            content_type = "application/x-mpegURL"
        elif entry.get("acodec") not in (None, "none") and entry.get("url"):
            extension = str(entry.get("ext", "")).lower()
            content_types = {
                "mp4": "video/mp4",
                "webm": "video/webm",
            }
            if extension not in content_types:
                raise PlaylistResolutionError(
                    f"playlist entry {index} uses unsupported format "
                    f"{extension}"
                )
            stream_url = str(entry["url"])
            content_type = content_types[extension]
        else:
            raise PlaylistResolutionError(
                f"playlist entry {index} has no supported A/V stream"
            )
        items.append(
            PlaylistItem(
                index=index,
                title=str(entry["title"]),
                stream_url=stream_url,
                content_type=content_type,
            )
        )
        if len(items) == item_count:
            break
    if len(items) != item_count:
        raise PlaylistResolutionError(
            f"playlist yielded {len(items)} playable entries; "
            f"expected {item_count}"
        )
    return items


def collect_device_logs(serial: str) -> str:
    return run_adb(
        serial,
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


FATAL_LOG_PATTERNS = (
    r"\bE/CastV2Server(?=[\s(:])",
    r"E/ExoPlayerImplInternal.*Playback error",
    r"FATAL EXCEPTION",
    (
        r"Process cz\.blackhex\.castreceiver"
        r"(?: \([^)\r\n]+\))? has died"
    ),
)


def assert_no_fatal_logs(logs: str) -> None:
    matches = [
        pattern
        for pattern in FATAL_LOG_PATTERNS
        if re.search(pattern, logs)
    ]
    if matches:
        raise AssertionError(
            "fatal device log detected: " + ", ".join(matches)
        )


def run_e2e(config: E2EConfig) -> None:
    try:
        items = resolve_playlist(config.playlist_url, config.item_count)
    except PlaylistResolutionError as error:
        raise E2EPlaybackFailure("playlist", str(error)) from error

    try:
        prepare_device(config)
        client = connect_cast_client(config)
    except (E2EDeviceError, OSError, TimeoutError, ssl.SSLError) as error:
        raise E2EPlaybackFailure("device", str(error)) from error

    try:
        try:
            client.verify_device_auth()
            client.launch("94D6EAF4")
        except (
            AssertionError,
            CastProtocolError,
            OSError,
            TimeoutError,
            ssl.SSLError,
        ) as error:
            raise E2EPlaybackFailure("protocol", str(error)) from error
        for item in items:
            print(
                f"[{item.index}/{len(items)}] {_redact_urls(item.title)}",
                flush=True,
            )
            try:
                client.load_and_wait(item.stream_url, item.content_type)
            except (
                AssertionError,
                CastProtocolError,
                OSError,
                TimeoutError,
                ssl.SSLError,
            ) as error:
                raise E2EPlaybackFailure(
                    f"item-{item.index}",
                    str(error),
                ) from error
        try:
            assert_no_fatal_logs(collect_device_logs(config.serial))
        except (AssertionError, E2EDeviceError) as error:
            raise E2EPlaybackFailure("device-logs", str(error)) from error
    finally:
        client.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--serial")
    parser.add_argument("--host")
    parser.add_argument("--playlist")
    parser.add_argument("--items", type=int)
    return parser


def main() -> int:
    parser = build_parser()
    try:
        config = load_e2e_config(parser.parse_args())
        run_e2e(config)
    except (E2EConfigurationError, E2EPlaybackFailure) as error:
        phase = getattr(error, "phase", "configuration")
        print(
            f"E2E FAILED: {phase}: {_redact_urls(str(error))}",
            file=sys.stderr,
        )
        return 1
    print(
        f"E2E PASSED: {config.item_count} playlist items advanced "
        f"on {config.serial}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
