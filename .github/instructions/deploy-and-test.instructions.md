---
description: "Use whenever modifying Android app source, manifest, resources, or Gradle build files in this Cast receiver project. Requires deploying the debug APK to the Echo Show 8 test device over adb and verifying the changed feature with logcat/probe evidence before reporting the task done."
applyTo: "app/**"
---
# Deploy-and-test loop for Echo Show 8

This Android module ships to a single physical target — an Amazon Echo
Show 8 (Fire OS / Android 11, IP `192.168.50.132`, package
`cz.blackhex.castreceiver`, main activity `.CastActivity`). Code is not
considered "done" until it has been built, installed, exercised, and
verified on that device.

## After **every** change to `app/**`

Run all four steps. Do not skip 3 or 4 because "the change is obviously
correct" — emulator-only checks are not accepted here.

1. **Build & install.** From the workspace root:
   ```powershell
   adb connect 192.168.50.132:5555
   .\gradlew.bat :app:installDebug
   ```
   Treat any non-`Success` `adb install` output or a Gradle non-zero
   exit code as a hard failure and fix it before continuing.

2. **Launch & start clean logcat.** Stop the prior process, clear the
   buffer, then relaunch so the new code path's logs are isolated:
   ```powershell
   adb -s 192.168.50.132:5555 shell am force-stop cz.blackhex.castreceiver
   adb -s 192.168.50.132:5555 logcat -c
   adb -s 192.168.50.132:5555 shell am start -n cz.blackhex.castreceiver/.CastActivity
   ```

3. **Exercise the changed feature.** Pick the smallest reproducer that
   touches the code that was modified. Examples:
   - mDNS / discovery / TXT changes → probe from the dev host with
     `python -m zeroconf -t _googlecast._tcp.local.` (or
     `dns-sd -B _googlecast._tcp`) and confirm the device, TXT keys,
     and any `_<app_id>._sub._googlecast._tcp.` subtype records show
     up exactly as expected.
   - CastV2 / device auth / protocol changes → run
     `python test_cast.py` or a targeted probe in `airreceiver_apk/`
     (e.g. `probe_get_device_info.py`, `capture_cast_cert.py`) against
     `192.168.50.132:8009` and confirm the response shape.
   - Player / `CastActivity` / Media3 changes → send a Cast LOAD via a
     PyChromecast script or the YT app, then verify with
     `adb shell dumpsys media_session` and the logcat output.
   - Service lifecycle / Wi-Fi lock / network callback changes →
     toggle the relevant condition (`adb shell svc wifi disable; svc
     wifi enable`, screen off, etc.) and confirm the expected log
     lines fire.

4. **Verify from device logs.** Capture logcat filtered to this
   project's tags and grep for the assertion that matches the change:
   ```powershell
   adb -s 192.168.50.132:5555 logcat -d -v time `
     CastService:D CastDiscovery:D CastV2Server:D CastActivity:D `
     CastProtocol:D DeviceAuth:D *:S
   ```
   The agent's task report MUST quote the exact log lines (or probe
   output) that prove the feature works. "Compiles cleanly" or "looks
   right" is not acceptable evidence on its own.

## When a step fails

- **adb device offline / not connected.** Try `adb kill-server; adb
  start-server; adb connect 192.168.50.132:5555` once. If still
  offline, surface the failure to the user — do not silently fall back
  to emulator or skip verification.
- **`installDebug` fails with INSTALL_FAILED_UPDATE_INCOMPATIBLE.**
  `adb uninstall cz.blackhex.castreceiver` then retry. Do not bump the
  `versionCode` to work around it.
- **The feature visibly does not work on device** (no expected logs,
  probe sees wrong TXT, sender doesn't connect, etc.). Iterate — the
  task is not done. Do not report success based on the build alone.

## Don't

- Don't claim a change is verified because `:app:compileDebugKotlin`
  passed. Compile-only is step 1's pre-requisite, not the verification.
- Don't substitute an emulator for the Echo Show. Cast discovery,
  Fire OS quirks, and the real network environment matter — they are
  the whole point of this project.
- Don't batch multiple changes between deploys. One logical change →
  one deploy → one verification. This keeps logs and probe output
  attributable to a single cause.
