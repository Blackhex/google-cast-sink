 Cast Receiver Overview — `com.softmedia.receiver.castapp`

> **Source-only RE.** Every claim below cites a file under
> `castreceiver/src/`, `castreceiver/apk/`, or
> `castreceiver/scripts/captures/`. Unverified statements are flagged with
> "ASSUMED".

## 1. App identity

- **Package**: `com.softmedia.receiver.castapp`
  ([`castreceiver/src/java/resources/AndroidManifest.xml`](../src/java/resources/AndroidManifest.xml))
- **Version**: 1.6.15 (versionCode `20214145`); `minSdk=21`, `targetSdk=35`,
  ABI `armeabi-v7a` only
  ([`castreceiver/apk/dumpsys_package.txt`](../apk/dumpsys_package.txt))
- **Application class**:
  [`com.softmedia.receiver.app.SoftMediaAppImpl`](../src/java/sources/com/softmedia/receiver/app/SoftMediaAppImpl.java)
  — at `onCreate` it kicks off the billing manager `n4.k`, lazily creates
  `n4.z0` (settings), and creates `n4.m`, a `HandlerThread`-backed
  subsystem dispatcher.
- **Foreground service**:
  [`com.softmedia.receiver.app.AirReceiverService`](../src/java/sources/com/softmedia/receiver/app/AirReceiverService.java)
  (exported, `foregroundServiceType=mediaPlayback`) is the public AIDL
  surface that other system code uses to turn the receivers on/off; it
  forwards every call to `n4.z0` and `n4.m`.
- **Sibling app installed on device**: `com.softmedia.receiver` (the
  AirPlay-only variant; pid `8980` at capture time). It owns
  ports 8008/8009, which forces this castapp into a port-fallback path
  (see [02-discovery.md](02-discovery.md)).

## 2. Subsystem dispatcher — `n4.m`

[`n4/m.java`](../src/java/sources/n4/m.java) is the central
`Handler.handleMessage` switch that starts/stops every receiver
subsystem. The numeric message ids and their target subsystems:

| msg.what | Subsystem            | Start                                                                                                   | Stop                |
| -------- | -------------------- | ------------------------------------------------------------------------------------------------------- | ------------------- |
| 141      | AirTunes / AirPlay   | `l4.a.*`                                                                                                | `l4.a.*`            |
| 200/201  | AllJoyn              | `m4.a.a` / `m4.a.b`                                                                                     | -                   |
| 300/301  | DMR (UPnP renderer)  | `v4.b.p`                                                                                                | `v4.b.q`            |
| **400/401** | **Cast**          | `o4.a.I(ctx, deviceId, deviceName, modelName, 8008, 8009)` then reads bound ports via `o4.a.i(int[])` | `o4.a.J()`          |
| 500/501  | DMP (media player)   | `v4.a.j`                                                                                                | `v4.a.k`            |
| 600/601  | SMB share            | `u4.c.r`                                                                                                | `u4.c.s`            |
| 800/801  | DIAL / OpenDial      | `q4.a.d`                                                                                                | `q4.a.e`            |

Before starting Cast (msg 400) the dispatcher installs the receiver
callback shim:

```java
// n4/m.java, ~line 314
o4.a.f9650a = new f0(context);    // f0 is CastReceiverInvokeHandler
s4.a.e(context);                  // start mDNS coordinator
o4.a.I(ctx, id, name, model, 8008, 8009);
int[] ports = new int[2];
o4.a.i(ports);                    // native fills in actual bound ports
m.B = ports[0]; m.C = ports[1];   // TLS / HTTP ports
```

## 3. Native layer — `libAirReceiver.so`

The entire Cast protocol implementation (TLS server, CASTV2 framing,
device authentication, mDNS registration) lives in this 8.6 MB
statically-linked native lib at
`castreceiver/src/native/libAirReceiver.so`.

- ELF `armeabi-v7a` 32-bit, BoringSSL + libprotobuf + libuv linked in
- Loaded by
  [`k4/a.java`](../src/java/sources/k4/a.java):
  `System.loadLibrary("vplayer_ffmpeg"); System.loadLibrary("AirReceiver");`
- 7989 `.dynsym` entries; the key BoringSSL hooks used by
  [`cast_tls_sniff.js`](../scripts/frida/cast_tls_sniff.js) live at:
  `SSL_read 0x00580164`, `SSL_write 0x005805d8`,
  `SSL_use_PrivateKey`, `SSL_CTX_use_PrivateKey`,
  `i2d_PrivateKey 0x0067e078`, `i2d_RSAPrivateKey 0x0068de38`,
  `EVP_PKEY_get0_RSA 0x0064ef10`, `RSA_sign 0x0069602c`
  ([`scripts/probes/scan_so_keys.py`](../scripts/probes/scan_so_keys.py)).

String-level evidence of what the native code does is in
[`castreceiver/src/native/strings_cast_hits.txt`](../src/native/strings_cast_hits.txt)
— see [04-castv2-protocol.md](04-castv2-protocol.md) for the full
namespace and frame-type list.

## 4. JNI bridges

Two thin Java packages mediate between the native side and the rest of
the app:

- [`e/e/e/e/e/i.java`](../src/java/sources/e/e/e/e/e/i.java) — Cast JNI:
  - `native int i(Context, String deviceId, String deviceName, String modelName, int tlsPort, int httpPort)` — start
  - `native void k()` — stop
  - `native String i()`, `String ii()`, `String[] iii()` — info getters
  - `native void i(int[])` — fills in the actual bound `[tlsPort, httpPort]` pair
  - session-id keyed methods to forward control commands back to native
