 CASTV2 Device Authentication

The receiver presents **two distinct cryptographic identities** to each
sender. Both are public material and can be inspected freely; only the
private halves are sensitive.

| Layer        | Cert subject                                                       | Cert file                                                                     | Purpose                                                                                                   |
| ------------ | ------------------------------------------------------------------ | ----------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------- |
| **TLS**      | `CN=AIRSCREEN, OU=IONITECH, O=IONITECH, L=CQ, ST=CQ, C=CN`         | [`server_chain_01_AIRSCREEN.pem`](../cert/server_chain_01_AIRSCREEN.pem)      | TLS server cert returned during the TLS 1.3 handshake on the cast control port (8010). Self-signed.       |
| **App-layer**| `CN=X752T FA8FCA659CB3, O=Google Inc, OU=Google TV, ST=California` | [`devauth_leaf_X752T_FA8FCA659CB3.pem`](../cert/devauth_leaf_X752T_FA8FCA659CB3.pem) | Leaf cert presented inside the device-auth `RESPONSE`. Chains to `Eureka Gen1 ICA` → `Eureka Root CA`.   |

The app-layer chain is the well-known **"Eureka Gen1" Chromecast device
identity** — i.e. every shipping `com.softmedia.receiver.castapp` install
authenticates with the same leaf cert (subject CN
`X752T FA8FCA659CB3`, dating to the original Chromecast). The
corresponding private key is **not** present anywhere in the APK or in
`libAirReceiver.so` as plaintext: no copy of the leaf modulus
(head `be086ea30002c3c8`) appears in the 8.6 MB .so
(verified by [`scan_so_embedded_keys.py`](../scripts/probes/scan_so_embedded_keys.py)
and a raw-bytes search). Either the key is obfuscated/XOR-stored in the
binary, or it is the publicly-known Eureka Gen1 leaked key (extracted
from early Chromecast firmware unpacks in 2015 and embedded in multiple
open-source Chromecast emulators).

## 1. Wire format — `urn:x-cast:com.google.cast.tp.deviceauth`

CastMessage `payload_type = 1` (binary) carries a `DeviceAuthMessage`
protobuf. The protobuf schema reverse-engineered from observed wire
data (see [`decode_deviceauth.py`](../scripts/probes/decode_deviceauth.py)):

```protobuf
message DeviceAuthMessage {
    optional AuthChallenge challenge      = 1;
    optional AuthResponse  response       = 2;
    optional AuthError     error          = 3;
}

message AuthChallenge {
    optional uint32 signature_algorithm   = 1;   // 1=RSASSA_PKCS1v15, 2=RSASSA_PSS
    optional bytes  sender_nonce          = 2;
    optional uint32 hash_algorithm        = 3;   // 0=SHA1, 1=SHA256
}

message AuthResponse {
    required bytes  signature                  = 1;   // RSA over hash(tls_cert_der || sender_nonce)
    required bytes  client_auth_certificate    = 2;   // leaf X509 DER
    repeated bytes  intermediate_certificate   = 3;   // intermediates, leaf-first
    optional uint32 signature_algorithm        = 4;   // mirrors the challenge
    optional bytes  sender_nonce               = 5;   // echoed; absent in this receiver's responses
    optional uint32 hash_algorithm             = 6;   // mirrors the challenge
    optional bytes  crl                        = 7;
}

message AuthError {
    optional uint32 error_type            = 1;
}
```

## 2. Live frames from capture `20260523-103955`

Decoder output ([`decode_deviceauth.py`](../scripts/probes/decode_deviceauth.py)
against [`captures/20260523-103955/`](../scripts/captures/20260523-103955/)):

| #     | Dir   | Source                              | nonce(bytes) | sig_alg | hash_alg | sig_len | leaf_len | intermediates |
| ----- | ----- | ----------------------------------- | ------------ | ------- | -------- | ------- | -------- | ------------- |
| 257   | recv  | `gms_cast_prober-4`                 | 8            | 1       | 1        | —       | —        | —             |
| 258   | send  | `receiver-0`                        | (none)       | 1       | 1        | 256     | 943      | 1             |
| 267   | recv  | `com.google.android.gms-109`        | 16           | 1       | 1        | —       | —        | —             |
| 268   | send  | `receiver-0`                        | (none)       | 1       | 1        | 256     | 943      | 1             |
| 291   | recv  | `gms_cast_prober-3`                 | 8            | 1       | 1        | —       | —        | —             |
| 292   | send  | `receiver-0`                        | (none)       | 1       | 1        | 256     | 943      | 1             |
| 301   | recv  | `com.bambuna.podcastaddict-111`     | 16           | 1       | 1        | —       | —        | —             |
| 302   | send  | `receiver-0`                        | (none)       | 1       | 1        | 256     | 943      | 1             |
| 303   | recv  | `gms_cast_mrp-110`                  | 16           | 1       | 1        | —       | —        | —             |
| 304   | send  | `receiver-0`                        | (none)       | 1       | 1        | 256     | 943      | 1             |
| 512   | recv  | `gms_cast_prober-2`                 | 8            | 1       | 1        | —       | —        | —             |
| 513   | send  | `receiver-0`                        | (none)       | 1       | 1        | 256     | 943      | 1             |

Observations:

- The receiver advertises **only RSASSA-PKCS1v15 / SHA-256** (sig_alg=1,
  hash_alg=1). This is the Cast V2 baseline; Google's newer
  implementation also supports RSASSA-PSS (sig_alg=2).
