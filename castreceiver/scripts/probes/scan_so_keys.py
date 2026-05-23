"""Probe libAirReceiver.so for BoringSSL/RSA symbols relevant to TLS hooking.

Walks the ELF dynamic symbol table directly (no external deps) and prints
file offsets of every requested name. Used to confirm which marshal/getter
functions can be safely hooked from Frida.
"""
import pathlib
import struct
import sys

SO = pathlib.Path(__file__).resolve().parents[2] / "src" / "native" / "libAirReceiver.so"


def main() -> int:
    data = SO.read_bytes()
    assert data[:4] == b"\x7fELF" and data[4] == 1, "expected ARM32 ELF"

    def u16(o): return struct.unpack_from("<H", data, o)[0]
    def u32(o): return struct.unpack_from("<I", data, o)[0]

    e_shoff = u32(0x20)
    e_shentsize = u16(0x2E)
    e_shnum = u16(0x30)
    e_shstrndx = u16(0x32)

    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sections.append((u32(off), u32(off + 0x10), u32(off + 0x14)))

    shstr_off = sections[e_shstrndx][1]

    def name_at(o):
        end = data.index(b"\x00", o)
        return data[o:end].decode("ascii", "replace")

    dynsym = next(s for s in sections if name_at(shstr_off + s[0]) == ".dynsym")
    dynstr = next(s for s in sections if name_at(shstr_off + s[0]) == ".dynstr")
    sym_off, sym_size = dynsym[1], dynsym[2]
    str_off = dynstr[1]

    targets = [
        "EVP_marshal_private_key", "EVP_marshal_public_key",
        "EVP_PKEY_get0_RSA", "EVP_PKEY_get1_RSA",
        "RSA_get0_d", "RSA_get0_e", "RSA_get0_n",
        "RSA_get0_p", "RSA_get0_q",
        "BN_bn2bin", "BN_num_bytes",
        "PEM_write_RSAPrivateKey", "PEM_write_bio_RSAPrivateKey",
        "i2d_PrivateKey", "i2d_RSAPrivateKey",
        "EVP_PKEY_get_raw_private_key",
        "CBB_init", "CBB_finish", "CBB_cleanup", "CBB_len", "CBB_data",
    ]
    found = {}
    for i in range(sym_size // 16):
        o = sym_off + i * 16
        nm = name_at(str_off + u32(o))
        if nm in targets:
            found[nm] = u32(o + 4)
    for t in targets:
        v = found.get(t)
        print(f"{t}: " + (f"0x{v:08x}" if v else "MISSING"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
