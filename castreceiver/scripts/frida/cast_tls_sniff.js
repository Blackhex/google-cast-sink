// cast_tls_sniff.js — hooks BoringSSL inside libAirReceiver.so to capture:
//   * cleartext CASTV2 frames via SSL_read/SSL_write
//   * leaf RSA private key via SSL[_CTX]_use_PrivateKey / SSL[_CTX]_use_RSAPrivateKey
//   * cert chain at handshake completion (peer certificate is sender-side; for receiver
//     side we dump our own chain by hooking the cert-load family below)
//
// Wire format to the Python harness uses send({tag,...}, payload?).

"use strict";

const LIB = "libAirReceiver.so";
let mod = null;

function ensureModule() {
    if (mod) return mod;
    mod = Process.findModuleByName(LIB);
    if (!mod) {
        const all = Process.enumerateModules().map(m => m.name);
        throw new Error("module not loaded; have=" + all.slice(0, 12).join(","));
    }
    return mod;
}

function sym(name) {
    const m = ensureModule();
    const addr = Module.findExportByName(LIB, name);
    if (!addr) {
        send({ tag: "warn", msg: "missing export " + name });
    }
    return addr;
}

function asInt(p) {
    if (typeof p === "number") return p;
    if (p && typeof p.toInt32 === "function") return p.toInt32();
    return parseInt(String(p), 16);
}

// ---------- TLS payload capture ----------

const inflight = new Map(); // tid -> {ssl, buf, num}

function hookSSLRead() {
    const addr = sym("SSL_read");
    if (!addr) return;
    Interceptor.attach(addr, {
        onEnter(args) {
            inflight.set(this.threadId, { ssl: args[0], buf: args[1], num: args[2].toInt32() });
        },
        onLeave(retval) {
            const ctx = inflight.get(this.threadId);
            inflight.delete(this.threadId);
            const n = retval.toInt32();
            if (!ctx || n <= 0) return;
            try {
                const bytes = ctx.buf.readByteArray(n);
                send({ tag: "ssl_read", ssl: ctx.ssl.toString(), n: n }, bytes);
            } catch (e) {
                send({ tag: "err", msg: "ssl_read read: " + e });
            }
        },
    });
}

function hookSSLWrite() {
    const addr = sym("SSL_write");
    if (!addr) return;
    Interceptor.attach(addr, {
        onEnter(args) {
            const ssl = args[0];
            const buf = args[1];
            const n = args[2].toInt32();
            if (n <= 0) return;
            try {
                const bytes = buf.readByteArray(n);
                send({ tag: "ssl_write", ssl: ssl.toString(), n: n }, bytes);
            } catch (e) {
                send({ tag: "err", msg: "ssl_write read: " + e });
            }
        },
    });
}

// ---------- Private-key extraction ----------

let i2d_PrivateKey = null;
let i2d_RSAPrivateKey = null;
let EVP_PKEY_get0_RSA = null;

function setupKeyHelpers() {
    const a = sym("i2d_PrivateKey");
    if (a) i2d_PrivateKey = new NativeFunction(a, "int", ["pointer", "pointer"]);
    const b = sym("i2d_RSAPrivateKey");
    if (b) i2d_RSAPrivateKey = new NativeFunction(b, "int", ["pointer", "pointer"]);
    const c = sym("EVP_PKEY_get0_RSA");
    if (c) EVP_PKEY_get0_RSA = new NativeFunction(c, "pointer", ["pointer"]);
}

function dumpEvpKey(pkey, source) {
    if (pkey.isNull()) return;
    if (i2d_PrivateKey) {
        try {
            const len = i2d_PrivateKey(pkey, ptr(0));
            if (len > 0 && len < 8192) {
                const out = Memory.alloc(len);
                const slot = Memory.alloc(Process.pointerSize);
                slot.writePointer(out);
                i2d_PrivateKey(pkey, slot);
                const bytes = out.readByteArray(len);
                send({ tag: "evp_priv_der", source: source, len: len }, bytes);
            } else {
                send({ tag: "warn", msg: "i2d_PrivateKey len=" + len + " src=" + source });
            }
        } catch (e) {
            send({ tag: "err", msg: "i2d_PrivateKey: " + e });
        }
    }
    if (EVP_PKEY_get0_RSA && i2d_RSAPrivateKey) {
        try {
            const rsa = EVP_PKEY_get0_RSA(pkey);
            if (!rsa.isNull()) {
                const len = i2d_RSAPrivateKey(rsa, ptr(0));
                if (len > 0 && len < 8192) {
                    const out = Memory.alloc(len);
                    const slot = Memory.alloc(Process.pointerSize);
                    slot.writePointer(out);
                    i2d_RSAPrivateKey(rsa, slot);
                    const bytes = out.readByteArray(len);
                    send({ tag: "rsa_priv_der", source: source + "/via_get0_RSA", len: len }, bytes);
                }
            }
        } catch (e) {
            send({ tag: "err", msg: "i2d_RSAPrivateKey: " + e });
        }
    }
}

