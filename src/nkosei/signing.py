"""Pure-Python APK signing (RSA, SHA-256): v1 (JAR) + v2 (APK Signature Scheme). No Java needed.

Encrypted PKCS#8 keys are decrypted with the `openssl` binary if it is installed
(pkg install openssl-tool); the password comes from an env var or an interactive prompt.
"""
import base64
import getpass
import hashlib
import os
import shutil
import struct
import subprocess
import sys

from nkosei.util import KoseiError

# ---- DER helpers -----------------------------------------------------------
OID_SHA256 = bytes.fromhex("0609608648016503040201")
OID_RSA = bytes.fromhex("06092a864886f70d010101")
OID_DATA = bytes.fromhex("06092a864886f70d010701")
OID_SIGNED_DATA = bytes.fromhex("06092a864886f70d010702")
DIGEST_INFO_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")


def _read(buf: bytes, pos: int = 0):
    """Return (tag, content, next_pos) of the DER element at pos."""
    tag, length = buf[pos], buf[pos + 1]
    pos += 2
    if length & 0x80:
        n = length & 0x7F
        length = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    return tag, buf[pos:pos + length], pos + length


def _len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der(tag: int, body: bytes) -> bytes: return bytes([tag]) + _len(len(body)) + body
def _seq(body: bytes) -> bytes: return _der(0x30, body)
def _set(body: bytes) -> bytes: return _der(0x31, body)
def _ctx(k: int, body: bytes) -> bytes: return _der(0xA0 | k, body)


