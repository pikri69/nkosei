"""Dependencies: app/libs/*.jar, app/libs/*.aar and Maven coordinates from nkosei.toml.

Maven support is deliberately small: POM-based transitive resolution (compile/runtime scopes,
highest version wins), downloads cached in ~/.nkosei/cache/maven. Gradle-only metadata and
BOM imports are not handled.
"""
import os
import re
import shutil
import urllib.error
import urllib.request
import zipfile
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

from nkosei.constants import CACHE
from nkosei.project import Project
from nkosei.util import KoseiError, info, sha256_file, warn

DEFAULT_REPOS = ["https://dl.google.com/dl/android/maven2", "https://repo1.maven.org/maven2"]


@dataclass
class Aar:
    name: str
    root: Path
    digest: str
    package: str | None

    @property
    def classes(self) -> Path: return self.root / "classes.jar"
    @property
    def res(self) -> Path: return self.root / "res"
    @property
    def assets(self) -> Path: return self.root / "assets"
    @property
    def jni(self) -> Path: return self.root / "jni"


@dataclass
class Deps:
    jars: list = field(default_factory=list)
    aars: list = field(default_factory=list)
    extra_dex: list = field(default_factory=list)   # pre-dexed libraries (filled by compile_classes)


# ------------------------------------------------------------------ download
def _repos() -> list:
    env = os.environ.get("NKOSEI_MAVEN_REPOS")
    return [r.strip() for r in env.split(",") if r.strip()] if env else DEFAULT_REPOS


