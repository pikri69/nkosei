import os
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent
# templates live inside the package (so they ship with wheels); fall back to the old layout
TEMPLATES = PKG_DIR / "templates" if (PKG_DIR / "templates").is_dir() else PKG_DIR.parent / "templates"

HOME = Path(os.environ.get("NKOSEI_HOME", Path.home() / ".nkosei"))
TOOLCHAIN = HOME / "toolchain"
CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "nkosei"
USER_TEMPLATES = HOME / "templates"

TOOLCHAIN_VERSION = "v0.1.0"
RELEASE_URL = os.environ.get(
    "NKOSEI_TOOLCHAIN_URL",
    f"https://github.com/pikri69/nkosei-toolchain/releases/download/{TOOLCHAIN_VERSION}",
)

# needed for every build
DEPENDENCIES = [
    "android.jar",
    "android.classes.jar",
    "ecj.jar",
    "d8.dex",
    "debug.pk8",
    "debug.x509.pem",
]
# nice to have: lambda-stubs.jar lets ecj compile lambdas against android.jar
OPTIONAL_DEPENDENCIES = ["lambda-stubs.jar"]

DALVIK_VM_CANDIDATES = ["/system/bin/dalvikvm", "/apex/com.android.art/bin/dalvikvm"]

DEFAULT_MIN_SDK = 24
DEFAULT_TARGET_SDK = 34

BUFFER_SIZE = 64 * 1024
