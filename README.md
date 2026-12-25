# Cast Receiver for Android

An Android TV-oriented Cast receiver application, with a separate research
area documenting and prototyping a Cast receiver for Echo Show devices.

## Android app

The Android app is in `app/` and uses the package name
`cz.blackhex.castreceiver`. Its Cast receiving path is implemented in the app:
it advertises itself over mDNS and runs a Cast V2 TLS server. The project also
contains a Cast TV receiver options provider, but media sessions are handled by
the app's own Cast V2 server and protocol handler.

### Features

- Cast V2 discovery and receiver/media message handling.
- Media playback through AndroidX Media3 ExoPlayer, including HLS, DASH, and
  progressive media.
- Play, pause, seek, stop, and volume handling.
- Playback-speed control from Cast media playback-rate messages, the custom
  Cast namespace, and Android remote fast-forward/rewind keys.
- Preset playback speeds from 0.25x to 4.0x, saved between launches.

The custom speed namespace is
`urn:x-cast:cz.blackhex.castreceiver.speed`. It accepts `SET_SPEED` with a
`speed` value, `SPEED_UP`, and `SPEED_DOWN`.

### Requirements

- JDK 17 or 21 (the current Android Gradle Plugin lint tooling fails on JDK 25)
- Gradle wrapper 8.9 (included; use `gradlew.bat` rather than a system Gradle)
- Android SDK (compile SDK 35)
- A connected Android device for installation; ADB must be configured

### Build, test, and install

Run these commands from the repository root in PowerShell:

```powershell
.\gradlew.bat :app:assembleDebug
.\gradlew.bat :app:assembleRelease
.\gradlew.bat :app:testDebugUnitTest
.\gradlew.bat :app:testReleaseUnitTest
.\gradlew.bat :app:lintDebug
.\gradlew.bat :app:lintRelease
```

There are currently no Android unit or instrumentation test source files, so
the unit-test task has no project tests to run yet.

If lint fails with an `IllegalArgumentException` containing the Java version,
run it with JDK 17 or 21. The current Android Gradle Plugin version does not
parse the JDK 25 version string.

Release packaging requires an external keystore. Set these environment
variables before running `assembleRelease`, `installRelease`, or a Release
launch task; none of the values are stored in the repository:

| Variable | Value |
| --- | --- |
| `RELEASE_STORE_FILE` | Absolute or repository-relative path to the release keystore |
| `RELEASE_STORE_PASSWORD` | Keystore password |
| `RELEASE_KEY_ALIAS` | Release key alias |
| `RELEASE_KEY_PASSWORD` | Release key password |

VS Code tasks inherit these variables from the process that launched VS Code.
The Gradle build stops with an explicit error when a required variable or the
keystore file is missing.

Copy [.env.example](.env.example) to `.env` and set `ANDROID_SERIAL` to the ADB
target used for installation and launch tasks:

```powershell
Copy-Item .env.example .env
# ANDROID_SERIAL=192.168.50.132:5555
```

The `.env` file is gitignored. To install outside VS Code, use the same wrapper
as the tasks:

```powershell
pwsh -NoProfile -File .\scripts\run-device-task.ps1 -Operation Install -Variant Debug
pwsh -NoProfile -File .\scripts\run-device-task.ps1 -Operation Install -Variant Release
```

The same operations are available from the VS Code Command Palette with
`Group/Task/Variant` task labels. Gradle-backed tasks set `JAVA_HOME` to
`${env:ProgramFiles}\Java\jdk-21`, so they do not depend on the Java version
used to launch VS Code:

| Task | Purpose |
| --- | --- |
| `Build/Assemble/Debug` | Build the debug APK. |
| `Build/Assemble/Release` | Build and sign the release APK. |
| `Test/Unit/Debug` | Run debug local Android unit tests. |
| `Test/Unit/Release` | Run release local Android unit tests. |
| `Test/Lint/Debug` | Run Android lint for debug. |
| `Test/Lint/Release` | Run Android lint for release. |
| `Deploy/Install/Debug` | Install the debug build on `ANDROID_SERIAL`. |
| `Deploy/Install/Release` | Install the signed release build on `ANDROID_SERIAL`. |
| `Run/Launch/Debug` | Install the debug build, then launch it on `ANDROID_SERIAL`. |
| `Run/Launch/Release` | Install the release build, then launch it on `ANDROID_SERIAL`. |
| `Test/E2E YouTube Playlist/Debug` | Install the debug build, then test playlist playback. |

#### YouTube playlist E2E test

Install the host-side test dependencies and create the local configuration:

```powershell
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

Set these values in `.env`:

| Variable | Purpose |
| --- | --- |
| `ANDROID_SERIAL` | ADB target in `host:port` form. |
| `YOUTUBE_PLAYLIST_URL` | URL of the YouTube playlist to test. |
| `YOUTUBE_PLAYLIST_ITEMS` | Positive number of playlist items to test. |

Run `Test/E2E YouTube Playlist/Debug` from the VS Code task palette. It runs
`Deploy/Install/Debug` first, then invokes the playlist runner from the
repository root. Cast traffic is forwarded through the local ADB server to the
physical device selected by `ANDROID_SERIAL`; a separate `--host` is not
supported. The runner gives yt-dlp two minutes to resolve the first requested
entries and does not display extractor diagnostics or stream URLs. It prefers
progressive media and falls back to a native HLS manifest. It does not use the
YouTube Cast protocol or drive the YouTube sender app.

Each item must advance at least one second across separate `PLAYING`
`GET_STATUS` replies for the same media session after `LOAD` is acknowledged.
The test also checks for fatal receiver logs and leaves the final item playing.

## Cast receiver research and PoC

`castreceiver/` contains notes and tooling from reverse-engineering the
SoftMedia/AirScreen Cast receiver on an Echo Show 8, along with a separate
Python Cast V2 sink proof of concept. This is research/prototype material; it
is not the Android app implementation. Start with
[`castreceiver/docs/00-summary.md`](castreceiver/docs/00-summary.md) for the
investigation summary and
[`castreceiver/scripts/poc_cast_sink.py`](castreceiver/scripts/poc_cast_sink.py)
for the Python PoC.

The research tools and PoC have their own device, network, and local
credential requirements. They are intentionally not included in the Android
VS Code tasks.

## Project layout

```text
app/
  src/main/                 Android receiver app
    java/cz/blackhex/castreceiver/
      CastActivity.kt       Media3 player UI and playback-speed controls
      CastService.kt        Foreground service and Cast server lifecycle
      cast/                 Discovery, Cast V2 protocol, and device auth
castreceiver/
  docs/                     Reverse-engineering notes
  scripts/                  Research probes and Python receiver PoC
.vscode/
  tasks.json                Build, test, deploy, and run tasks
```
