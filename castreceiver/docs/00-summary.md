 RE summary — `com.softmedia.receiver.castapp`

This is the Cast-receiver sibling app of the SoftMedia / AirScreen
suite (Czech locale split: `split_config.cs.apk`) shipped on the
Echo Show 8 at firmware build `1.36.151708`.

## Documents

1. [01-overview.md](01-overview.md) — app architecture, native↔Java bridge,
   activity layout, callback shim `n4.f0`.
2. [02-discovery.md](02-discovery.md) — mDNS / SSDP / Eureka HTTP setup.
3. [03-authentication.md](03-authentication.md) — TLS server cert,
   device-auth challenge/response, cert chain.
4. [04-castv2-protocol.md](04-castv2-protocol.md) — wire framing,
   namespace catalog, per-namespace JSON schemas, end-to-end happy path.
5. [05-playback.md](05-playback.md) — LAUNCH → LOAD → render path,
   transport controls, screen-mirror flow.
6. [06-reimplementation-notes.md](06-reimplementation-notes.md) — gotchas
   for the [`scripts/poc_cast_sink.py`](../scripts/poc_cast_sink.py).

## Verified findings (with file evidence)

- **App is a SoftMedia/AirScreen Cast sink** that runs on Echo Show 8.
  Static evidence in [`src/java/sources/com/softmedia/receiver/app/`](../src/java/sources/com/softmedia/receiver/app/);
  live mDNS advertisement saved at
  [`scripts/captures/mdns_20260523-104142.txt`](../scripts/captures/mdns_20260523-104142.txt).
- **Native lib `libAirReceiver.so`** (8.6 MB, armv7-32, with BoringSSL)
  owns all TLS, CASTV2, and mDNS work. Java side is a thin AIDL +
  HandlerThread dispatcher.
- **TLS server cert = self-signed `CN=AIRSCREEN, OU=IONITECH`**.
  Captured live in [`cert/server_chain_01_AIRSCREEN.pem`](../cert/server_chain_01_AIRSCREEN.pem).
  Matching private key extracted by Frida (`EVP_PKEY_sign` hook),
  saved as [`scripts/captures/20260523-103955/rsa_priv_01.der`](../scripts/captures/20260523-103955/)
  (file gitignored). The key matches the cert byte-for-byte
  (`n head = da6b4f81d2a12f55` — verified).
- **Device-auth identity = standard Eureka Gen1 device cert**
  `CN=X752T FA8FCA659CB3`. Live capture decoded by
  [`scripts/probes/decode_deviceauth.py`](../scripts/probes/decode_deviceauth.py);
  certs saved as
  [`cert/devauth_leaf_X752T_FA8FCA659CB3.pem`](../cert/devauth_leaf_X752T_FA8FCA659CB3.pem)
  and
  [`cert/devauth_intermediate_01_Eureka_Gen1_ICA.pem`](../cert/devauth_intermediate_01_Eureka_Gen1_ICA.pem).
  Chain: `X752T FA8FCA659CB3` → `Eureka Gen1 ICA` → `Eureka Root CA`.
- **mDNS advertisement form** verified live (full TXT record + SRV +
  A in [`scripts/captures/mdns_20260523-104142.txt`](../scripts/captures/mdns_20260523-104142.txt)).
- **Port assignment is fallback-driven** — receiver requests 8009/8008,
  falls back to 8010/8011 when sibling AirReceiver app holds the
  canonical ports. Confirmed by live SRV record.
- **CASTV2 wire framing** byte-confirmed by Frida `SSL_read`/`SSL_write`
  hook of 1147 events over 5 minutes
  ([`scripts/captures/20260523-103955/`](../scripts/captures/20260523-103955/)).
  Decoded by [`scripts/probes/decode_castv2.py`](../scripts/probes/decode_castv2.py).
  Namespaces seen: `tp.heartbeat`, `receiver`, `tp.deviceauth`,
  `tp.connection`, `setup`.

## Unverified assumptions (in this RE pass)

These remain at varying levels of confidence; each notes what would be
needed to verify it for sure.

