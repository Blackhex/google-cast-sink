 Cast Discovery — mDNS + SSDP + Eureka `/setup`

## 1. Service types

Both string-table evidence and live captures agree the receiver
advertises on three RFC-6762 mDNS service types:

| Service                 | Source evidence                                                      | Purpose                  |
| ----------------------- | -------------------------------------------------------------------- | ------------------------ |
| `_googlecast._tcp`      | strings hit in [`strings_cast_hits.txt`](../src/native/strings_cast_hits.txt)<br>live announcement in [`mdns_20260523-104142.txt`](../scripts/captures/mdns_20260523-104142.txt) | CASTV2 control channel  |
| `_airplay._tcp`         | strings hit                                                          | AirPlay (sibling app)    |
| `_raop._tcp`            | strings hit                                                          | AirTunes audio receiver  |

Only `_googlecast._tcp` matters for the Cast subsystem. The mDNS
coordinator [`s4.a`](../src/java/sources/s4/a.java) supports three
back-ends — `NATIVE_MDNS` (default; delegated to the native
[`e/e/e/e/e/f.java`](../src/java/sources/e/e/e/e/e/f.java)),
`JMDNS` (via `b5.a`), and `NSD_MANAGER` (via `s4.b`) — selectable at
runtime.

## 2. Live announcement for `EchoShow8-CastReceiver`

Captured from `192.168.50.132:5353` with
[`probes/mdns_probe.py`](../scripts/probes/mdns_probe.py):

```
PTR  _googlecast._tcp.local
       → EchoShow8-CastReceiver._googlecast._tcp.local        ttl 10
SRV  EchoShow8-CastReceiver._googlecast._tcp.local
       prio 0 weight 0 port 8010 target 192-168-50-132.local  ttl 10
TXT  EchoShow8-CastReceiver._googlecast._tcp.local
       cd      = 51bb39101d6342e887d01b2c0991a599
       id      = 51bb39101d6342e887d01b2c0991a599
       fn      = EchoShow8-CastReceiver
       md      = AirReceiver
       rmodel  = AirReceiver
       ve      = 05
       bs      = E6799C42E048
       nf      = 1
       ic      = /setup/icon.png
       ca      = 4101
       st      = 0
       rs      =
       rm      =
A    192-168-50-132.local → 192.168.50.132                    ttl 10
```

### TXT key meanings (inferred)