def _int(v: int) -> bytes:
    raw = v.to_bytes(max(1, (v.bit_length() + 7) // 8), "big")
    return _der(0x02, (b"\x00" + raw) if raw[0] & 0x80 else raw)


def _lp(b: bytes) -> bytes:
    """Length-prefixed (u32 LE) block used by the APK signing block."""
    return struct.pack("<I", len(b)) + b


# ---- key / certificate loading --------------------------------------------
def _parse_rsa_pkcs8(der: bytes):
    _, outer, _ = _read(der)
    tag, _, pos = _read(outer)
    if tag != 0x02:
        raise ValueError("encrypted")
    _, _, pos = _read(outer, pos)              # AlgorithmIdentifier
    _, octets, _ = _read(outer, pos)           # PrivateKey (OCTET STRING)
    _, rsa, _ = _read(octets)                  # RSAPrivateKey
    _, _, p = _read(rsa)                       # version
    _, n, p = _read(rsa, p)
    _, _, p = _read(rsa, p)                    # e
    _, d, _ = _read(rsa, p)
    return int.from_bytes(n.lstrip(b"\0"), "big"), int.from_bytes(d.lstrip(b"\0"), "big")


def _load_key(path, password_env: str, password: str | None = None):
    raw = path.read_bytes()
    if raw.lstrip().startswith(b"-----BEGIN PRIVATE KEY-----"):
        body = raw.decode("ascii", "ignore").split("-----BEGIN PRIVATE KEY-----")[1].split("-----END")[0]
        raw = base64.b64decode("".join(body.split()))
    try:
        return _parse_rsa_pkcs8(raw)
    except (ValueError, IndexError):
        pass
    if raw[:1] != b"\x30":
        raise KoseiError(f"{path.name}: not a PKCS#8 DER key (convert with: openssl pkcs8 -topk8 -nocrypt -outform DER)")
    if not shutil.which("openssl"):
        raise KoseiError(f"{path.name} looks encrypted or non-RSA; install openssl (pkg install openssl-tool) to decrypt it")
    password = os.environ.get(password_env) or password
    if password is None:
        if not sys.stdin.isatty():
            raise KoseiError(f"{path.name} is encrypted: set key_pass in nkosei.local.toml or ${password_env}")
        password = getpass.getpass(f"password for {path.name}: ")
    env = {**os.environ, "NKOSEI_PW": password}
    res = subprocess.run(["openssl", "pkcs8", "-topk8", "-nocrypt", "-inform", "DER", "-outform", "DER", "-passin", "env:NKOSEI_PW"],
                         input=raw, capture_output=True, env=env)
    if res.returncode != 0:
        raise KoseiError(f"cannot decrypt {path.name} (wrong password?)")
    try:
        return _parse_rsa_pkcs8(res.stdout)
    except (ValueError, IndexError):
        raise KoseiError(f"{path.name}: only RSA keys are supported") from None


def _load_cert(path) -> bytes:
    text = path.read_bytes().decode("ascii", "ignore")
    if "-----BEGIN CERTIFICATE-----" not in text:
        raise KoseiError(f"{path.name}: expected a PEM certificate")
    body = text.split("-----BEGIN CERTIFICATE-----", 1)[1].split("-----END CERTIFICATE-----", 1)[0]
    return base64.b64decode("".join(body.split()))


class Signer:
    def __init__(self, key_path, cert_path, password_env: str = "NKOSEI_KEY_PASS", password: str | None = None):
        for p in (key_path, cert_path):
            if not p.is_file():
                raise KoseiError(f"signing file not found: {p}")
        self.n, self.d = _load_key(key_path, password_env, password)
        self.cert = _load_cert(cert_path)
        self.issuer, self.serial, self.spki = self._cert_fields(self.cert)

    @staticmethod
    def _cert_fields(cert: bytes):
        _, cert_seq, _ = _read(cert)
        _, tbs, _ = _read(cert_seq)
        pos = 0
        if tbs[0] == 0xA0:                       # explicit version
            _, _, pos = _read(tbs, pos)
        _, serial, pos = _read(tbs, pos)
        _, _, pos = _read(tbs, pos)              # signature algorithm
        _, issuer, pos = _read(tbs, pos)
        _, _, pos = _read(tbs, pos)              # validity
        _, _, pos = _read(tbs, pos)              # subject
        start = pos
        _, _, pos = _read(tbs, pos)
        return issuer, serial, tbs[start:pos]

    def rsa_sign(self, data: bytes) -> bytes:
        k = (self.n.bit_length() + 7) // 8
        digest_info = DIGEST_INFO_SHA256 + hashlib.sha256(data).digest()
        em = b"\x00\x01" + b"\xff" * (k - len(digest_info) - 3) + b"\x00" + digest_info
        return pow(int.from_bytes(em, "big"), self.d, self.n).to_bytes(k, "big")

    def pkcs7(self, content: bytes) -> bytes:
        """Detached PKCS#7 SignedData (META-INF/CERT.RSA) over `content` (CERT.SF)."""
        sig = self.rsa_sign(content)
        digest_alg = _seq(OID_SHA256 + b"\x05\x00")
        sig_alg = _seq(OID_RSA + b"\x05\x00")
        signer_info = _seq(
            _int(1) + _seq(_seq(self.issuer) + _int(int.from_bytes(self.serial, "big")))
            + digest_alg + sig_alg + _der(0x04, sig)
        )
        signed_data = _seq(
            _int(1) + _set(digest_alg) + _seq(OID_DATA)
            + _ctx(0, self.cert) + _set(signer_info)
        )
        return _seq(OID_SIGNED_DATA + _ctx(0, signed_data))


# ---- v1 (JAR) signature ----------------------------------------------------
def _mf_line(text: str) -> bytes:
    """One manifest header, wrapped at 72 bytes as the JAR spec requires."""
    raw = text.encode("utf-8")
    out, raw = raw[:72], raw[72:]
    while raw:
        out += b"\r\n " + raw[:71]
        raw = raw[71:]
    return out + b"\r\n"


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def sign_v1(signer: Signer, entries: list):
    """entries: [(name, sha256 digest bytes)] -> (MANIFEST.MF, CERT.SF, CERT.RSA) bytes."""
    manifest = _mf_line("Manifest-Version: 1.0") + _mf_line("Created-By: nkosei") + b"\r\n"
    sf_sections = b""
    for name, digest in entries:
        section = _mf_line(f"Name: {name}") + _mf_line(f"SHA-256-Digest: {_b64(digest)}") + b"\r\n"
        manifest += section
        sf_sections += (_mf_line(f"Name: {name}")
                        + _mf_line(f"SHA-256-Digest: {_b64(hashlib.sha256(section).digest())}") + b"\r\n")
    sf = (_mf_line("Signature-Version: 1.0") + _mf_line("Created-By: nkosei")
          + _mf_line("X-Android-APK-Signed: 2")
          + _mf_line(f"SHA-256-Digest-Manifest: {_b64(hashlib.sha256(manifest).digest())}")
          + b"\r\n" + sf_sections)
    return manifest, sf, signer.pkcs7(sf)


# ---- v2 signature ----------------------------------------------------------
V2_BLOCK_ID = 0x7109871A
PADDING_BLOCK_ID = 0x42726577
SIG_RSA_PKCS1_SHA256 = 0x0103
CHUNK = 1024 * 1024


def _chunk_digests(buf: bytes) -> list:
    if not buf:
        return []
    return [hashlib.sha256(b"\xa5" + struct.pack("<I", len(buf[i:i + CHUNK])) + buf[i:i + CHUNK]).digest()
            for i in range(0, len(buf), CHUNK)]


def add_v2(signer: Signer, apk: bytes) -> bytes:
    eocd = -1
    for pos in range(len(apk) - 22, max(-1, len(apk) - 65558), -1):
        if apk[pos:pos + 4] == b"PK\x05\x06" and pos + 22 + struct.unpack_from("<H", apk, pos + 20)[0] == len(apk):
            eocd = pos
            break
    if eocd < 0:
        raise KoseiError("cannot find end of central directory in APK")
    cd_offset = struct.unpack_from("<I", apk, eocd + 16)[0]
    entries, central_dir, eocd_rec = apk[:cd_offset], apk[cd_offset:eocd], apk[eocd:]

    chunks = _chunk_digests(entries) + _chunk_digests(central_dir) + _chunk_digests(eocd_rec)
    top = hashlib.sha256(b"\x5a" + struct.pack("<I", len(chunks)) + b"".join(chunks)).digest()

    signed_data = _lp(_lp(struct.pack("<I", SIG_RSA_PKCS1_SHA256) + _lp(top))) + _lp(_lp(signer.cert)) + _lp(b"")
    signature = signer.rsa_sign(signed_data)
    signer_blk = (_lp(signed_data) + _lp(_lp(struct.pack("<I", SIG_RSA_PKCS1_SHA256) + _lp(signature)))
                  + _lp(signer.spki))
    v2_value = _lp(_lp(signer_blk))
    v2_pair = struct.pack("<QI", 4 + len(v2_value), V2_BLOCK_ID) + v2_value

    total = 4096                                   # pad the whole block to a multiple of 4 KiB
    while 32 + len(v2_pair) + 12 > total:
        total += 4096
    pad = total - 32 - len(v2_pair) - 12
    pairs = v2_pair + struct.pack("<QI", 4 + pad, PADDING_BLOCK_ID) + b"\x00" * pad
    size = len(pairs) + 24
    block = struct.pack("<Q", size) + pairs + struct.pack("<Q", size) + b"APK Sig Block 42"

    new_eocd = bytearray(eocd_rec)
    struct.pack_into("<I", new_eocd, 16, cd_offset + len(block))
    return entries + block + central_dir + bytes(new_eocd)