def _download(rel: str, announce: bool = False) -> Path | None:
    dest = CACHE / "maven" / rel
    if dest.is_file():
        return dest
    for repo in _repos():
        url = f"{repo.rstrip('/')}/{rel}"
        try:
            with urllib.request.urlopen(url, timeout=30) as resp:
                data = resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                continue
            raise KoseiError(f"download failed (HTTP {e.code}): {url}") from None
        except (urllib.error.URLError, OSError) as e:
            if isinstance(getattr(e, "reason", None), FileNotFoundError):
                continue
            raise KoseiError(f"cannot reach {url}: {getattr(e, 'reason', e)}") from None
        if announce:
            info(f"downloaded {rel.rsplit('/', 1)[-1]}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(dest)
        return dest
    return None


# ---------------------------------------------------------------------- POMs
def _subst(text: str | None, props: dict) -> str:
    text = (text or "").strip()
    for _ in range(10):
        new = re.sub(r"\$\{([^}]+)\}", lambda m: props.get(m.group(1), m.group(0)), text)
        if new == text:
            break
        text = new
    return text


def _clean_version(v: str) -> str:
    v = v.strip()
    if v[:1] in "[(":
        v = v.strip("[]()").split(",")[0].strip()
    return v


def _version_key(v: str) -> list:
    return [(1, int(t)) if t.isdigit() else (0, t.lower()) for t in re.findall(r"\d+|[A-Za-z]+", v)]


def _vcmp(a: str, b: str) -> int:
    ka, kb = _version_key(a), _version_key(b)
    n = max(len(ka), len(kb))
    ka += [(1, 0)] * (n - len(ka))
    kb += [(1, 0)] * (n - len(kb))
    return (ka > kb) - (ka < kb)


_pom_cache: dict = {}


def _pom(g: str, a: str, v: str, depth: int = 0) -> dict | None:
    key = (g, a, v)
    if key in _pom_cache:
        return _pom_cache[key]
    path = _download(f"{g.replace('.', '/')}/{a}/{v}/{a}-{v}.pom")
    if not path:
        return None
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError:
        raise KoseiError(f"invalid POM: {path}") from None
    for el in root.iter():
        el.tag = el.tag.split("}")[-1]

    parent = root.find("parent")
    parent_model, pg, pv = None, None, None
    if parent is not None and depth < 8:
        pg, pa, pv = (parent.findtext(t) for t in ("groupId", "artifactId", "version"))
        if pg and pa and pv:
            parent_model = _pom(pg.strip(), pa.strip(), pv.strip(), depth + 1)

    props = dict(parent_model["props"]) if parent_model else {}
    version = (root.findtext("version") or pv or v).strip()
    group = (root.findtext("groupId") or pg or g).strip()
    props.update({"project.groupId": group, "project.version": version, "pom.version": version,
                  "version": version, "project.artifactId": a, "project.parent.version": (pv or "").strip()})
    for p in root.findall("properties/*"):
        props[p.tag] = (p.text or "").strip()

    managed = dict(parent_model["managed"]) if parent_model else {}
    for d in root.findall("dependencyManagement/dependencies/dependency"):
        if d.findtext("scope") == "import":
            continue
        k = (_subst(d.findtext("groupId"), props), _subst(d.findtext("artifactId"), props))
        managed[k] = _subst(d.findtext("version"), props)

    deps = []
    for d in root.findall("dependencies/dependency"):
        dg, da = _subst(d.findtext("groupId"), props), _subst(d.findtext("artifactId"), props)
        scope = (d.findtext("scope") or "compile").strip()
        if scope in ("test", "provided", "system", "import") or (d.findtext("optional") or "").strip() == "true":
            continue
        dv = _subst(d.findtext("version"), props) or managed.get((dg, da), "")
        if not dv or "${" in dv:
            warn(f"skipping {dg}:{da} (version not resolvable in {a}-{v}.pom)")
            continue
        excl = frozenset((_subst(e.findtext("groupId"), props), _subst(e.findtext("artifactId"), props))
                         for e in d.findall("exclusions/exclusion"))
        deps.append((dg, da, _clean_version(dv), excl))

    model = {"props": props, "managed": managed, "deps": deps,
             "packaging": (root.findtext("packaging") or "jar").strip()}
    _pom_cache[key] = model
    return model


def _excluded(g: str, a: str, excl: frozenset) -> bool:
    return (g, a) in excl or (g, "*") in excl or ("*", a) in excl or ("*", "*") in excl


def _resolve_maven(coords: list) -> list:
    chosen: dict = {}
    models: dict = {}
    queue = deque()
    for coord in coords:
        parts = str(coord).split(":")
        if len(parts) != 3 or not all(parts):
            raise KoseiError(f"bad dependency '{coord}' (expected group:artifact:version)")
        queue.append((parts[0], parts[1], _clean_version(parts[2]), frozenset()))

    while queue:
        g, a, v, excl = queue.popleft()
        if _excluded(g, a, excl):
            continue
        if (g, a) in chosen and _vcmp(chosen[(g, a)], v) >= 0:
            continue
        chosen[(g, a)] = v
        model = _pom(g, a, v)
        if model is None:
            raise KoseiError(f"{g}:{a}:{v} not found in {', '.join(_repos())}")
        models[(g, a)] = model
        for dg, da, dv, dexcl in model["deps"]:
            queue.append((dg, da, dv, excl | dexcl))

    files = []
    for (g, a), v in chosen.items():
        packaging = models[(g, a)]["packaging"]
        if packaging == "pom":
            continue
        ext = "aar" if packaging == "aar" else "jar"
        f = _download(f"{g.replace('.', '/')}/{a}/{v}/{a}-{v}.{ext}", announce=True)
        if f is None:
            raise KoseiError(f"{g}:{a}:{v}: no .{ext} file found")
        files.append(f)
    return files


# ---------------------------------------------------------------------- AARs
def _extract_aar(project: Project, aar_file: Path) -> Aar:
    digest = sha256_file(aar_file)
    root = project.aar_dir / f"{aar_file.stem}-{digest[:8]}"
    marker = root / ".extracted"
    if not marker.exists():
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True)
        base = root.resolve()
        try:
            with zipfile.ZipFile(aar_file) as z:
                for m in z.infolist():
                    dest = (base / m.filename).resolve()
                    if dest != base and base not in dest.parents:
                        raise KoseiError(f"unsafe path in {aar_file.name}: {m.filename}")
                z.extractall(base)
        except zipfile.BadZipFile:
            raise KoseiError(f"{aar_file.name} is not a valid AAR") from None
        marker.write_text(digest)

    package = None
    mf = root / "AndroidManifest.xml"
    if mf.is_file():
        try:
            package = ET.parse(mf).getroot().get("package")
        except ET.ParseError:
            warn(f"{aar_file.name}: unreadable AndroidManifest.xml")
    return Aar(root.name, root, digest, package)


def resolve(project: Project) -> Deps:
    deps = Deps()
    files = [*project.local_jars, *project.local_aars]
    maven = project.config.get("dependencies", {}).get("maven", [])
    if maven:
        files += _resolve_maven(list(maven))

    seen = set()
    for f in files:
        if f in seen:
            continue
        seen.add(f)
        if f.suffix == ".aar":
            aar = _extract_aar(project, f)
            deps.aars.append(aar)
            if aar.classes.is_file():
                deps.jars.append(aar.classes)
            deps.jars += sorted((aar.root / "libs").glob("*.jar"))
        else:
            deps.jars.append(f)

    keep = {a.name for a in deps.aars}
    for d in project.aar_dir.iterdir():
        if d.is_dir() and d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)
    return deps