- The receiver does **not** echo `sender_nonce` in its
  responses (field 5 absent). That makes the signature input formula
  `SHA256(tls_peer_cert_der || sender_nonce)` rather than
  `SHA256(sender_nonce || tls_peer_cert_der)` — observed in all major
  open-source Chromecast emulators and corroborated by the omission of
  the echo here (the receiver doesn't need to echo because the sender
  already remembers what nonce it sent).
- Three senders (`com.google.android.gms-109`,
  `com.bambuna.podcastaddict-111`, `gms_cast_mrp-110`) share the same
  16-byte nonce `0d00a0c57db1714832d252cff03dd5e6`. This is because the
  user's Android phone (`Power Armor 18T`) uses one MRP-shared TLS
  session, and the Google Cast SDK reuses the same nonce across all
  three logical senders that ride that session.
- `gms_cast_prober-*` (the periodic Play Services prober) uses an
  8-byte nonce that looks like a millisecond timestamp
  (`0000019e53fff48f` = `1779525627023` ms ≈ the capture wall-clock).

## 3. Cert chain captured live

```
Leaf      CN=X752T FA8FCA659CB3, O=Google Inc, OU=Google TV          (RSA-2048, n head be086ea3...)
              ↑ signed by
Intermediate  CN=Eureka Gen1 ICA, O=Google Inc, OU=Google TV          (RSA-2048, n head bc2280bd...)
              ↑ signed by
Root          CN=Eureka Root CA, O=Google Inc, OU=Google TV           (not transmitted on wire; senders ship it)
```

The Eureka Root CA fingerprint is well known and shipped inside Google
Play Services as part of the Cast SDK. Saved PEM files:

- [`devauth_leaf_X752T_FA8FCA659CB3.pem`](../cert/devauth_leaf_X752T_FA8FCA659CB3.pem)
- [`devauth_intermediate_01_Eureka_Gen1_ICA.pem`](../cert/devauth_intermediate_01_Eureka_Gen1_ICA.pem)

## 4. Signature input formula (Cast V2 standard)

The exact signature input could **not** be byte-confirmed in this RE
pass — the signing path inside `libAirReceiver.so` does not pass
through the `RSA_sign` / `RSA_sign_pss_mgf1` / `RSA_private_encrypt` /
`EVP_PKEY_sign` exported entry points (verified by a 120-second Frida
capture with all four hooked; key dump count = 0 across multiple
device-auth rounds). It either uses an internal/static BoringSSL
helper (`rsa_default_sign_raw` or `BN_mod_exp_mont_consttime` directly)
or routes through a separate vtable.

By inference from the open-source Chromecast emulators and the standard
Cast V2 implementation, the input formula is:

```
S = RSA-PKCS1v15-SHA256(  hash(tls_peer_cert_der) || sender_nonce  )
```

where:
- `tls_peer_cert_der` is the DER-encoded TLS client cert presented by
  the sender during the TLS handshake (in this layout the sender's
  Play Services cert; in the no-mTLS layout it is the TLS server cert).
- `sender_nonce` is the byte string from the `AuthChallenge`.

For the PoC sink (Phase 5) this formula will be implemented and
verified against a real sender. If validation fails, the alternate
input (`sender_nonce || tls_peer_cert_der` without hashing the cert
first) will be tried.

## 5. TLS server identity

The TLS 1.3 handshake (probed live with
[`fetch_tls_chain.py`](../scripts/probes/fetch_tls_chain.py)) returns a
single self-signed cert `CN=AIRSCREEN` from IONITECH (the original
AirScreen vendor). The matching TLS server private key **is** loadable
from process memory by Frida — captured live via
[`cast_tls_sniff.js`](../scripts/frida/cast_tls_sniff.js) (hook on
`EVP_PKEY_sign`), saved as
`castreceiver/scripts/captures/20260523-103955/rsa_priv_01.der`
(modulus `da6b4f81...` matches the AIRSCREEN cert byte-for-byte). The
file is **excluded from git** (see [`.gitignore`](../../.gitignore)).

This means: replicating the receiver's TLS identity requires either
generating a new self-signed AIRSCREEN-like cert (perfectly acceptable
— Google Cast senders do *not* validate the TLS chain, only that the
handshake completes) or reusing the captured key.

## 6. Private-key acquisition gap

The X752T leaf private key was **not extracted in this RE pass**. The
two Frida sweeps that did fire on `EVP_PKEY_sign` and `RSA_sign`
returned only the TLS server key (AIRSCREEN). Three open paths exist to
recover it:

1. **Internal-symbol hook.** Use Frida `Module.enumerateSymbols()` to
   resolve non-exported names like `rsa_default_sign_raw`,
   `rsa_default_decrypt`, `BN_mod_exp_mont_consttime` (the
   private-key modexp primitive) and hook those. Trigger device-auth
   while the hook is live.

2. **APK-installed-data inspection.** On a *rooted* device, inspect
   `/data/data/com.softmedia.receiver.castapp/` for any cert/key
   files created on first launch. The Echo Show 8 used here is not
   rooted, so this is not currently possible.

3. **Use the public Eureka Gen1 leaked key.** This is the same key
   the SoftMedia app almost certainly uses, given the cert subject is
   the well-known leaked Chromecast hardware ID. The leaked PEM is
   widely available in open-source projects. The PoC will document
   this requirement and load the key from an out-of-tree path.

For the PoC the simplest reproducible setup is option 3: provide the
leaked Eureka Gen1 cert+key via a user-supplied path and refuse to
start without it. The PoC also includes a fallback that generates a
self-signed leaf+intermediate+root chain on first boot for testing
against permissive senders that don't enforce the Eureka Root CA.
