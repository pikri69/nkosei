import json
import re
import shutil
from pathlib import Path
from xml.etree import ElementTree

from nkosei import config
from nkosei.constants import CACHE, DEFAULT_MIN_SDK, DEFAULT_TARGET_SDK
from nkosei.util import KoseiError

ANDROID_NS = "{http://schemas.android.com/apk/res/android}"


def _int(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def clean_project(path: Path, cache: bool = False) -> None:
    if cache:
        shutil.rmtree(CACHE / "dex", ignore_errors=True)
        print(f"[*] cleaned dex cache '{CACHE / 'dex'}'")
    build = Path(path).resolve() / "build"
    if build.exists():
        shutil.rmtree(build)
        print(f"[*] cleaned '{build}'")
    else:
        print(f"[*] nothing to clean in '{Path(path).resolve()}'")


class Project:
    def __init__(self, folder: Path, release: bool = False, shrink: bool | None = None):
        self.path = Path(folder).resolve()
        self.release = release
        self.config = config.load(self.path)
        cfg_shrink = bool(config.get(self.config, "build", "shrink", False))
        self.shrink = (cfg_shrink and release) if shrink is None else shrink
        self._init_paths()

        if not self.manifest.is_file():
            raise KoseiError(f"'{self.path}' is not an nkosei project ({self.manifest.relative_to(self.path)} not found)")
        self._read_manifest()
        self._read_app_name()

        self.version_code = _int(config.get(self.config, "app", "version_code", self._manifest_version_code), 1)
        self.version_name = str(config.get(self.config, "app", "version_name", self._manifest_version_name) or "1.0")
        stem = re.sub(r"[^\w.\- ]+", "_", self.app_name).strip() or "app"
        self.apk = self.build / f"{stem}_unsigned.apk"
        self.aligned_apk = self.build / f"{stem}_aligned.apk"
        self.signed_apk = self.path / f"{stem}_v{self.version_name}.apk"

        self._cache = {}

    # ------------------------------------------------------------------ setup
    def _init_paths(self):
        self.build = self.path / "build"
        self.generated = self.build / "generated"
        self.bin = self.build / "bin"
        self.compiled = self.build / "compiled"
        self.merged_dir = self.build / "merged"
        self.proguard_aapt = self.build / "proguard-aapt.txt"
        self.aar_dir = self.build / "aar"
        self._cache_file = self.build / "cache.json"

        main_dir = self.path / "app" / "src" / "main"
        self.manifest = main_dir / "AndroidManifest.xml"
        self.merged_manifest = self.manifest      # replaced by manifests.merge() when AARs bring manifests
        self.res = main_dir / "res"
        self.src = main_dir / "java"
        self.assets = main_dir / "assets"
        self.native_libs = main_dir / "jniLibs"
        self.libs_dir = self.path / "app" / "libs"

    def _read_manifest(self):
        try:
            root = ElementTree.parse(self.manifest).getroot()
        except ElementTree.ParseError as e:
            raise KoseiError(f"invalid AndroidManifest.xml: {e}") from None
        self.package_name = root.get("package")
        if not self.package_name:
            raise KoseiError("AndroidManifest.xml has no 'package' attribute")
        uses_sdk = root.find("uses-sdk")
        sdk = (lambda k: uses_sdk.get(ANDROID_NS + k)) if uses_sdk is not None else (lambda k: None)
        self.min_sdk = _int(config.get(self.config, "app", "min_sdk", sdk("minSdkVersion")), DEFAULT_MIN_SDK)
        self.target_sdk = _int(config.get(self.config, "app", "target_sdk", sdk("targetSdkVersion")),
                               max(self.min_sdk, DEFAULT_TARGET_SDK))
        self._manifest_version_name = root.get(ANDROID_NS + "versionName")
        self._manifest_version_code = root.get(ANDROID_NS + "versionCode")
        self._manifest_root = root

    def _read_app_name(self):
        name = config.get(self.config, "app", "name")
        strings = self.res / "values" / "strings.xml"
        if not name and strings.is_file():
            try:
                el = ElementTree.parse(strings).getroot().find("./string[@name='app_name']")
            except ElementTree.ParseError as e:
                raise KoseiError(f"invalid res/values/strings.xml: {e}") from None
            name = el.text if el is not None else None
        self.app_name = name or self.path.name

    def prepare(self) -> None:
        for d in (self.build, self.generated, self.bin, self.compiled, self.aar_dir):
            d.mkdir(parents=True, exist_ok=True)
        try:
            self._cache = json.loads(self._cache_file.read_text())
        except (OSError, ValueError):
            self._cache = {}

    # ------------------------------------------------------------ stage cache
    def current(self, stage: str, fp: str, *outputs: Path) -> bool:
        return self._cache.get(stage) == fp and all(Path(o).exists() for o in outputs)

    def done(self, stage: str, fp: str) -> None:
        self._cache[stage] = fp
        self._cache_file.write_text(json.dumps(self._cache))

    # --------------------------------------------------------------- helpers
    @property
    def local_jars(self) -> list:
        return sorted(self.libs_dir.glob("*.jar")) if self.libs_dir.is_dir() else []

    @property
    def local_aars(self) -> list:
        return sorted(self.libs_dir.glob("*.aar")) if self.libs_dir.is_dir() else []

    def java_sources(self) -> list:
        return sorted(self.src.rglob("*.java")) if self.src.is_dir() else []

    def write_build_config(self) -> None:
        """Generate BuildConfig.java unless the project ships its own."""
        if any(p.name == "BuildConfig.java" for p in self.java_sources()):
            return
        target = self.generated.joinpath(*self.package_name.split(".")) / "BuildConfig.java"
        target.parent.mkdir(parents=True, exist_ok=True)
        text = (
            f"package {self.package_name};\n\n"
            "public final class BuildConfig {\n"
            f"    public static final boolean DEBUG = {str(not self.release).lower()};\n"
            f"    public static final String APPLICATION_ID = {json.dumps(self.package_name)};\n"
            f"    public static final String BUILD_TYPE = {json.dumps('release' if self.release else 'debug')};\n"
            f"    public static final int VERSION_CODE = {self.version_code};\n"
            f"    public static final String VERSION_NAME = {json.dumps(self.version_name)};\n"
            "    private BuildConfig() {}\n"
            "}\n"
        )
        if not target.exists() or target.read_text(encoding="utf-8") != text:
            target.write_text(text, encoding="utf-8")

    def launcher_activity(self) -> str | None:
        for act in self._manifest_root.iter("activity"):
            for f in act.findall("intent-filter"):
                actions = [a.get(ANDROID_NS + "name") for a in f.findall("action")]
                cats = [c.get(ANDROID_NS + "name") for c in f.findall("category")]
                if "android.intent.action.MAIN" in actions and "android.intent.category.LAUNCHER" in cats:
                    name = act.get(ANDROID_NS + "name") or ""
                    if name.startswith("."):
                        name = self.package_name + name
                    elif "." not in name:
                        name = f"{self.package_name}.{name}"
                    return name
        return None
