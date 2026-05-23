 Re-implementation Notes for `poc_cast_sink.py`

This document captures the practical gotchas that came out of the live
RE — anything that isn't obvious from the protocol docs themselves but
will bite a re-implementer.

## 1. Library choices

| Concern                                | Choice                                            | Why                                                                                              |
| -------------------------------------- | ------------------------------------------------- | ------------------------------------------------------------------------------------------------ |
| mDNS service registration              | `zeroconf` (Python)                               | Pure-Python, supports the multi-record reply form needed by Cast probers. Already a project dep. |
| TLS server (control port)              | `asyncio` + `ssl.SSLContext`                      | Stdlib; supports TLS 1.3 with custom cert + key.                                                  |
| X.509 / RSA crypto                     | `cryptography`                                    | Already a project dep. Generates self-signed certs and signs the device-auth response.            |
| Protobuf                               | hand-rolled varint walker (see `decode_castv2.py`) | The wire format is small (only `CastMessage` and `DeviceAuthMessage`); pulling `protobuf` is overkill. |
| HTTP `/setup` endpoints                | bare `asyncio` HTTP/1.1                           | The receiver also serves these over plain HTTP on a sibling port; tiny implementation.            |

## 2. mDNS gotchas

- The TXT record **must** include `cd`, `id`, `fn`, `md`, `ve`, `bs`,
  `nf`, `ic`, `ca`, `st`. See [02-discovery.md §2](02-discovery.md#2-live-announcement-for-echoshow8-castreceiver)
  for the exact values used by the captured receiver. Missing keys
  cause Google Cast SDK senders to drop the device from discovery
  entirely.
- `id` must be exactly 32 hex characters (no dashes); it derives the
  SSDP UDN by inserting dashes at the standard UUID positions.
- `cd` may be different from `id` on real Google devices (it is on the
  Nest Hub) but the SoftMedia receiver sets them equal. Either works
  with the Cast SDK.
- `ve` = `05` is what every Cast device on the LAN advertises today
  (verified against Nest Hub, Home Mini, TV Streamer, Cast Group).
- `bs` = the device MAC address as 12 hex chars (no separators). The
  Cast SDK uses it for "device-near-me" detection; senders show
  a flag icon if they recognise the MAC's OUI.
- `ca` is a capability bitmap; `4101` covers `VIDEO_OUT | AUDIO_OUT |
  CAN_LAUNCH_FROM_NEARBY`. Real Nest Audio is `199172`.
- `nf` = `1` on all devices observed; meaning is poorly documented but
  setting it to `0` or omitting it makes some senders skip the device.

## 3. Port-fallback isn't required for a fresh sink

The SoftMedia app fell back from 8009/8008 to 8010/8011 because the
sibling AirReceiver app already owned the canonical ports
(see [02-discovery.md §3](02-discovery.md#3-port-assignment--fallback)).
A fresh sink on a host with no other Cast software should use
`8009 (TLS) / 8008 (HTTP)`. Senders only consult the SRV record so
non-canonical ports also work as long as `port` in the SRV matches
the actual bound listener.

## 4. The two-identity model is non-negotiable

The TLS server identity and the device-auth identity are **separate
keys**. The TLS handshake completes with whatever self-signed cert
the receiver presents (the Cast SDK skips full chain validation); the
device-auth handshake is what proves the receiver is a "real
Chromecast" to the sender's Play Services. The sender verifies the
device-auth signature back to Google's hard-coded **Eureka Root CA**
(shipped inside Play Services).

This means:

- TLS cert can be **anything self-signed**. The PoC ships a freshly
  generated one with a copy of the AIRSCREEN subject
  (`CN=AIRSCREEN, OU=IONITECH, …`) so it looks identical to the real
  thing.
- Device-auth cert+key **must** be a real Eureka Gen1 (or Gen2) device
  identity. The captured leaf cert subject is the well-known
  `CN=X752T FA8FCA659CB3` (Chromecast Gen1 hardware ID), which means
  the SoftMedia app loads the **publicly-leaked Eureka Gen1 device
  key** that has been circulating since 2015 in CTF writeups and
  open-source projects such as `pychromecast`, `castnow`, and
  `chromecast-emulator`.
- The PoC requires the user to supply this key (it is not committed to
  this repo). The required files are:
  - `castreceiver/cert/eureka_leaf.pem` — leaf cert
  - `castreceiver/cert/eureka_leaf.key` — leaf private key (PEM)
  - `castreceiver/cert/eureka_intermediate.pem` — intermediate cert
  - Files matching `eureka_*.key` are git-ignored.

## 5. Device-auth signature input

By inference (see [03-authentication.md §4](03-authentication.md#4-signature-input-formula-cast-v2-standard))
the formula is:

```python
import hashlib
sig_input = hashlib.sha256(tls_peer_cert_der).digest() + sender_nonce
signature = pkcs1v15_rsa_sign(sig_input, hash="SHA256", key=eureka_leaf_key)
```

…where `tls_peer_cert_der` is the **sender's** TLS cert during a
mutual-TLS handshake, or the **receiver's own** TLS server cert in
the no-mTLS path that Cast V2 actually uses (the sender does not
present a cert during the TLS handshake; the receiver signs over its
own TLS cert + the nonce, proving "I am Chromecast hardware AND I
hold the TLS private key associated with this TLS session").

The PoC tries the no-mTLS form first; if a sender rejects, swap to
the sender-cert form (kept as a code branch).

## 6. CASTV2 framing implementation tips

- Always read the 4-byte length prefix in a separate `await reader.readexactly(4)`
  rather than expecting it to come bundled with the body. The captured
  receiver also does it this way.
- Reply to PING with bare `{"type":"PONG"}` — don't echo `requestId`.
  The Cast SDK doesn't care, and the real receiver doesn't echo it.
- The sender expects `requestId` to be echoed on every JSON-payload
  reply (LAUNCH→RECEIVER_STATUS, GET_STATUS→RECEIVER_STATUS,
  LOAD→MEDIA_STATUS). Missing `requestId` causes the sender to time
  out the request and retry.
- `RECEIVER_STATUS` is also broadcast (unsolicited, `requestId=0`)
  when the application state changes — e.g. after a LAUNCH starts
  the receiver app, after a STOP, after a volume change. Senders
  subscribe to these.
- Per-virtual-channel state: track each `(source_id, destination_id)`
  pair as an independent virtual connection. Heartbeats are
  per-channel; closing one channel via `tp.connection / CLOSE` does
  not close the TLS connection (the TLS connection is shared).

## 7. Eureka HTTP endpoints to implement

Minimum set for sender discovery and reflection:

- `GET /setup/eureka_info` — return JSON with `name`, `version`,
  `device_info.{ssdp_udn, mac_address, manufacturer, product_name,
  model_name, public_key}`. (`public_key` is the device-auth leaf
  cert in PEM form. The sender uses this to short-circuit the
  device-auth signature path on subsequent reconnects.)
- `GET /setup/icon.png` — the receiver icon (any 64×64 PNG works).

Optional (only needed for advanced features):

- `POST /setup/set_eureka_info` — sender-side wifi setup;
  unimplemented in the PoC.

## 8. LAUNCH response — what the sender expects

After a LAUNCH frame, the receiver must respond with a
`RECEIVER_STATUS` containing a populated `applications` array that
includes a `sessionId` and `transportId`. The sender then opens a
**new virtual channel** with `destination_id = transportId` via a
`tp.connection / CONNECT` and starts pushing media commands on the
`cast.media` namespace addressed to that `transportId`.

For the PoC `sessionId` and `transportId` are random UUIDs. The
`namespaces` array advertises which namespaces the WebView-side
"receiver app" accepts. For the Default Media Receiver
(`appId=CC1AD845`) the list is `urn:x-cast:com.google.cast.media`
plus the standard transport namespaces.

## 9. Timeline-advancing MEDIA_STATUS

The PoC needs to drive a moving timeline for the sender UI to render
a progress bar. The pattern that matches Cast SDK expectations:

- On `LOAD`: send back an immediate MEDIA_STATUS with
  `playerState="BUFFERING"`, then ~200 ms later one with
  `"PLAYING"` and `currentTime=startTime`.
- Every 1 s: send MEDIA_STATUS with `currentTime += 1.0`.
- On `PAUSE`: send MEDIA_STATUS with `"PAUSED"` and stop advancing.
- On `PLAY` (after pause): send MEDIA_STATUS with `"PLAYING"` and
  resume advancing.
- On `SEEK`: jump `currentTime` to the requested value and immediately
  send a MEDIA_STATUS.
- On `STOP`: send MEDIA_STATUS with `"IDLE"`, `idleReason="CANCELLED"`,
  and stop advancing. Optionally also broadcast a RECEIVER_STATUS
  with empty `applications` if the app should fully unload.

## 10. Differences vs. open-source Chromecast emulators

- The SoftMedia receiver does not advertise `urn:x-cast:com.google.cast.webrtc`
  on the `applications.namespaces` array even though the string is in
  the .so — confirming that screen mirroring is only advertised once a
  mirroring sender requests it (lazy advertisement).
- The native HTTP server returns `Server:` headers identical to a real
  Chromecast (`Server: Eureka/...`), per string evidence. The PoC
  mimics this.
- The `sender-0 → receiver-0` PING/PONG channel is opened by the
  sender **before** authenticating. The receiver responds to PONG
  even with no CONNECT preceding. The PoC does the same (it is
  needed to avoid the sender giving up before device-auth completes).
