 CASTV2 Wire Protocol

This document captures the framing, namespaces, and per-namespace
message catalog observed in the 5-minute live capture
[`scripts/captures/20260523-103955/`](../scripts/captures/20260523-103955/)
(1147 SSL events, 733 paired CASTV2 frames, decoded by
[`scripts/probes/decode_castv2.py`](../scripts/probes/decode_castv2.py)).

## 1. Transport framing

Each CASTV2 message on the wire is:

```
[ uint32 BE length ] [ CastMessage protobuf body ]
```

The 4-byte length prefix is written separately from the body — the
hooked `SSL_read` shows a 4-byte read immediately followed by a body
read on the same SSL handle for every inbound frame
(see [`meta.jsonl`](../scripts/captures/20260523-103955/meta.jsonl)).
Outbound `SSL_write` calls bundle prefix+body in a single write.

The `CastMessage` schema (well-known; matches Google's
`cast_channel.proto`):

```protobuf
enum ProtocolVersion { CASTV2_1_0 = 0; }
enum PayloadType     { STRING = 0; BINARY = 1; }

message CastMessage {
    required ProtocolVersion protocol_version = 1;
    required string          source_id        = 2;
    required string          destination_id   = 3;
    required string          namespace        = 4;
    required PayloadType     payload_type     = 5;
    optional string          payload_utf8     = 6;
    optional bytes           payload_binary   = 7;
}
```

The only namespace observed to carry `payload_binary` (payload_type=1)
is `urn:x-cast:com.google.cast.tp.deviceauth`; everything else uses
`payload_utf8` with JSON content.

## 2. Namespace tally (capture `20260523-103955`)

| Namespace                                   | Frames | Payload kind     | Source files (Java)                                                                  |
| ------------------------------------------- | ------ | ---------------- | ------------------------------------------------------------------------------------- |
| `urn:x-cast:com.google.cast.tp.heartbeat`   | 267    | JSON `PING/PONG` | string evidence in [`strings_cast_hits.txt`](../src/native/strings_cast_hits.txt)    |
| `urn:x-cast:com.google.cast.receiver`       | 15     | JSON             | dispatched to `o4.a` system controller                                                |
| `urn:x-cast:com.google.cast.tp.connection`  | 10     | JSON `CONNECT*`  | string evidence; also wired through `o4.a.h` permission gate                          |
| `urn:x-cast:com.google.cast.tp.deviceauth`  | 10     | **binary**       | handled entirely in `libAirReceiver.so`                                               |
| `urn:x-cast:com.google.cast.setup`          | 4      | JSON             | handled by the native HTTP server (`/setup/eureka_info` mirror over the CASTV2 channel) |

Namespaces declared in [`strings_cast_hits.txt`](../src/native/strings_cast_hits.txt)
but not exercised during the capture (no sender used them in the
test window):

| Namespace                                        | Purpose                                                |
| ------------------------------------------------ | ------------------------------------------------------ |
| `urn:x-cast:com.google.cast.media`               | LOAD/PAUSE/PLAY/SEEK/STOP, MEDIA_STATUS               |
| `urn:x-cast:com.google.cast.webrtc`              | Screen mirroring (CastMirrorActivity)                  |
| `urn:x-cast:com.google.cast.cac`                 | Cast Audio Channel (multi-zone)                        |
| `urn:x-cast:com.google.cast.multizone`           | Speaker groups                                         |
| `urn:x-cast:com.google.cast.player.message`      | Player-side custom message bus                         |
| `urn:x-cast:com.google.cast.broadcast`           | One-to-many sender broadcasts                          |
| `urn:x-cast:com.google.cast.system`              | Receiver-side system events                            |
| `urn:x-cast:com.google.cast.debugoverlay`        | Debug overlay (Cast SDK reference receiver)            |
| `urn:x-cast:com.google.cast.cast.remotecontrol`  | Remote-control affordances                             |
| `urn:x-cast:com.google.cast.metrics`             | Telemetry                                              |

Custom (per-app) namespaces are admitted through
[`n4.f0.h(sessionId, namespace, senderId)`](../src/java/sources/n4/f0.java) —
the receiver app declares its accepted namespaces and the gate passes
or drops the frame.

## 3. Sender / destination IDs observed

