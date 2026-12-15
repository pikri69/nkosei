import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from .constants import BUFFER_SIZE, DEPENDENCIES, OPTIONAL_DEPENDENCIES, RELEASE_URL, TOOLCHAIN
from .util import sha256_file, warn

READONLY_FILES = ("ecj.jar", "d8.dex")

LAMBDA_STUBS = {
    "java/lang/invoke/LambdaMetafactory.java": """\
package java.lang.invoke;

public class LambdaMetafactory {
    public static final int FLAG_SERIALIZABLE = 1;
    public static final int FLAG_MARKERS = 2;
    public static final int FLAG_BRIDGES = 4;

    public static CallSite metafactory(
        MethodHandles.Lookup caller,
        String invokedName,
        MethodType invokedType,
        MethodType samMethodType,
        MethodHandle implMethod,
        MethodType instantiatedMethodType
    ) throws LambdaConversionException {
        return null;
    }

    public static CallSite altMetafactory(
        MethodHandles.Lookup caller,
        String invokedName,
        MethodType invokedType,
        Object... args
    ) throws LambdaConversionException {
        return null;
    }
}
""",
    "java/lang/invoke/SerializedLambda.java": """\
package java.lang.invoke;

import java.io.Serializable;

public final class SerializedLambda implements Serializable {
    private static final long serialVersionUID = 8025925345765570181L;

    public SerializedLambda(
        Class<?> capturingClass,
        String functionalInterfaceClass,
        String functionalInterfaceMethodName,
        String functionalInterfaceMethodSignature,
        int implMethodKind,
        String implClass,
        String implMethodName,
        String implMethodSignature,
        String instantiatedMethodType,
        Object[] capturedArgs
    ) {}

    public String getCapturingClass() { return null; }
    public String getFunctionalInterfaceClass() { return null; }
    public String getFunctionalInterfaceMethodName() { return null; }
    public String getFunctionalInterfaceMethodSignature() { return null; }
    public String getImplClass() { return null; }
    public String getImplMethodName() { return null; }
    public String getImplMethodSignature() { return null; }
    public int getImplMethodKind() { return 0; }
    public final String getInstantiatedMethodType() { return null; }
    public int getCapturedArgCount() { return 0; }
    public Object getCapturedArg(int i) { return null; }
}
""",
    "java/lang/invoke/StringConcatException.java": """\
package java.lang.invoke;

public class StringConcatException extends Exception {
    private static final long serialVersionUID = 292L + 9L;

    public StringConcatException(String msg) {
        super(msg);
    }

    public StringConcatException(String msg, Throwable cause) {
        super(msg, cause);
    }
}
""",
    "java/lang/invoke/StringConcatFactory.java": """\
package java.lang.invoke;

public final class StringConcatFactory {
    private StringConcatFactory() {}

    public static CallSite makeConcat(
        MethodHandles.Lookup lookup,
        String name,
        MethodType concatType
    ) throws StringConcatException {
        return null;
    }

    public static CallSite makeConcatWithConstants(
        MethodHandles.Lookup lookup,
        String name,
        MethodType concatType,
        String recipe,
        Object... constants
    ) throws StringConcatException {
        return null;
    }
}
""",
}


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


def _ensure_readonly(names=READONLY_FILES) -> None:
    """Android 14+ aborts dalvikvm if loaded .jar/.dex files are writable."""
    for name in names:
        p = TOOLCHAIN / name
        if p.is_file():
            p.chmod(0o444)


def _fetch_one(name: str, checksums: dict, required: bool) -> bool:
    expected = checksums.get(name)
    if not expected:
        if required:
            print(f"[-] checksum for {name} unavailable")
        return False
    tmp = TOOLCHAIN / f".{name}.tmp"
    if not download_file(f"{RELEASE_URL}/{name}", tmp):
        if not required:
            warn(f"optional file {name} not downloaded")
        return False
    if sha256_file(tmp) != expected:
        print(f"[-] checksum mismatch for {name}")
        tmp.unlink(missing_ok=True)
        return False
    dest = TOOLCHAIN / name
    tmp.replace(dest)
    if name in READONLY_FILES:
        dest.chmod(0o444)
    return True


def _fetch_files(names: list, checksums: dict, required: bool) -> bool:
    for name in names:
        ok = _fetch_one(name, checksums, required)
        if required and not ok:
            return False
    return True


def _build_lambda_stubs() -> bool:
    """Compile java.lang.invoke stubs into lambda-stubs.jar using toolchain ecj."""
    from .dalvikvm import ECJ_MAIN, _vm_cmd

    ecj = TOOLCHAIN / "ecj.jar"
    android_jar = TOOLCHAIN / "android.classes.jar"
    if not ecj.is_file() or not android_jar.is_file():
        warn("cannot generate lambda-stubs.jar: missing ecj.jar or android.classes.jar")
        return False
    _ensure_readonly(["ecj.jar"])
    print("[*] generating lambda-stubs.jar")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        src_dir = root / "src"
        out = root / "classes"
        out.mkdir()
        sources = []
        for rel, code in LAMBDA_STUBS.items():
            f = src_dir / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(code, encoding="utf-8")
            sources.append(str(f))
        res = subprocess.run(
            [*_vm_cmd(ecj, ECJ_MAIN), "-proc:none", "-nowarn", "-source", "1.8", "-target", "1.8",
             "-cp", str(android_jar), "-d", str(out), *sources],
            capture_output=True, text=True, errors="replace",
        )
        classes = sorted(out.rglob("*.class"))
        if res.returncode != 0 or not classes:
            detail = "\n".join(s for s in (res.stdout.strip(), res.stderr.strip()) if s)
            warn(f"failed to generate lambda-stubs.jar (exit {res.returncode})" + (f": {detail}" if detail else ""))
            return False
        tmp = TOOLCHAIN / ".lambda-stubs.jar.tmp"
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for cls in classes:
                zi = zipfile.ZipInfo(cls.relative_to(out).as_posix(), (1980, 1, 1, 0, 0, 0))
                zi.compress_type = zipfile.ZIP_DEFLATED
                z.writestr(zi, cls.read_bytes())
        tmp.replace(TOOLCHAIN / "lambda-stubs.jar")
    return True


def setup_toolchain(force: bool = False) -> bool:
    missing_req = list(DEPENDENCIES) if force else [n for n in DEPENDENCIES if not (TOOLCHAIN / n).exists()]
    missing_opt = list(OPTIONAL_DEPENDENCIES) if force else [n for n in OPTIONAL_DEPENDENCIES if not (TOOLCHAIN / n).exists()]
    _ensure_readonly()
    if not missing_req and not missing_opt:
        print(f"[*] toolchain already installed in {TOOLCHAIN}")
        return True

    checksums = fetch_checksums()
    if missing_req and not checksums:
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
        _ensure_readonly()
        missing_opt = [n for n in OPTIONAL_DEPENDENCIES if not (TOOLCHAIN / n).exists()]
    elif missing_req and not _fetch_files(missing_req, checksums, required=True):
        return False

    for name in missing_opt:
        if _fetch_one(name, checksums, required=False):
            continue
        if name == "lambda-stubs.jar":
            _build_lambda_stubs()
        elif name not in checksums:
            warn(f"checksum for {name} unavailable")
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
