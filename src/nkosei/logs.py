"""`nkosei logcat`: show only the log lines of your app (crashes included).

Android only lets an app read other apps' logs through adb, so this uses `adb` when a device is
connected (Termux: `pkg install android-tools`, then wireless debugging: `adb pair` + `adb connect`),
and falls back to the local `logcat`, which on a non-rooted phone shows little besides Termux itself.
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

from nkosei.project import Project
from nkosei.util import KoseiError, info, warn

LINE = re.compile(r"^\S+\s+\S+\s+(\d+)\s+\d+\s+([VDIWEF])\s+(.*?)\s*:\s?(.*)$")
COLORS = {"V": "37", "D": "36", "I": "32", "W": "33", "E": "31", "F": "35"}


def adb_device_ready() -> bool:
    adb = shutil.which("adb")
    if not adb:
        return False
    out = subprocess.run([adb, "devices"], capture_output=True, text=True).stdout.splitlines()[1:]
    return any(line.strip().endswith("device") for line in out)


class Filter:
    def __init__(self, package: str, show_all: bool = False, pid: int | None = None):
        self.package, self.show_all, self.pid = package, show_all, pid
        self._start = re.compile(rf"Start proc (\d+):{re.escape(package)}[/ ]")
        self._died = re.compile(rf"Process {re.escape(package)} \(pid (\d+)\) has died")

    def keep(self, line: str) -> bool:
        m = LINE.match(line)
        if not m:
            return self.show_all
        pid, _level, tag, msg = int(m.group(1)), m.group(2), m.group(3), m.group(4)
        started = self._start.search(line)
        if started:
            self.pid = int(started.group(1))
            return True
        died = self._died.search(line)
        if died:
            self.pid = None
            return True
        if self.show_all:
            return True
        if self.pid is not None:
            return pid == self.pid
        return self.package in line or tag == "AndroidRuntime"


def _color(line: str, enabled: bool) -> str:
    if not enabled:
        return line
    m = LINE.match(line)
    return f"\x1b[{COLORS[m.group(2)]}m{line}\x1b[0m" if m else line


def stream(project_dir: Path, clear: bool = False, show_all: bool = False) -> None:
    project = Project(project_dir)
    use_adb = adb_device_ready()
    prefix = ["adb"] if use_adb else []
    logcat = shutil.which("adb" if use_adb else "logcat")
    if not logcat:
        raise KoseiError("neither a connected adb device nor a local 'logcat' was found "
                         "(pkg install android-tools, then enable wireless debugging)")
    base = ["adb", "logcat"] if use_adb else ["logcat"]
    if clear:
        subprocess.run([*base, "-c"])
        info("log buffer cleared")
    if not use_adb:
        warn("no adb device connected: only logs readable by Termux are available "
             "(see 'nkosei logcat' notes in the README to use wireless debugging)")

    pid = None
    pid_cmd = [*prefix, *(["shell"] if use_adb else []), "pidof", "-s", project.package_name]
    res = subprocess.run(pid_cmd, capture_output=True, text=True)
    if res.returncode == 0 and res.stdout.strip().isdigit():
        pid = int(res.stdout.strip())
    flt = Filter(project.package_name, show_all, pid)
    info(f"logcat for {project.package_name}" + (f" (pid {pid})" if pid else " (waiting for the app to start)") + " - Ctrl+C to stop")

    colored = sys.stdout.isatty()
    proc = subprocess.Popen([*base, "-v", "threadtime"], stdout=subprocess.PIPE, text=True, errors="replace")
    try:
        for line in proc.stdout:
            line = line.rstrip("\n")
            if flt.keep(line):
                print(_color(line, colored), flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        proc.terminate()