| ID                                | Role                                              | Frames |
| --------------------------------- | ------------------------------------------------- | ------ |
| `sender-0`                        | Anonymous control channel (heartbeat only)        | 534    |
| `receiver-0`                      | Always the receiver itself                        | 700+   |
| `gms_cast_prober-{2,3,4}`         | Google Play Services periodic prober              | many   |
| `com.google.android.gms-{109}`    | Cast SDK control channel on the user's Android phone | few   |
| `com.bambuna.podcastaddict-{111}` | Podcast Addict's sender SDK instance              | few    |
| `gms_cast_mrp-{110}`              | Google Cast MRP (Media Routing Provider)          | few    |
| `transport-0`                     | (not observed) general transport channel          | 0      |

Per [`n4.f0.j(transportId)`](../src/java/sources/n4/f0.java) the
receiver tracks per-`destination_id` virtual connections; the
`tp.connection` namespace creates and tears down these virtual
connections.

## 4. Per-namespace catalog

### 4.1 `tp.heartbeat`

Two forms observed (both senders send and the receiver responds):

```json
{"type":"PING"}
{"type":"PONG"}
{"type":"PING","requestId":362}
```

`requestId` is optional and ignored by the receiver in the PONG
response. The receiver replies with bare `{"type":"PONG"}` regardless.
Ping interval observed ~5 s when the sender is idle. The connection is
considered dead after ~3 missed PINGs.

### 4.2 `tp.connection`

CONNECT (sender → receiver, opens a virtual channel):

```json
{"type":"CONNECT","package":"gms_cast_prober","origin":{}}

{"type":"CONNECT",
 "origin":{"package":"com.google.android.gms"},
 "userAgent":"Android CastSDK,261833029,Power Armor 18T,Power_Armor_18T_EEA,14",
 "senderInfo":{"sdkType":1,"version":"261833029","platform":1,
               "systemVersion":"14","model":"Power Armor 18T"}}
```

CONNECTED (receiver → sender, opens the channel; replied even though
the spec marks this field "ignored"):

```json
{"type":"CONNECTED"}
```

CLOSE (either side may send) is declared by string evidence but no
example was captured in the test window.

### 4.3 `tp.deviceauth`

See [03-authentication.md](03-authentication.md). Binary payloads only.
CHALLENGE (sender → receiver) and RESPONSE (receiver → sender);
ERROR is unused in this capture.

### 4.4 `setup`

Live request / response pair (frames 252/253, then 286/287 etc.):

```text
recv  gms_cast_prober-4 -> receiver-0  ns=urn:x-cast:com.google.cast.setup
  {"type":"eureka_info","request_id":3,
   "data":{"params":["version","name","multizone","device_info.ssdp_udn",
                     "device_info.manufacturer","device_info.product_name",
                     "build_info.build_type","build_info.cast_build_revision",
                     "build_info.system_build_number","..."]}}

send  receiver-0 -> gms_cast_prober-4   ns=urn:x-cast:com.google.cast.setup
  {"type":"eureka_info","request_id":3,"requestId":0,
   "response_code":200,"response_string":"OK",
   "data":{"name":"EchoShow8-CastReceiver","version":8,
           "device_info":{"ssdp_udn":"51bb3910-1d63-42e8-87d0-1b2c0991a599"}}}
```