| Key      | Value in capture                  | Meaning                                                                                                |
| -------- | --------------------------------- | ------------------------------------------------------------------------------------------------------ |
| `id`     | `51bb3910...991a599` (32 hex)     | device-unique identifier; SSDP UDN is the same value with dashes (see §4)                              |
| `cd`     | same as `id`                      | "cloud device" identifier (often a CRC-style hash; here equal to `id`)                                  |
| `fn`     | `EchoShow8-CastReceiver`          | friendly name shown in the sender's UI                                                                  |
| `md`     | `AirReceiver`                     | model name (this app's product)                                                                         |
| `rmodel` | `AirReceiver`                     | redundant model field (SoftMedia-specific)                                                              |
| `ve`     | `05`                              | mDNS record/version protocol marker, same as Google's own devices (Nest Hub / Home Mini also `05`)      |
| `bs`     | `E6799C42E048`                    | "base station" / Bluetooth-like 6-byte hex identifier; equals the device MAC address                    |
| `nf`     | `1`                               | "needs first-time setup"? Always `1` here                                                              |
| `ic`     | `/setup/icon.png`                 | HTTP path of the receiver icon                                                                          |
| `ca`     | `4101`                            | capability bitmap (decimal). 4101 = `0x1005` = `VIDEO_OUT | AUDIO_OUT | something`. Google's own devices report 199172/463365 for richer capabilities |
| `st`     | `0`                               | session state — `0` = idle, `1` = active session                                                       |
| `rs`     | empty                             | when active, the running app's friendly name (e.g. `Youtube`, `Bluetooth Audio` seen on other devices)  |
| `rm`     | empty                             | "rest of session marker"; populated on real Google Nest devices                                         |

## 3. Port assignment & fallback

The Java dispatcher always *asks* for `8008/8009`:

```java
// n4/m.java
o4.a.I(ctx, deviceId, deviceName, modelName, 8008, 8009);
```

…but the native side performs port fallback when those ports are busy
(here the sibling `com.softmedia.receiver` AirPlay app already owns
8008/8009), then publishes the *actual* bound ports back through:

```java
int[] ports = new int[2];
o4.a.i(ports);            // ports[0] = TLS, ports[1] = HTTP
m.B = ports[0]; m.C = ports[1];
```

In the live capture the bound ports were:

- TLS / Cast control channel: **8010** (matches `SRV.port = 8010`)
- HTTP / Eureka setup channel: **8011** (verified by fetching
  `http://192.168.50.132:8011/setup/eureka_info` — see §5)

The canonical Google Cast ports are 8009 (TLS) / 8008 (HTTP). The
fallback uses `canonical_port + 2` on each, giving 8010 / 8011 here.

## 4. SSDP / DIAL device description

The same native module also serves a DIAL XML device description.
Strings observed in [`strings_cast_hits.txt`](../src/native/strings_cast_hits.txt):

- `/ssdp/device-desc.xml`
- `/ssdp/notfound`
- `/apps/`
- `/apps/{appId}/run`

The SSDP UDN matches the mDNS `id` field with dashes inserted at the
standard UUID positions:

```
mDNS id   = 51bb39101d6342e887d01b2c0991a599
SSDP UDN  = uuid:51bb3910-1d63-42e8-87d0-1b2c0991a599
```

## 5. Setup channel — HTTP on the receiver port

The native HTTP server exposes Google's full `eureka` setup API
(`/setup/...` endpoints listed verbatim in
[`strings_cast_hits.txt`](../src/native/strings_cast_hits.txt)).
The key endpoint for sender-side discovery is `GET /setup/eureka_info`:

```text
http://192.168.50.132:8011/setup/eureka_info?
  params=version,audio,name,build_info,detail,device_info,net,wifi,setup,
         settings,opt_in,opencast,multizone,proxy,night_mode_params,
         user_eq_settings,room_equalizer
  &options=detail
```

The reply (saved at
[`castreceiver/cert/eureka_info.json`](../cert/eureka_info.json)) contains:

- `device_info.mac_address` = `E6:79:9C:42:E0:48` (matches mDNS `bs`)
- `device_info.ssdp_udn` = `51bb3910-1d63-42e8-87d0-1b2c0991a599`
  (matches mDNS `id` and SSDP UDN above)
- `device_info.model_name` = `AirReceiver`
- `device_info.manufacturer` = `Google Inc.` (spoofed)
- `device_info.public_key` = PEM-encoded **leaf certificate** used by
  this receiver to authenticate itself during CASTV2 device-auth
  (extracted to
  [`leaf_X752T_FA8FCA659CB3.pem`](../cert/leaf_X752T_FA8FCA659CB3.pem) — see
  [03-authentication.md](03-authentication.md)).
- `name` = `EchoShow8-CastReceiver`
- `version` = `8`
- `build_info.cast_build_revision` = `1.36.151708`

Other endpoints exposed (string-evidence only, not all exercised):
`/setup/{set_eureka_info, scan_results, save_wifi, connect_wifi,
forget_wifi, reboot, play_sound, icon.png, get_app_device_id,
get_log_report, send_log_report, ble_setup, offer, supported_locales,
supported_timezones, configured_networks, multizone_join_group,
multizone_disband_group, multizone_leave_group,
multizone_set_audio_output_delay, multizone/{join_group, disband_group,
leave_group}}`.

## 6. Coexistence with other Cast services on the same host

A single mDNS query observed on this LAN three Cast services *from the
same device*:

| Friendly name                | Port | id (TXT)                            | bs (TXT)        | Source app                                                  |
| ---------------------------- | ---- | ----------------------------------- | --------------- | ----------------------------------------------------------- |
| `EchoShow8-CastReceiver`     | 8010 | `51bb39101d63...`                   | `E6799C42E048`  | **`com.softmedia.receiver.castapp`** (this app)             |
| `EchoShow8-AirReceiver[Cast]`| 8009 | `c45c77f054ca...`                   | `672A0829CB05`  | sibling `com.softmedia.receiver` (AirPlay app's cast mode)  |
| `Echo Show 8`                | 8009 | `9a1788de81974cdf92f9abf7eee90fa7`  | `FA8FCA73`      | native Fire OS Cast (Amazon)                                |

This is also why the castapp had to fall back to 8010/8011 — the two
other services are already on 8009 (and the sibling AirReceiver's HTTP
on 8008).

## 7. DNS-SD subtype PTRs are mandatory for sender discovery

Browsing for the bare `_googlecast._tcp.local.` parent service type is
enough to make a device show up in generic mDNS tools (Service Browser,
`zeroconf.ServiceBrowser`, `avahi-browse`), but is **not enough** for
the Google Cast SDK pickers shipped inside sender apps. Those pickers
issue **subtype-filtered PTR queries** like
`_233637DE._sub._googlecast._tcp.local.` and only show devices that
respond to that specific subtype. A device without the matching
subtype PTR is silently filtered out of every Cast picker — even
though the parent PTR, SRV, TXT and HTTP/TLS endpoints all look correct.

This was confirmed live against the YouTube Android app: the PoC sink
with full TXT + eureka_info + working CASTV2 lifecycle was
**invisible** to YouTube until the four subtype PTRs were added, after
which it appeared on the first picker open.

### Subtypes published by `castreceiver`'s `n4.m.c0()`

Verbatim from [`n4/m.java`](../src/java/sources/n4/m.java) (`c0()`,
the Cast registration path):

```java
ArrayList<String> subtypes = new ArrayList<>();
subtypes.add("%9E5E7C8F47989526C9BCD95D24084F6F0B27C5ED");  // 40-hex SHA-1 multi-app discovery key
subtypes.add("0F5096E8");                                    // baseline subtype #1
subtypes.add("674A0243");                                    // baseline subtype #2
if (a1.Y()) {
    subtypes.add("233637DE");                                // YouTube — gated by remote-config flag
}
s4.a.b("_googlecast._tcp", "_googlecast._tcp", strL, this.C,
       subtypes.toArray(new String[0]), txtMap);
```

### Cast app-ID to subtype mapping

| Subtype     | Cast app                              | Senders that query for it           |
| ----------- | ------------------------------------- | ----------------------------------- |
| `CC1AD845`  | Default Media Receiver                | PodcastAddict, Spotify, PyChromecast |
| `233637DE`  | YouTube                               | YouTube Android/iOS                 |
| `0F5096E8`  | (baseline; unknown app)               | always-on                           |
| `674A0243`  | (baseline; unknown app)               | always-on                           |
| `%9E5E7C8F47989526C9BCD95D24084F6F0B27C5ED` | multi-app discovery digest | Cast SDK service-search broadcasts |

The cast app ID is the 8 hex characters before `._sub.` in the queried
PTR. To see what your phone is actually asking for, run
`avahi-browse -r _googlecast._tcp` while opening the picker, or
capture `udp port 5353` on the LAN and grep for `_sub._googlecast`.

### On-wire shape of a subtype announcement

For each subtype the device emits one extra PTR record alongside the
parent PTR; SRV and TXT are shared:

```
PTR  _233637DE._sub._googlecast._tcp.local.
       → PoC-Cast-v4._googlecast._tcp.local        ttl 4500
SRV  PoC-Cast-v4._googlecast._tcp.local
       prio 0 weight 0 port 8009 target be5dc4ec…local
TXT  PoC-Cast-v4._googlecast._tcp.local
       … (same TXT as parent) …
```

### python-zeroconf API note

`python-zeroconf` 0.149.16 cannot register the subtype `ServiceInfo`
using the parent's instance name — that raises
`ServiceNameAlreadyRegistered`. Use a **fully-qualified subtype
instance name** instead, sharing addresses/port/properties/server with
the parent:

```python
parent_info = ServiceInfo(
    "_googlecast._tcp.local.",
    f"{name}._googlecast._tcp.local.",
    addresses=addrs, port=8009, properties=txt, server=server,
)
await azc.async_register_service(parent_info)

for sub in ("233637DE", "CC1AD845", "0F5096E8", "674A0243"):
    sub_type = f"_{sub}._sub._googlecast._tcp.local."
    sub_info = ServiceInfo(
        sub_type,
        f"{name}.{sub_type}",                # NOT f"{name}._googlecast._tcp.local."
        addresses=addrs, port=8009, properties=txt, server=server,
    )
    await azc.async_register_service(sub_info)
```

See [`scripts/poc_cast_sink.py`](../scripts/poc_cast_sink.py)
`_advertise_mdns()` for the working implementation.
