import hashlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from nkosei.constants import BUFFER_SIZE, TOOLCHAIN, TOOLCHAIN_VERSION


class KoseiError(Exception):
    """A failure that should be shown to the user as a short message, not a traceback."""


class _State:
    verbose = False
    log: Path | None = None


state = _State()


def info(msg: str) -> None:
    print(f"[*] {msg}", flush=True)


def warn(msg: str) -> None:
    print(f"[!] {msg}", file=sys.stderr, flush=True)


def set_log(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("nkosei build log\n", encoding="utf-8")
    state.log = path


def _log(argv, code, out) -> None:
    if state.log:
        with state.log.open("a", encoding="utf-8") as f:
            f.write(f"\n$ {shlex.join(argv)}\n[exit {code}]\n{out}\n")


def need_tool(name: str, hint: str) -> str:
    path = shutil.which(name)
    if not path:
        raise KoseiError(f"'{name}' not found in PATH ({hint})")
    return path


def run(cmd, what: str, env=None, strip: str = "", tail: int = 60):
    """Run a command, log it, and raise KoseiError with trimmed output on failure."""
    argv = [str(c) for c in cmd]
    if state.verbose:
        print("$ " + shlex.join(argv), flush=True)
    try:
        res = subprocess.run(argv, capture_output=True, text=True, errors="replace", env=env)
    except OSError as e:
        raise KoseiError(f"{what}: cannot run '{argv[0]}': {e}") from None
    out = "\n".join(s for s in (res.stdout.strip(), res.stderr.strip()) if s)
    if strip:
        out = out.replace(strip, "")
    _log(argv, res.returncode, out)
    if state.verbose and out:
        print(out)
    if res.returncode != 0:
        lines = out.splitlines()
        if not state.verbose and len(lines) > tail:
            lines = lines[:tail] + [f"... {len(lines) - tail} more lines (see build/build.log, or use -v)"]
        detail = "\n" + "\n".join(lines) if lines else f" (exit {res.returncode})"
        raise KoseiError(f"{what} failed{detail}")
    return res


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(BUFFER_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def toolchain_signature() -> str:
    """Cheap fingerprint of the toolchain so replacing a tool invalidates cached stages."""
    parts = [TOOLCHAIN_VERSION]
    for name in ("android.jar", "android.classes.jar", "ecj.jar", "d8.dex", "lambda-stubs.jar"):
        p = TOOLCHAIN / name
        parts.append(f"{name}:{p.stat().st_size}" if p.exists() else f"{name}:-")
    return "|".join(parts)


def fingerprint(root: Path, files=(), extra: str = "", stat_files=()) -> str:
    """Hash of content (files) + size/mtime (stat_files, for big immutable jars) + extra params."""
    h = hashlib.sha256()
    h.update(extra.encode())
    h.update(toolchain_signature().encode())
    for f in sorted({Path(x) for x in files}, key=str):
        if not f.is_file():
            continue
        try:
            rel = f.relative_to(root).as_posix()
        except ValueError:
            rel = f.name
        h.update(f"{rel}\0{sha256_file(f)}\0".encode())
    for f in sorted({Path(x) for x in stat_files}, key=str):
        if f.is_file():
            st = f.stat()
            h.update(f"{f.name}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
    return h.hexdigest()