The CASTV2 `setup.eureka_info` request returns the **same data
schema** as the HTTP `/setup/eureka_info` endpoint (see
[02-discovery.md §5](02-discovery.md#5-setup-channel--http-on-the-receiver-port))
but only the fields named in `data.params` are populated in the reply
(server-side filtering by requested key paths). The probers only ask
for the minimum set needed to identify the device.

### 4.5 `receiver`

`GET_APP_AVAILABILITY` (frame 501):

```json
{"type":"GET_APP_AVAILABILITY","appId":["674A0243","8E6C866D"],"requestId":1}
```

Reply (frame 502):

```json
{"availability":{"674A0243":"APP_AVAILABLE","8E6C866D":"APP_AVAILABLE"},
 "requestId":1,"responseType":"GET_APP_AVAILABILITY"}
```

This receiver reports **every** appId as `APP_AVAILABLE`
(observed across frames 501, 569, 660 etc. — all probed appIds got
`APP_AVAILABLE`). That matches the manifest declaration that the app
hosts a permissive WebView host (`CastMediaShellActivity`) able to load
any Default-Media-Receiver-style URL.

`GET_STATUS` (frame 503; also 562, 642, 654, 658):

```json
{"type":"GET_STATUS","requestId":2}
```

Reply:

```json
{"requestId":2,"type":"RECEIVER_STATUS",
 "status":{"applications":[],
           "isActiveInput":true,
           "volume":{"controlType":"attenuation","level":1,"muted":false,
                     "stepInterval":0.05}}}
```

`isActiveInput=true` always (the cast app is the foreground activity).
`applications` is empty when no session is running.

`LAUNCH` (frame 621):

```json
{"requestId":87,"type":"LAUNCH","appId":"7A6D1924",
 "senderDeviceName":"Power Armor 18T","language":"en-US",
 "supportedAppTypes":["WEB"]}
```

The receiver's reply was not captured cleanly — the capture window
ended while the receiver was fetching the receiver-app HTML from
gstatic over a separate HTTPS connection (parser saw raw HTTP bytes
on that adjacent SSL handle and bailed). Expected reply form (per the
Cast SDK contract):

```json
{"requestId":87,"type":"RECEIVER_STATUS",
 "status":{"applications":[{"appId":"7A6D1924",
                            "displayName":"Podcast Addict",
                            "isIdleScreen":false,
                            "sessionId":"<uuid>",
                            "statusText":"",
                            "transportId":"<uuid>",
                            "namespaces":[{"name":"urn:x-cast:com.google.cast.media"},
                                          {"name":"urn:x-cast:com.bambuna.podcastaddict.cast"}],
                            "appType":"WEB",
                            "iconUrl":"https://..."}],
           "isActiveInput":true,
           "volume":{...}}}
```

`STOP` (string evidence only, not exercised): closes the running app.

### 4.6 `media` (not observed live, schema documented)

Inbound from sender:

| `type`           | Required fields                                                                       |
| ---------------- | ------------------------------------------------------------------------------------- |
| `LOAD`           | `media:{contentId, contentType, streamType, metadata?}, autoplay?, currentTime?`     |
| `PAUSE`          | `mediaSessionId`                                                                      |
| `PLAY`           | `mediaSessionId`                                                                      |
| `SEEK`           | `mediaSessionId, currentTime, resumeState?`                                           |
| `STOP`           | `mediaSessionId`                                                                      |
| `SET_VOLUME`     | `mediaSessionId, volume:{level,muted}`                                                |
| `GET_STATUS`     | `mediaSessionId?`                                                                     |
| `QUEUE_LOAD`     | `items:[…], startIndex?, repeatMode?`                                                |

Outbound from receiver (status frames; 1 Hz while playing):

```json
{"type":"MEDIA_STATUS","requestId":<echo or 0>,
 "status":[{"mediaSessionId":1,
            "playbackRate":1.0,
            "playerState":"PLAYING"|"PAUSED"|"BUFFERING"|"IDLE",
            "currentTime":12.345,
            "supportedMediaCommands":15,
            "media":{...},
            "volume":{"level":1.0,"muted":false}}]}
```

The native receiver fills `currentTime` by polling
`CastDMRActivity.x0()` via the `n4.f0.n(sid)` callback
(see [05-playback.md §3](05-playback.md#3-transport-controls--pause--play--seek--stop--rate)).

## 5. End-to-end happy path (sender perspective)

```mermaid
sequenceDiagram
    autonumber
    participant S as Sender (Cast SDK)
    participant R as Receiver

    S->>R: TLS handshake (no SNI verification, self-signed accepted)
    S->>R: CONNECT (tp.connection)
    R->>S: CONNECTED
    S->>R: CHALLENGE (tp.deviceauth, binary)
    R->>S: RESPONSE { signature, leaf, intermediates } (tp.deviceauth, binary)
    S->>R: PING (tp.heartbeat)
    R->>S: PONG
    S->>R: GET_APP_AVAILABILITY (receiver)
    R->>S: { availability: ... }
    S->>R: GET_STATUS (receiver)
    R->>S: RECEIVER_STATUS { applications: [] }
    S->>R: LAUNCH { appId } (receiver)
    R->>S: RECEIVER_STATUS { applications: [{appId, sessionId, transportId, namespaces}] }
    Note over S,R: Sender now opens a virtual channel to transportId
    S->>R: CONNECT (tp.connection, dest=transportId)
    R->>S: CONNECTED
    S->>R: LOAD (media, dest=transportId)
    R->>S: MEDIA_STATUS PLAYING
    loop every 1s
        R->>S: MEDIA_STATUS { currentTime += 1 }
    end
    S->>R: PAUSE / PLAY / SEEK / STOP …
```