- [`e/e/e/e/e/e.java`](../src/java/sources/e/e/e/e/e/e.java) — AirPlay JNI (parallel, not used by castapp's foreground task).
- [`e/e/e/e/e/f.java`](../src/java/sources/e/e/e/e/e/f.java) — native mDNS bridge used by `s4.a` when mode `NATIVE_MDNS` is active.

## 5. Callback shim — `n4.f0` (CastReceiverInvokeHandler)

[`n4/f0.java`](../src/java/sources/n4/f0.java) implements the
`o4.a.InterfaceC0122a` callback contract. Every native→Java event flows
through this object:

| Native callback        | Receiver-side meaning                       | Java action                                                                 |
| ---------------------- | ------------------------------------------- | --------------------------------------------------------------------------- |
| `b(j, str, str2)`      | screen-mirror session START                 | request audio focus, launch `CastMirrorActivity.q0(j, deviceName)`         |
| `f(j)`                 | screen-mirror session STOP                  | `CastMirrorActivity.r0(j)`                                                  |
| `m(j, w, h, rot)`      | screen-mirror size/rotation change          | `CastMirrorActivity.s0(j, w, h, rot)`                                       |
| `c(j, str, str2)`      | Default Media Receiver app started          | Analytics "DefaultMediaReceiver Start"                                       |
| `s(j)`                 | Default Media Receiver app stopped          | Analytics "DefaultMediaReceiver Stop"                                        |
| `q(j, appId, ...)`     | Sender LAUNCH                               | `CastMediaShellActivity.p0(j, appId, str)`                                  |
| `r(j, appId)`          | Sender STOP                                 | `CastMediaShellActivity.q0`                                                  |
| `i(j, url, ap, t)`     | LOAD media                                  | `CastDMRActivity.z0(j, url, autoplay, time)`                                |
| `t(j, double secs)`    | SEEK                                        | `CastDMRActivity.C0((int)secs)`                                             |
| `p(j, boolean paused)` | PAUSE / PLAY toggle                         | `CastDMRActivity.D0(paused)`                                                |
| `a / d / l (j)`        | play / pause / stop                         | `CastDMRActivity.{A0, B0, F0}`                                              |
| `n(j) → long`          | native asks for current playback time       | `CastDMRActivity.x0()` (in ms)                                              |
| `e(j, float vol)`      | volume change                               | `AudioManager.setStreamVolume(STREAM_MUSIC, ...)`                           |
| `g(j, boolean mute)`   | mute change                                 | `AudioManager.adjustStreamVolume`                                            |
| `o(j, float rate)`     | playback-rate change                        | `CastDMRActivity.E0(rate)`                                                  |
| `h(j, str, str2)→bool` | namespace permission check                  | returns whether app should accept this custom namespace                     |
| `k() → String`         | receiver name                               | returns the Cast device friendly name                                        |

## 6. UI activities

All declared in
[`AndroidManifest.xml`](../src/java/resources/AndroidManifest.xml);
relevant ones for Cast:

| Activity                       | Role                                                                |
| ------------------------------ | ------------------------------------------------------------------- |
| `HomeActivity`                 | settings entry (`LAUNCHER` + `LEANBACK_LAUNCHER` + custom intent)    |
| `CastMediaShellActivity`       | hosts the WebView for the active receiver app (Default Media Receiver = appId `CC1AD845`) |
| `CastDMRActivity`              | thin wrapper around `com.softmedia.vplayer.MediaPlayer` (uses `libvplayer_ffmpeg.so`) for native playback when LOAD provides a direct stream URL |
| `CastMirrorActivity`           | screen-mirror sink, supports Android picture-in-picture              |
| `CastSessionAcceptUIActivity`  | translucent activity that pops the "accept session?" dialog          |

`HomeActivity` is the only LAUNCHER; the app primarily runs headless via
`AirReceiverService` + `n4.m`.

## 7. End-to-end data flow

```
[Sender phone]
   │  1. mDNS query _googlecast._tcp.local
   ▼
[libAirReceiver.so mDNS thread] ── advertises PTR/SRV/TXT/A ─▶ [Sender]
   │
   │  2. TLS to 192.168.50.132:8010  (or 8009 if AirPlay sibling absent)
   ▼
[libAirReceiver.so TLS server]
   │  3. handshake using leaf cert + leaf RSA key (loaded once at init)
   │  4. CASTV2 protobuf framing (4-byte BE length | CastMessage proto)
   │  ─ tp.deviceauth        : DeviceAuthMessage / AuthChallenge / AuthResponse
   │  ─ tp.connection        : JSON {"type":"CONNECT"/"CONNECTED"/"CLOSE"}
   │  ─ tp.heartbeat         : JSON {"type":"PING"/"PONG"}
   │  ─ receiver             : LAUNCH / RECEIVER_STATUS / STOP / GET_STATUS
   │  ─ media                : LOAD / PAUSE / PLAY / SEEK / STOP / MEDIA_STATUS
   ▼
[Native control plane] ── JNI ──▶ o4.a.f9650a (= n4.f0) ──▶ Activities + AudioManager
                                                            │
                                                            ├─▶ CastMediaShellActivity (WebView for receiver app)
                                                            ├─▶ CastDMRActivity → libvplayer_ffmpeg.so (native playback)
                                                            └─▶ CastMirrorActivity (mirroring)
```

Concrete evidence for steps 1-2 is in the live captures noted in
[02-discovery.md](02-discovery.md); evidence for steps 3-4 is in
[03-authentication.md](03-authentication.md) and
[04-castv2-protocol.md](04-castv2-protocol.md).
