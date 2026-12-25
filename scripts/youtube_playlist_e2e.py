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

from scripts.cast_v2_client import (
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


class PlaylistResolutionError(RuntimeError):
    pass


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
    "best[ext=mp4][vcodec!=none][acodec!=none]/"
    "best[ext=webm][vcodec!=none][acodec!=none]"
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
        if (
            not entry.get("url")
            or not entry.get("title")
            or entry.get("vcodec") in (None, "none")
            or entry.get("acodec") in (None, "none")
        ):
            raise PlaylistResolutionError(
                f"playlist entry {index} has no progressive A/V stream"
            )
        extension = str(entry.get("ext", "")).lower()
        content_types = {
            "mp4": "video/mp4",
            "webm": "video/webm",
        }
        if extension not in content_types:
            raise PlaylistResolutionError(
                f"playlist entry {index} uses unsupported format {extension}"
            )
        items.append(
            PlaylistItem(
                index=index,
                title=str(entry["title"]),
                stream_url=str(entry["url"]),
                content_type=content_types[extension],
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