function dumpRsaKeyDirect(rsa, source) {
    if (rsa.isNull() || !i2d_RSAPrivateKey) return;
    try {
        const len = i2d_RSAPrivateKey(rsa, ptr(0));
        if (len > 0 && len < 8192) {
            const out = Memory.alloc(len);
            const slot = Memory.alloc(Process.pointerSize);
            slot.writePointer(out);
            i2d_RSAPrivateKey(rsa, slot);
            const bytes = out.readByteArray(len);
            send({ tag: "rsa_priv_der", source: source, len: len }, bytes);
        }
    } catch (e) {
        send({ tag: "err", msg: "rsa direct: " + e });
    }
}

function hookKeySetters() {
    const evpHooks = ["SSL_use_PrivateKey", "SSL_CTX_use_PrivateKey"];
    for (const n of evpHooks) {
        const a = sym(n);
        if (!a) continue;
        Interceptor.attach(a, {
            onEnter(args) {
                send({ tag: "info", msg: n + " ssl_or_ctx=" + args[0] + " pkey=" + args[1] });
                dumpEvpKey(args[1], n);
            },
        });
    }
    const rsaHooks = ["SSL_use_RSAPrivateKey", "SSL_CTX_use_RSAPrivateKey"];
    for (const n of rsaHooks) {
        const a = sym(n);
        if (!a) continue;
        Interceptor.attach(a, {
            onEnter(args) {
                send({ tag: "info", msg: n + " ssl_or_ctx=" + args[0] + " rsa=" + args[1] });
                dumpRsaKeyDirect(args[1], n);
            },
        });
    }
    // ASN1-form loaders: 4th arg is DER pointer, 3rd is len (varies by func).
    // SSL_CTX_use_PrivateKey_ASN1(int type, SSL_CTX*, const unsigned char *d, long len)
    const a1 = sym("SSL_CTX_use_PrivateKey_ASN1");
    if (a1) Interceptor.attach(a1, {
        onEnter(args) {
            const len = args[3].toInt32();
            if (len > 0 && len < 8192) {
                send({ tag: "evp_priv_der", source: "SSL_CTX_use_PrivateKey_ASN1", len: len },
                      args[2].readByteArray(len));
            }
        },
    });
    // SSL_CTX_use_RSAPrivateKey_ASN1(SSL_CTX*, const unsigned char *d, long len)
    const a2 = sym("SSL_CTX_use_RSAPrivateKey_ASN1");
    if (a2) Interceptor.attach(a2, {
        onEnter(args) {
            const len = args[2].toInt32();
            if (len > 0 && len < 8192) {
                send({ tag: "rsa_priv_der", source: "SSL_CTX_use_RSAPrivateKey_ASN1", len: len },
                      args[1].readByteArray(len));
            }
        },
    });
}

// ---------- Cert-chain capture ----------

function hookCertSetters() {
    // SSL_CTX_use_certificate(SSL_CTX*, X509*); we can't easily DER-encode X509 here
    // without i2d_X509 — log call only to confirm the flow.
    for (const n of ["SSL_CTX_use_certificate", "SSL_use_certificate",
                     "SSL_CTX_use_certificate_chain_file", "SSL_CTX_add_extra_chain_cert"]) {
        const a = sym(n);
        if (a) Interceptor.attach(a, {
            onEnter(args) { send({ tag: "info", msg: n + " arg0=" + args[0] + " arg1=" + args[1] }); }
        });
    }
}

// ---------- Live RSA key extraction (runs on every signing op) ----------

// Dedup by serialized DER content (not by pointer) — different signing paths
// can reuse the same EVP_PKEY pointer, and conversely the same identity key
// can show up at different addresses across reloads.
const seenDerHashes = new Set();

