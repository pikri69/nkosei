import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

from .constants import BUFFER_SIZE, DEPENDENCIES, OPTIONAL_DEPENDENCIES, RELEASE_URL, TOOLCHAIN
from .util import sha256_file, warn


def download_file(url: str, destination: Path) -> bool:
    tmp = destination.with_name(destination.name + ".part")
    try:
        with urllib.request.urlopen(url, timeout=30) as resp, tmp.open("wb") as out:
            total = int(resp.headers.get("Content-Length", 0))
            done = 0
            while chunk := resp.read(BUFFER_SIZE):
                out.write(chunk)
                done += len(chunk)
                if total > 0:
                    print(f"\r[*] downloading {destination.name}: {int(done * 100 / total)}%", end="", flush=True)
            print()
        tmp.replace(destination)
        return True
    except Exception as e:
        print(f"\n[-] download failed: {e}")
        tmp.unlink(missing_ok=True)
        return False


def fetch_checksums() -> dict:
    try:
        with urllib.request.urlopen(f"{RELEASE_URL}/checksums.sha256", timeout=30) as resp:
            content = resp.read().decode("utf-8")
    except Exception as e:
        print(f"[-] failed to fetch checksums: {e}")
        return {}
    checksums = {}
    for line in content.splitlines():
        parts = line.strip().split(maxsplit=1)
        if len(parts) == 2:
            checksums[Path(parts[1].strip().lstrip("*")).name] = parts[0]
    return checksums


def safe_extract(tar: tarfile.TarFile, target_dir: Path) -> bool:
    base = target_dir.resolve()
    for member in tar.getmembers():
        dest = (base / member.name).resolve()
        if base not in dest.parents and dest != base:
            return False
    if hasattr(tarfile, "data_filter"):
        tar.extractall(base, filter="data")
    else:
        tar.extractall(base)
    return True


def _fetch_files(names: list, checksums: dict, required: bool) -> bool:
    for name in names:
        expected = checksums.get(name)
        if not expected:
            (print if required else warn)(f"[-] checksum for {name} unavailable")
            if required:
                return False
            continue
        tmp = TOOLCHAIN / f".{name}.tmp"
        if not download_file(f"{RELEASE_URL}/{name}", tmp):
            if required:
                return False
            warn(f"optional file {name} not downloaded")
            continue
        if sha256_file(tmp) != expected:
            print(f"[-] checksum mismatch for {name}")
            tmp.unlink(missing_ok=True)
            if required:
                return False
            continue
        tmp.replace(TOOLCHAIN / name)
    return True


def setup_toolchain(force: bool = False) -> bool:
    missing_req = list(DEPENDENCIES) if force else [n for n in DEPENDENCIES if not (TOOLCHAIN / n).exists()]
    missing_opt = list(OPTIONAL_DEPENDENCIES) if force else [n for n in OPTIONAL_DEPENDENCIES if not (TOOLCHAIN / n).exists()]
    if not missing_req and not missing_opt:
        print(f"[*] toolchain already installed in {TOOLCHAIN}")
        return True

    checksums = fetch_checksums()
    if not checksums:
        return False
    TOOLCHAIN.mkdir(parents=True, exist_ok=True)

    if force or len(missing_req) == len(DEPENDENCIES):
        expected = checksums.get("toolchain.tar.gz")
        if not expected:
            print("[-] checksum for toolchain.tar.gz unavailable")
            return False
        with tempfile.TemporaryDirectory() as tmp:
            archive, extract_dir = Path(tmp) / "toolchain.tar.gz", Path(tmp) / "extracted"
            extract_dir.mkdir()
            if not download_file(f"{RELEASE_URL}/toolchain.tar.gz", archive):
                return False
            if sha256_file(archive) != expected:
                print("[-] checksum mismatch for toolchain.tar.gz")
                return False
            print("[*] extracting toolchain")
            with tarfile.open(archive, "r:gz") as tar:
                if not safe_extract(tar, extract_dir):
                    print("[-] unsafe archive paths detected")
                    return False
            if not all((extract_dir / n).exists() for n in DEPENDENCIES):
                print("[-] toolchain bundle missing required files")
                return False
            for item in extract_dir.iterdir():
                dest = TOOLCHAIN / item.name
                if dest.is_dir():
                    shutil.rmtree(dest, ignore_errors=True)
                shutil.move(str(item), str(dest))
        missing_opt = [n for n in OPTIONAL_DEPENDENCIES if not (TOOLCHAIN / n).exists()]
    elif not _fetch_files(missing_req, checksums, required=True):
        return False

    _fetch_files(missing_opt, checksums, required=False)
    print(f"[*] toolchain ready in {TOOLCHAIN}")
    return True


def ensure_dependencies() -> bool:
    missing = [n for n in DEPENDENCIES if not (TOOLCHAIN / n).exists()]
    if not missing:
        return True
    print(f"[*] missing toolchain in {TOOLCHAIN}: {', '.join(missing)}")
    print("[*] run 'nkosei setup' to install the toolchain")
    return False


def doctor() -> bool:
    from .dalvikvm import find_vm
    from .util import KoseiError

    ok = True

    def line(good: bool, text: str, required: bool = True) -> None:
        nonlocal ok
        mark = "ok" if good else ("MISSING" if required else "optional")
        print(f"  [{mark:>8}] {text}")
        if required and not good:
            ok = False

    print("nkosei doctor")
    line(sys.version_info >= (3, 11), f"python {sys.version.split()[0]} (needs 3.11+ for nkosei.toml)")
    line(bool(shutil.which("aapt2")), "aapt2          (pkg install aapt2)")
    try:
        line(True, f"dalvikvm       {find_vm()}")
    except KoseiError:
        line(False, "dalvikvm       (must run on Android)")
    for name in DEPENDENCIES:
        line((TOOLCHAIN / name).exists(), f"toolchain/{name}")
    for name in OPTIONAL_DEPENDENCIES:
        line((TOOLCHAIN / name).exists(), f"toolchain/{name}", required=False)
    line(bool(shutil.which("openssl")), "openssl        (only for encrypted signing keys)", required=False)
    line(bool(shutil.which("termux-open")), "termux-open    (only for `nkosei run` fallback)", required=False)
    print("all good" if ok else "problems found - see MISSING above")
    return ok
