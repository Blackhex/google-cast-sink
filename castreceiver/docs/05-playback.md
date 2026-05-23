 Playback path — LAUNCH → LOAD → render

This doc traces what happens on the receiver after the sender sends a
LAUNCH followed by a LOAD frame. All callbacks travel through
[`n4/f0.java`](../src/java/sources/n4/f0.java); see
[01-overview.md §5](01-overview.md#5-callback-shim--n4f0-castreceiverinvokehandler)
for the full callback table.

## 1. Launch — sender picks a receiver app

A sender LAUNCH frame on namespace
`urn:x-cast:com.google.cast.receiver` carries an `appId`. The native
side calls back through:

```java
// o4.a.InterfaceC0122a
void q(long sessionId, String appId, String str2, String str3, String str4);
```

[`n4.f0.q`](../src/java/sources/n4/f0.java) responds by starting
`CastMediaShellActivity` (declared in the manifest):

```java
CastMediaShellActivity.p0(sessionId, appId, str2);
```

`CastMediaShellActivity` hosts the receiver app — typically a WebView
that loads Google's standard player at
`https://www.gstatic.com/eureka/player/player.html` (string evidence
in [`strings_cast_hits.txt`](../src/native/strings_cast_hits.txt)).
For the **Default Media Receiver** the appId is the well-known
`CC1AD845` (also a string hit).

When the sender STOPs the app, the native side calls
`r(sessionId, appId)` → `CastMediaShellActivity.q0(...)`.

## 2. Load — sender pushes a media URL

Once the receiver app accepts the LAUNCH and the sender's media
controller is bound, the sender sends a LOAD frame on namespace
`urn:x-cast:com.google.cast.media`. The native parser delivers it as:

```java
void i(long sessionId, String url, boolean autoplay, double currentTime);
```

[`n4.f0.i`](../src/java/sources/n4/f0.java) launches `CastDMRActivity`
with that URL:

```java
CastDMRActivity.z0(sessionId, url, autoplay, (int)(currentTime * 1000));
```

`CastDMRActivity` is a thin wrapper around
`com.softmedia.vplayer.MediaPlayer`, which is implemented in the
second native library
[`libvplayer_ffmpeg.so`](../src/native/libvplayer_ffmpeg.so) (loaded
alongside the cast .so in [`k4/a.java`](../src/java/sources/k4/a.java)).
The DMR ("Digital Media Renderer") path is the same one used by the
UPnP receiver — confirming the player is shared between
Cast LOAD and UPnP AVTransport.

## 3. Transport controls — PAUSE / PLAY / SEEK / STOP / rate

All translate to method calls on the already-running `CastDMRActivity`:

| Native callback (`o4.a.InterfaceC0122a`) | Mapped method                          | Effect                            |
| ---------------------------------------- | -------------------------------------- | --------------------------------- |
| `a(sid)`                                 | `CastDMRActivity.A0()`                 | play                              |
| `d(sid)`                                 | `CastDMRActivity.B0()`                 | pause                             |
| `p(sid, boolean paused)`                 | `CastDMRActivity.D0(paused)`           | pause/play toggle (one call form) |
| `l(sid)`                                 | `CastDMRActivity.F0()`                 | stop                              |
| `t(sid, double seconds)`                 | `CastDMRActivity.C0((int)seconds)`     | seek (seconds)                    |
| `o(sid, float rate)`                     | `CastDMRActivity.E0(rate)`             | playback-rate change              |
| `n(sid) → long`                          | `CastDMRActivity.x0()` (returns ms)    | native polls current position     |
| `e(sid, float vol)`                      | `AudioManager.setStreamVolume(MUSIC)`  | volume                            |
| `g(sid, boolean mute)`                   | `AudioManager.adjustStreamVolume`      | mute                              |

The polling callback `n(sid)` is how the native side keeps
MEDIA_STATUS frames in sync with the actual decoder position — it
asks the activity for the current playback head every status tick.

## 4. Screen mirroring

Screen-mirror sessions are a separate flow distinct from LOAD-based
media. The native callbacks are:

| Callback              | Activity hook                                    |
| --------------------- | ------------------------------------------------ |
| `b(sid, str, str2)`   | `CastMirrorActivity.q0(sid, deviceName)`         |
| `m(sid, w, h, rot)`   | `CastMirrorActivity.s0(sid, w, h, rot)`          |
| `f(sid)`              | `CastMirrorActivity.r0(sid)`                     |

`CastMirrorActivity` declares `supportsPictureInPicture="true"` in the
manifest. It also requests audio focus on start (so the mirroring
audio takes over the music stream). No screen-mirror traffic was
captured in this RE pass (sender ran "phone-as-remote" content, not
a mirroring session), so any deeper WebRTC framing details are marked
ASSUMED. String evidence:
`urn:x-cast:com.google.cast.webrtc` is one of the 16 namespaces.

## 5. Custom-namespace permission

Before delivering frames on a non-standard namespace the native side
asks Java permission via:

```java
boolean h(long sessionId, String namespace, String senderId);
```

[`n4.f0.h`](../src/java/sources/n4/f0.java) returns whether the
receiver app declared it accepts that namespace (and thus whether the
frame should be forwarded into the WebView's `castReceiverContext`).

## 6. Player binary

`libvplayer_ffmpeg.so` lives at
`castreceiver/src/native/libvplayer_ffmpeg.so` (24 MB). It is the
ffmpeg-based player used both by Cast LOAD and the UPnP DMR.
No DRM-related symbols were hit by the cast-relevant strings scan
([`strings_cast_hits.txt`](../src/native/strings_cast_hits.txt) — no
`Widevine`, `ClearKey`, `PSSH`, `protected` matches), suggesting this
build accepts plain HLS/DASH/MP4 only.

## 7. Receiver-side icon and metadata UI

- Icon: `/setup/icon.png` (TXT field `ic`) — served by the native HTTP
  server on the bound HTTP port (8011 here)
- Default Media Receiver player HTML:
  `https://www.gstatic.com/eureka/player/player.html`
