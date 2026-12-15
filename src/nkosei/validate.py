"""Catch the manifest mistakes that otherwise surface as cryptic install/launch failures."""
import zipfile
from xml.etree import ElementTree as ET

from nkosei.deps import Deps
from nkosei.manifests import A, COMPONENT_TAGS, T, _qualify
from nkosei.project import Project
from nkosei.util import KoseiError, warn


def _app_root(project: Project) -> ET.Element:
    return ET.parse(project.manifest).getroot()


def check_manifest(project: Project) -> None:
    root = _app_root(project)
    errors, warnings = [], []

    app = root.find("application")
    if app is None:
        errors.append("AndroidManifest.xml has no <application> element")
    else:
        seen = set()
        for el in app:
            if el.tag not in COMPONENT_TAGS or el.get(T + "node") == "remove":
                continue
            name = el.get(A + "name")
            if not name:
                errors.append(f"<{el.tag}> without android:name")
                continue
            key = (el.tag, _qualify(name, project.package_name))
            if key in seen:
                errors.append(f"<{el.tag} android:name=\"{name}\"> is declared twice")
            seen.add(key)
            if project.target_sdk >= 31 and el.find("intent-filter") is not None and el.get(A + "exported") is None:
                errors.append(f"<{el.tag} android:name=\"{name}\"> has an intent-filter but no android:exported "
                              f"(required when targetSdk >= 31; add android:exported=\"true\" or \"false\")")
        if project.launcher_activity() is None:
            warnings.append("no launcher activity (MAIN + LAUNCHER intent-filter): the app will not appear on the home screen")
    if project.target_sdk < 24:
        warnings.append(f"targetSdk {project.target_sdk} is below 24: recent Android versions refuse to install such apps")
    if project.min_sdk > project.target_sdk:
        errors.append(f"minSdk ({project.min_sdk}) is higher than targetSdk ({project.target_sdk})")

    for w in warnings:
        warn(w)
    if errors:
        raise KoseiError("manifest problems:\n  - " + "\n  - ".join(errors))


def check_components(project: Project, deps: Deps) -> None:
    """After compiling: every component named in the manifest must exist as a class."""
    root = _app_root(project)
    app = root.find("application")
    if app is None:
        return
    classes_dir = project.bin / "classes"
    names = []
    for el in app:
        if el.tag not in COMPONENT_TAGS or el.get(T + "node") == "remove":
            continue
        attr = "targetActivity" if el.tag == "activity-alias" else "name"
        raw = el.get(A + attr)
        if raw:
            names.append((el.tag, _qualify(raw, project.package_name)))
    app_class = app.get(A + "name")
    if app_class:
        names.append(("application", _qualify(app_class, project.package_name)))

    jar_names = None
    missing = []
    for tag, fqn in names:
        rel = fqn.replace(".", "/") + ".class"
        if (classes_dir / rel).is_file():
            continue
        if jar_names is None:
            jar_names = set()
            for jar in deps.jars:
                try:
                    with zipfile.ZipFile(jar) as z:
                        jar_names.update(z.namelist())
                except zipfile.BadZipFile:
                    continue
        if rel not in jar_names:
            missing.append(f"<{tag}> class '{fqn}' is in AndroidManifest.xml but was not found "
                           f"(check the name, or the package of the .java file)")
    if missing:
        raise KoseiError("manifest problems:\n  - " + "\n  - ".join(missing))
