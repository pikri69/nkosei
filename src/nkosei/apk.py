"""Assemble the final APK in one pass: add dex + native libs, align, sign (v1+v2).

Replaces the old zipfile-append + zipalign steps, so `zipalign` is no longer needed and
.so files are aligned to 16 KiB (required for Android 15+ 16 KB page-size devices).
"""
import hashlib
import re
import struct
import zipfile
from pathlib import Path

from nkosei import signing
from nkosei.constants import TOOLCHAIN
from nkosei.deps import Deps
from nkosei.project import Project
from nkosei.util import KoseiError, info

STORED, DEFLATED = zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


class _AlignedZip:
    def __init__(self, path: Path):
        self.z = zipfile.ZipFile(path, "w")
        self.digests: list = []          # (name, sha256) for the v1 signature

    def add(self, name: str, data: bytes, compress: bool, align: int = 0, sign: bool = True) -> None:
        zi = zipfile.ZipInfo(name, FIXED_TIME)
        zi.external_attr = 0o644 << 16
        zi.compress_type = DEFLATED if compress else STORED
        align = align or 4                      # zipalign semantics: every stored entry is 4-byte aligned
        if not compress:
            pad = -(self.z.fp.tell() + 30 + len(name.encode("utf-8"))) % align
            if 0 < pad < 4:                  # an extra field needs at least 4 bytes
                pad += align
            if pad:
                zi.extra = struct.pack("<HH", 0xD935, pad - 4) + b"\x00" * (pad - 4)
        self.z.writestr(zi, data)
        if sign:
            self.digests.append((name, hashlib.sha256(data).digest()))

    def close(self) -> None:
        self.z.close()


def _dex_num(p: Path) -> int:
    return int(re.sub(r"\D", "", p.stem) or 1)


def _dex_files(project: Project, deps: Deps) -> list:
    """App dex files first (so launcher classes stay in classes.dex), then pre-dexed libraries."""
    return [*sorted(project.bin.glob("classes*.dex"), key=_dex_num), *deps.extra_dex]


def _native_libs(project: Project, deps: Deps) -> dict:
    libs: dict = {}
    for root in [*(a.jni for a in deps.aars), project.native_libs]:   # project overrides libraries
        if root.is_dir():
            for so in sorted(root.rglob("*.so")):
                libs[f"lib/{so.relative_to(root).as_posix()}"] = so
    return libs


def make_signer(project: Project) -> signing.Signer:
    cfg = project.config.get("signing", {})
    env_name = cfg.get("key_pass_env", "NKOSEI_KEY_PASS")
    if project.release:
        if not (cfg.get("key") and cfg.get("cert")):
            raise KoseiError("--release needs [signing] key = ... and cert = ... in nkosei.toml (see README)")
        key, cert = (Path(cfg[k]).expanduser() for k in ("key", "cert"))
        key, cert = (p if p.is_absolute() else project.path / p for p in (key, cert))
        return signing.Signer(key, cert, env_name, cfg.get("key_pass"))
    return signing.Signer(TOOLCHAIN / "debug.pk8", TOOLCHAIN / "debug.x509.pem", env_name)


def assemble(project: Project, deps: Deps) -> Path:
    dex_files = _dex_files(project, deps)
    if not dex_files:
        raise KoseiError("no classes.dex to package")
    signer = make_signer(project)

    info("packaging apk")
    out = _AlignedZip(project.aligned_apk)
    try:
        with zipfile.ZipFile(project.apk) as src:
            for item in src.infolist():
                if item.is_dir() or item.filename.startswith("META-INF/"):
                    continue
                if item.filename == "resources.arsc":      # must be stored + 4-byte aligned (targetSdk 30+)
                    out.add(item.filename, src.read(item), compress=False, align=4)
                else:
                    out.add(item.filename, src.read(item), compress=item.compress_type != STORED)
        for index, dex in enumerate(dex_files, 1):
            out.add("classes.dex" if index == 1 else f"classes{index}.dex", dex.read_bytes(), compress=True)
        for arcname, so in _native_libs(project, deps).items():
            out.add(arcname, so.read_bytes(), compress=False, align=16384)

        info("signing apk")
        manifest, sf, rsa = signing.sign_v1(signer, out.digests)
        out.add("META-INF/MANIFEST.MF", manifest, compress=True, sign=False)
        out.add("META-INF/CERT.SF", sf, compress=True, sign=False)
        out.add("META-INF/CERT.RSA", rsa, compress=True, sign=False)
    finally:
        out.close()

    project.signed_apk.write_bytes(signing.add_v2(signer, project.aligned_apk.read_bytes()))
    return project.signed_apk
