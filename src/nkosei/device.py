import shutil
import subprocess
from pathlib import Path

from nkosei.project import Project
from nkosei.util import KoseiError, info, warn


def install_and_launch(project: Project, apk: Path) -> None:
    installed = False
    if shutil.which("pm"):
        info("installing with pm")
        res = subprocess.run(["pm", "install", "-r", str(apk)], capture_output=True, text=True)
        installed = res.returncode == 0 and "Success" in res.stdout
        if not installed:
            warn((res.stdout + res.stderr).strip() or "pm install failed")
    if not installed:
        if not shutil.which("termux-open"):
            raise KoseiError("cannot install: no permission for 'pm' and 'termux-open' not found (pkg install termux-tools)")
        download_dir = Path("/sdcard/Download")
        try:
            if download_dir.is_dir():
                target = download_dir / ".nkosei_tmp.apk"
                shutil.copyfile(apk, target)
                apk = target
            else:
                warn(f"{download_dir} not accessible; opening original APK path (run 'termux-setup-storage' if needed)")
        except OSError as e:
            warn(f"cannot copy APK to {download_dir} (run 'termux-setup-storage' if needed): {e}")
        info("opening the system installer (tap Install)")
        subprocess.run(["termux-open", "--content-type", "application/vnd.android.package-archive", str(apk)])
        return

    activity = project.launcher_activity()
    if activity and shutil.which("am"):
        info(f"launching {activity}")
        subprocess.run(["am", "start", "-n", f"{project.package_name}/{activity}"], capture_output=True)
