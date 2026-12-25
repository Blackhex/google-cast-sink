import argparse
import json
import re
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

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
    playlist_url: str
    item_count: int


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


RECEIVER_PACKAGE = "cz.blackhex.castreceiver"
CAST_PORT = 8009
PLAYLIST_TIMEOUT = 120


def run_adb(serial: str, *args: str) -> str:
    try:
        completed = subprocess.run(
            ["adb", "-H", "localhost", "-s", serial, *args],
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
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
            ["adb", "-H", "localhost", "connect", serial],
            check=False,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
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
    run_adb(config.serial, "shell", "am", "force-stop", RECEIVER_PACKAGE)
    run_adb(config.serial, "logcat", "-c")
    run_adb(
        config.serial,
        "shell",
        "am",
        "start",
        "-n",
        f"{RECEIVER_PACKAGE}/.CastActivity",
    )


@contextmanager
def forward_cast_port(serial: str) -> Iterator[int]:
    allocated = run_adb(serial, "forward", "tcp:0", f"tcp:{CAST_PORT}")
    if not re.fullmatch(r"[0-9]{1,5}", allocated) or not 1 <= int(allocated) <= 65535:
        raise E2EDeviceError("ADB did not return a valid forwarded Cast port")
    port = int(allocated)
    local_endpoint = f"tcp:{port}"
    try:
        yield port
    except BaseException:
        # Do not replace a phase failure or interrupt with a cleanup error.
        with suppress(E2EDeviceError, OSError):
            run_adb(serial, "forward", "--remove", local_endpoint)
        raise
    else:
        run_adb(serial, "forward", "--remove", local_endpoint)


def connect_cast_client(port: int) -> CastV2Client:
    deadline = time.monotonic() + 30.0
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return CastV2Client.connect("127.0.0.1", port, timeout=3.0)
        except OSError as error:
            last_error = error
            time.sleep(0.5)
    raise E2EDeviceError(
        f"ADB-forwarded Cast port {CAST_PORT} did not become ready: {last_error}"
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
    if args.host is not None:
        raise E2EConfigurationError(
            "--host is not supported; Cast is forwarded to the selected ANDROID_SERIAL"
        )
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
    return E2EConfig(
        serial=serial,
        playlist_url=playlist_url,
        item_count=item_count,
    )


FORMAT = (
    "best[ext=mp4][protocol~='^https?$'][vcodec!=none][acodec!=none]/"
    "best[ext=webm][protocol~='^https?$'][vcodec!=none][acodec!=none]/"
    "best*[protocol=m3u8_native][vcodec!=none][manifest_url~='^https?://']"
)


def _extract_playlist(url: str, item_count: int) -> dict:
    if find_spec("yt_dlp") is None:
        raise PlaylistResolutionError(
            "yt-dlp is unavailable; install requirements-dev.txt"
        )
    # No config, plugins or JS runtimes: the no-download worker has no helpers
    # that could outlive it or keep its pipes open after subprocess.run kills it.
    try:
        completed = subprocess.run(
            [
                sys.executable, "-m", "yt_dlp",
                "--ignore-config", "--no-plugin-dirs", "--no-js-runtimes",
                "--no-cache-dir", "--abort-on-error",
                "--skip-download", "--dump-single-json", "--encoding", "utf-8",
                "--playlist-end", str(item_count), "--format", FORMAT, "--", url,
            ],
            check=False,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=PLAYLIST_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise PlaylistResolutionError(
            f"yt-dlp playlist extraction timed out after {PLAYLIST_TIMEOUT}s"
        ) from None
    except OSError:
        raise PlaylistResolutionError("could not start yt-dlp") from None
    if completed.returncode != 0:
        raise PlaylistResolutionError(
            "yt-dlp could not extract the configured playlist"
        )
    try:
        result = json.loads(completed.stdout)
    except (ValueError, RecursionError):
        raise PlaylistResolutionError("yt-dlp returned invalid playlist metadata") from None
    if not isinstance(result, dict):
        raise PlaylistResolutionError("yt-dlp returned invalid playlist metadata")
    return result


def resolve_playlist(url: str, item_count: int) -> list[PlaylistItem]:
    result = _extract_playlist(url, item_count)
    entries = result.get("entries", [result])
    if not isinstance(entries, list):
        raise PlaylistResolutionError("yt-dlp returned invalid playlist entries")
    items: list[PlaylistItem] = []
    for index, entry in enumerate(entries, start=1):
        if not isinstance(entry, dict):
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
                    f"playlist entry {index} uses an unsupported format"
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


_LOGCAT_ENTRY = re.compile(
    r"^(?:\d\d-\d\d \S+\s+)?([A-Z])/([\w.]+)\s*\(\s*(\d+)\s*\):\s*(.*)$"
)
_RECEIVER_PROCESS = re.escape(RECEIVER_PACKAGE) + r"(?::[\w.-]+)?"
_PROCESS_STARTED = re.compile(rf"Start proc (\d+):{_RECEIVER_PROCESS}/")
_PROCESS_DIED = re.compile(rf"Process {_RECEIVER_PROCESS}(?: \(pid \d+\))? has died\b")
_CRASH_PROCESS = re.compile(r"Process: ([\w.:-]+), PID: (\d+)\b")


def assert_no_fatal_logs(logs: str, receiver_pids: Iterable[str] = ()) -> None:
    receiver_pids = set(receiver_pids)
    server_error_pids = set()
    playback_error_pids = set()
    crash_pids = set()
    fatal = set()
    for line in logs.splitlines():
        entry = _LOGCAT_ENTRY.match(line)
        if not entry:
            continue
        level, tag, pid, message = entry.groups()
        if tag == "ActivityManager":
            started = _PROCESS_STARTED.match(message)
            if started:
                receiver_pids.add(started[1])
            if _PROCESS_DIED.match(message):
                fatal.add("receiver process death")
        elif level not in ("E", "F"):
            continue
        elif tag == "CastV2Server":
            server_error_pids.add(pid)
        elif tag == "ExoPlayerImplInternal" and message.startswith("Playback error"):
            playback_error_pids.add(pid)
        elif tag == "AndroidRuntime":
            if message.startswith("FATAL EXCEPTION"):
                crash_pids.add(pid)
            process = _CRASH_PROCESS.match(message)
            if process and process[2] == pid and pid in crash_pids:
                crash_pids.remove(pid)
                if re.fullmatch(_RECEIVER_PROCESS, process[1]):
                    fatal.add("receiver crash")

    if receiver_pids & server_error_pids:
        fatal.add("CastV2 server error")
    if receiver_pids & playback_error_pids:
        fatal.add("receiver playback error")
    if receiver_pids & crash_pids:
        fatal.add("receiver crash")
    if fatal:
        raise AssertionError("fatal device log detected: " + ", ".join(sorted(fatal)))


def run_e2e(config: E2EConfig) -> None:
    try:
        items = resolve_playlist(config.playlist_url, config.item_count)
    except PlaylistResolutionError as error:
        raise E2EPlaybackFailure("playlist", str(error)) from error

    try:
        prepare_device(config)
        with forward_cast_port(config.serial) as port:
            client = connect_cast_client(port)
            try:
                _play_items(client, items)
            finally:
                with suppress(OSError):
                    client.close()
            try:
                pids = run_adb(config.serial, "shell", "pidof", RECEIVER_PACKAGE).split()
                if not pids or not all(re.fullmatch(r"[1-9][0-9]*", pid) for pid in pids):
                    raise E2EDeviceError("receiver process not found")
                assert_no_fatal_logs(collect_device_logs(config.serial), pids)
            except (AssertionError, E2EDeviceError, OSError) as error:
                raise E2EPlaybackFailure("device-logs", str(error)) from error
    except (E2EDeviceError, OSError) as error:
        raise E2EPlaybackFailure("device", str(error)) from error


def _play_items(client: CastV2Client, items: list[PlaylistItem]) -> None:
    try:
        client.verify_device_auth()
        client.launch("94D6EAF4")
    except (AssertionError, CastProtocolError, OSError) as error:
        raise E2EPlaybackFailure("protocol", str(error)) from error
    for item in items:
        print(f"[{item.index}/{len(items)}] {_redact_urls(item.title)}", flush=True)
        try:
            client.load_and_wait(item.stream_url, item.content_type)
        except (AssertionError, CastProtocolError, OSError) as error:
            raise E2EPlaybackFailure(f"item-{item.index}", str(error)) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--serial")
    parser.add_argument("--host", help=argparse.SUPPRESS)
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
