# YouTube Playlist E2E Test

## Summary

Add a host-driven end-to-end test for the Android Cast receiver. The test
resolves a configured public YouTube playlist to playable stream URLs, starts
the receiver on the configured Echo Show target, sends normal Cast V2 media
loads, and proves each tested item advances through ExoPlayer.

The default playlist is Blender Studio's public **Blender Open Movies**
playlist:

`https://www.youtube.com/playlist?list=PLav47HAVZMjnTFVZL-aImCQIC0uLZtNCz`

The test checks the first two playable items by default.

## Goals

- Build and install the current Debug APK before the test starts.
- Launch the installed receiver on the device from `ANDROID_SERIAL`.
- Resolve a YouTube playlist without committing account-specific data.
- Send the standard Cast V2 flow: connect, device-status request, launch,
  transport connection, and media load.
- Play playlist entries sequentially on the device.
- Require receiver evidence that playback enters `PLAYING` and `currentTime`
  advances.
- Fail on Cast protocol, ExoPlayer, or process errors instead of reporting a
  transport-only success.

## Non-goals

- Implementing or emulating the private YouTube Cast receiver application
  protocol (`233637DE`).
- Controlling a phone or the installed YouTube UI.
- Advertising the receiver for direct selection by YouTube.
- Downloading playlist media to the development machine.
- Verifying release signing or every release-specific path in this E2E.

The receiver currently accepts direct media URLs. This design tests that
implemented contract while using YouTube as the source of those URLs. It does
not claim compatibility with the YouTube sender application's custom Cast
namespace.

## Configuration

The gitignored root `.env` supplies device and playlist values:

```text
ANDROID_SERIAL=<adb target>
YOUTUBE_PLAYLIST_URL=https://www.youtube.com/playlist?list=PLav47HAVZMjnTFVZL-aImCQIC0uLZtNCz
YOUTUBE_PLAYLIST_ITEMS=2
```

`.env.example` contains the same non-secret variable names and the public
default playlist. `ANDROID_SERIAL` continues to select the device for both
Gradle installation and ADB launch.

`YOUTUBE_PLAYLIST_ITEMS` limits each E2E run. Two is the default so the test
can verify sequential loading without taking several minutes. The command-line
test entry point may allow a caller to override the playlist or count for a
focused local run; missing or invalid values still produce explicit failures.

## Dependencies

Add a development requirements file that pins the `yt-dlp` release verified
during implementation. The playlist test imports that library to extract
playable formats without persisting video files.

The dependency is only for the host-side E2E workflow. It is not added to the
Android APK or its Gradle dependencies.

## Components

### Host playlist resolver

Resolve the playlist in order and select, for each tested entry, a single
combined audio/video progressive stream supported by ExoPlayer. MP4 with both
audio and video is preferred, followed by WebM with both streams.

The resolver rejects:

- a private, unavailable, or malformed playlist;
- entries with no combined audio/video format;
- fewer playable entries than `YOUTUBE_PLAYLIST_ITEMS`;
- network or `yt-dlp` extraction failures.

Titles and entry indexes may be printed. Full expiring stream URLs and
redirect signatures must not be printed by the test harness.

### Cast protocol client

Reuse the repository's existing Cast V2 framing model:

1. Open TLS to the configured device on port 8009.
2. Connect on `sender-0 -> receiver-0`.
3. Request receiver status.
4. Launch the receiver application `94D6EAF4`.
5. Connect to `transport-0`.
6. Send a `LOAD` for each resolved stream URL.
7. Poll media status until that item is playing and its `currentTime`
   advances.
8. Move to the next item only after the previous item passes.

The client must parse matching protobuf-framed Cast messages instead of
treating any received bytes as success.

### Device evidence collector

Clear logcat immediately before the test and collect the receiver's project
tags plus ExoPlayer failure output.

The run fails if relevant logs contain:

- `CastV2Server` server/bind failures;
- an ExoPlayer playback exception;
- Android fatal process errors for `cz.blackhex.castreceiver`;
- a protocol timeout or missing matching status response.

Protocol status is the primary playback assertion. Logcat is used to detect
failures that status alone could hide.

### VS Code task

Add:

```text
Test/E2E YouTube Playlist/Debug
```

The task follows the repository's `Group/Task/Variant` convention, depends
sequentially on `Deploy/Install/Debug`, and then invokes the host E2E script.
The script clears logcat, force-stops the previous receiver process, launches
the installed app, and captures startup logs. This provides the requested
build-install-launch-test workflow without duplicating Gradle commands or
missing launch-time failures.

The E2E task uses the same task-level JDK 21 environment as other
Gradle-backed workflows.

## Assertions and timeouts

For each playlist item, the test requires:

1. `LOAD` receives a `MEDIA_STATUS` response with the matching `requestId`.
2. A subsequent media-status poll reaches `playerState = PLAYING`.
3. A later poll reports `currentTime` at least one second greater.
4. The media content ID in status equals the URL sent by the test.
5. No fatal receiver or ExoPlayer log event appears.

Use bounded waits for receiver readiness, playlist extraction, protocol
responses, and playback start. A total timeout per item should be long enough
for a small network video to buffer but short enough to fail unattended runs
quickly. Exact values are test constants documented in the script.

On any failure, exit nonzero, print the item index and failed phase, and stop.
Do not silently skip a private or unavailable playlist item, because that
would hide unstable test inputs.

## Acceptance criteria

- The VS Code task performs Debug install, launch, extraction, Cast protocol
  playback, and verification in one invocation.
- The test plays the first two entries from the configured Blender playlist on
  the Echo Show and advances through both sequentially.
- The same script supports a different public playlist via `.env` or explicit
  arguments without source edits.
- Missing `ANDROID_SERIAL`, missing `YOUTUBE_PLAYLIST_URL`, unavailable
  playlists, missing `yt-dlp`, device authorization failures, and playback
  failures each produce clear nonzero errors.
- No private key, expiring media URL, playlist account state, or device
  credential is committed.
- Existing build, unit-test, lint, deploy, and run tasks continue to work.
