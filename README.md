# Cast Receiver Android App

An Android TV application that acts as a Google Cast receiver with video playback speed control.

## Features

- **Google Cast Receiver** — Receives media from Cast sender apps via Cast Connect
- **Video Playback** — ExoPlayer (Media3) for HLS, DASH, and progressive media
- **Playback Speed Control** — Adjustable speed (0.25x – 4.0x) via:
  - Cast custom namespace messages from sender apps
  - Android TV remote (Fast Forward / Rewind keys)
  - `customData` field in media load requests

## Setup

### 1. Register a Cast Application

1. Go to the [Google Cast Developer Console](https://cast.google.com/publish/)
2. Register a new application as a **Cast Connect** / **Android TV** receiver
3. Set your Android TV app's package name: `com.example.castreceiver`
4. Copy the **Application ID** and replace `CAST_APP_ID` in `CastReceiverOptionsProvider.kt`

### 2. Build & Run

```bash
./gradlew installDebug
```

Deploy to an Android TV device or emulator.

## Custom Namespace Protocol

Sender apps communicate playback speed via the namespace `urn:x-cast:com.example.castreceiver.speed`.

### Messages (Sender → Receiver)

| Type | Payload | Description |
|------|---------|-------------|
| `SET_SPEED` | `{"type":"SET_SPEED","speed":1.5}` | Set exact speed |
| `GET_SPEED` | `{"type":"GET_SPEED"}` | Request current speed |
| `SPEED_UP` | `{"type":"SPEED_UP"}` | Step to next preset speed |
| `SPEED_DOWN` | `{"type":"SPEED_DOWN"}` | Step to previous preset speed |

### Messages (Receiver → Sender)

| Type | Payload | Description |
|------|---------|-------------|
| `SPEED_CHANGED` | `{"type":"SPEED_CHANGED","speed":1.5}` | Broadcast after speed change |
| `SPEED_STATUS` | `{"type":"SPEED_STATUS","speed":1.0,"availableSpeeds":[...]}` | Response to `GET_SPEED` |

### Media Load with Speed

Include speed in the `customData` when loading media:

```json
{
  "customData": {
    "playbackSpeed": 1.5
  }
}
```

## Project Structure

```
app/src/main/java/com/example/castreceiver/
├── CastReceiverOptionsProvider.kt  — Cast configuration & custom namespace registration
├── MainActivity.kt                 — Player UI, Cast media handling, speed control
└── PlaybackSpeedManager.kt         — Speed state management & preset stepping
```

## Preset Speeds

0.25x, 0.5x, 0.75x, 1.0x, 1.25x, 1.5x, 1.75x, 2.0x, 3.0x, 4.0x