function shortHash(bytes) {
    // Cheap 32-bit FNV-1a over first 128 bytes (covers the modulus head).
    let h = 0x811c9dc5;
    const dv = new DataView(bytes);
    const lim = Math.min(bytes.byteLength, 128);
    for (let i = 0; i < lim; i++) {
        h ^= dv.getUint8(i);
        h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h.toString(16);
}

function dumpRsaIfNew(rsa, source) {
    if (rsa.isNull() || !i2d_RSAPrivateKey) return;
    try {
        const len = i2d_RSAPrivateKey(rsa, ptr(0));
        if (len <= 0 || len >= 8192) return;
        const out = Memory.alloc(len);
        const slot = Memory.alloc(Process.pointerSize);
        slot.writePointer(out);
        i2d_RSAPrivateKey(rsa, slot);
        const bytes = out.readByteArray(len);
        const h = shortHash(bytes);
        if (seenDerHashes.has(h)) return;
        seenDerHashes.add(h);
        send({ tag: "rsa_priv_der", source: source, len: len, hash: h }, bytes);
    } catch (e) {
        send({ tag: "err", msg: "dumpRsaIfNew: " + e });
    }
}

function hookRsaSign() {
    // int RSA_sign(int hash_nid, const uint8_t *in, unsigned in_len,
    //              uint8_t *out, unsigned *out_len, RSA *rsa)
    const a = sym("RSA_sign");
    if (a) {
        Interceptor.attach(a, {
            onEnter(args) { dumpRsaIfNew(args[5], "RSA_sign"); }
        });
    }

    // int RSA_sign_pss_mgf1(RSA *rsa, size_t *out_len, uint8_t *out, size_t max_out,
    //                      const uint8_t *in, size_t in_len, const EVP_MD *md,
    //                      const EVP_MD *mgf1_md, int salt_len)
    const apss = sym("RSA_sign_pss_mgf1");
    if (apss) {
        Interceptor.attach(apss, {
            onEnter(args) { dumpRsaIfNew(args[0], "RSA_sign_pss_mgf1"); }
        });
    }

    // int RSA_private_encrypt(size_t flen, const uint8_t *from, uint8_t *to,
    //                         RSA *rsa, int padding)
    const apriv = sym("RSA_private_encrypt");
    if (apriv) {
        Interceptor.attach(apriv, {
            onEnter(args) { dumpRsaIfNew(args[3], "RSA_private_encrypt"); }
        });
    }

    // EVP_PKEY_sign path — get to the RSA via EVP_PKEY_CTX_get0_pkey
    const evpSign = sym("EVP_PKEY_sign");
    const ctxGetPkey = Module.findExportByName(LIB, "EVP_PKEY_CTX_get0_pkey");
    if (evpSign && ctxGetPkey && EVP_PKEY_get0_RSA) {
        const getPkey = new NativeFunction(ctxGetPkey, "pointer", ["pointer"]);
        Interceptor.attach(evpSign, {
            onEnter(args) {
                try {
                    const pkey = getPkey(args[0]);
                    if (pkey.isNull()) return;
                    const rsa = EVP_PKEY_get0_RSA(pkey);
                    dumpRsaIfNew(rsa, "EVP_PKEY_sign");
                } catch (e) {
                    send({ tag: "err", msg: "evp_sign hook: " + e });
                }
            },
        });
    }
}

// ---------- Bootstrap ----------

function bootstrap() {
    setupKeyHelpers();
    hookSSLRead();
    hookSSLWrite();
    hookKeySetters();
    hookCertSetters();
    hookRsaSign();
    send({ tag: "ready", lib: LIB, base: ensureModule().base.toString(),
           size: ensureModule().size });
}

// Wait until libAirReceiver.so is loaded (in case we attach during early startup).
function whenLoaded(cb) {
    if (Process.findModuleByName(LIB)) { cb(); return; }
    const dlopenHooks = ["android_dlopen_ext", "dlopen"];
    for (const fn of dlopenHooks) {
        const a = Module.findExportByName(null, fn);
        if (!a) continue;
        Interceptor.attach(a, {
            onEnter(args) { this.path = args[0].readCString(); },
            onLeave(retval) {
                if (this.path && this.path.indexOf(LIB) !== -1) {
                    setTimeout(cb, 0);
                }
            },
        });
    }
}

whenLoaded(bootstrap);