| # | Assumption                                                                                                                                                                                                                                                          | Confidence | How to verify                                                                                                                                       |
| - | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1 | Device-auth signature input = `SHA256(tls_server_cert_der) ‖ sender_nonce`, signed RSA-PKCS1v15-SHA256.                                                                                                                                                              | medium-high | Run the PoC against a real Android sender and check that device-auth succeeds. If not, try the alternate `SHA256(sender_nonce ‖ tls_server_cert_der)` ordering. |
| 2 | The X752T leaf private key in use is the publicly-leaked Eureka Gen1 key (not a freshly minted one).                                                                                                                                                                | high       | Hook `BN_mod_exp_mont_consttime` in Frida with a non-deduping pass (the current four exported entry points didn't fire during a 120 s capture).      |
| 3 | LAUNCH→RECEIVER_STATUS reply shape matches the standard Cast SDK contract (sessionId, transportId, namespaces).                                                                                                                                                     | high       | Capture window was too short to see the receiver's LAUNCH reply (the receiver was still fetching the receiver-app HTML from gstatic when capture ended). Re-run a 10-min capture with a stable sender to confirm. |
| 4 | The capability bitmap `ca=4101` (decimal) is correctly read as `VIDEO_OUT \| AUDIO_OUT \| CAN_LAUNCH_FROM_NEARBY`.                                                                                                                                                  | medium     | Bit-by-bit comparison against the Cast SDK source — out of scope here.                                                                              |
| 5 | Screen-mirror flow uses standard Chromecast WebRTC framing on `urn:x-cast:com.google.cast.webrtc`.                                                                                                                                                                  | medium     | Trigger a screen-mirror session from an Android phone and recapture; this RE pass did not exercise that path.                                       |
| 6 | The native `o4.a.I(ctx, deviceId, deviceName, modelName, 8008, 8009)` call is the **only** entry point that opens the Cast subsystem (no alternate path through e.g. `n4.m` msg 402+).                                                                              | high       | Static review of `n4.m.handleMessage` shows only msg 400 / 401 as Cast-related; messages 200/201 are AirPlay. Could be verified by hooking the message dispatcher in Frida. |
| 7 | `libvplayer_ffmpeg.so` has no DRM support (no Widevine/ClearKey/PSSH matches in strings).                                                                                                                                                                            | high       | Search the .so for `Widevine`, `ClearKey`, `pssh`, `cenc` — already done; no hits.                                                                  |
| 8 | The `eureka_info.public_key` field returned by the receiver is the leaf device-auth cert (not the TLS server cert).                                                                                                                                                  | high       | Already verified: head bytes of the PEM in `eureka_info.json` match the device-auth leaf cert (`be086ea3...`), not the TLS cert (`da6b4f81...`).    |

## Tools written

| Tool                                                                                          | Purpose                                                                                |
| --------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------- |
| [`scripts/probes/mdns_probe.py`](../scripts/probes/mdns_probe.py)                              | Iface-bound mDNS PTR/SRV/TXT/A/AAAA query                                              |
| [`scripts/probes/fetch_tls_chain.py`](../scripts/probes/fetch_tls_chain.py)                   | TLS server-chain probe (`SECLEVEL=0`)                                                  |
| [`scripts/probes/decode_castv2.py`](../scripts/probes/decode_castv2.py)                       | CASTV2 frame reassembler and pretty-printer                                            |
| [`scripts/probes/decode_deviceauth.py`](../scripts/probes/decode_deviceauth.py)               | Device-auth `CHALLENGE`/`RESPONSE` decoder + cert extractor                            |
| [`scripts/probes/scan_so_keys.py`](../scripts/probes/scan_so_keys.py)                          | .dynsym walker validating BoringSSL key-marshalling symbol availability               |
| [`scripts/probes/scan_so_embedded_keys.py`](../scripts/probes/scan_so_embedded_keys.py)       | PEM / DER private-key scan of `libAirReceiver.so`                                      |
| [`scripts/frida/cast_tls_sniff.js`](../scripts/frida/cast_tls_sniff.js)                       | Frida hook: SSL_read/SSL_write cleartext + RSA-key dumper                              |
| [`scripts/run_cast_tls_sniff.py`](../scripts/run_cast_tls_sniff.py)                            | Harness that resolves pid via `adb shell pidof`, runs the Frida hook, persists output  |
| [`scripts/poc_cast_sink.py`](../scripts/poc_cast_sink.py)                                      | Minimal pure-Python Cast sink (mDNS advertise + TLS + device-auth + media-controls)    |
