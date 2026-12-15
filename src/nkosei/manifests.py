"""Merge AndroidManifest.xml files of AAR libraries into the app manifest.

Rules (a small subset of what Gradle's manifest merger does):
* the app always wins: an element is copied from a library only if the app (or a library
  earlier in the dependency order) does not already declare the same <tag android:name>
* copied: uses-permission, permission, uses-feature, queries children, and the children of
  <application> (activity, service, receiver, provider, meta-data, uses-library, ...)
* ${applicationId} and ${packageName} placeholders are substituted, relative class names
  (".Foo" / "Foo") are made fully qualified with the library's package
* tools:node="remove" on an element of the app manifest drops that element and blocks the
  library's copy of it. Other tools:* attributes are not interpreted.
"""
import copy
from pathlib import Path
from xml.etree import ElementTree as ET

from nkosei.deps import Deps
from nkosei.project import Project
from nkosei.util import KoseiError, info, state

ANDROID = "http://schemas.android.com/apk/res/android"
TOOLS = "http://schemas.android.com/tools"
A, T = f"{{{ANDROID}}}", f"{{{TOOLS}}}"
ET.register_namespace("android", ANDROID)
ET.register_namespace("tools", TOOLS)

ROOT_TAGS = {"uses-permission", "uses-permission-sdk-23", "uses-permission-sdk-m", "permission", "uses-feature"}
APP_TAGS = {"activity", "activity-alias", "service", "receiver", "provider", "uses-library",
            "uses-native-library", "meta-data", "property"}
COMPONENT_TAGS = {"activity", "activity-alias", "service", "receiver", "provider"}
CLASS_ATTRS = ("name", "targetActivity", "parentActivityName")


def _qualify(name: str, package: str) -> str:
    if name.startswith("."):
        return package + name
    if "." not in name:
        return f"{package}.{name}"
    return name


def _substitute(el: ET.Element, app_pkg: str, lib_pkg: str) -> None:
    for node in el.iter():
        for k, v in list(node.attrib.items()):
            if "${" in v:
                node.set(k, v.replace("${applicationId}", app_pkg).replace("${packageName}", lib_pkg))


def _qualify_classes(el: ET.Element, lib_pkg: str) -> None:
    if el.tag in COMPONENT_TAGS:
        for attr in CLASS_ATTRS:
            v = el.get(A + attr)
            if v:
                el.set(A + attr, _qualify(v, lib_pkg))


def _key(el: ET.Element, package: str | None = None):
    name = el.get(A + "name")
    if name:
        if package and el.tag in COMPONENT_TAGS:
            name = _qualify(name, package)      # ".Main" in the app == "com.app.Main" from a library
        return (el.tag, name)
    if el.tag == "uses-feature" and el.get(A + "glEsVersion"):
        return (el.tag, "gles:" + el.get(A + "glEsVersion"))
    return None


def _query_key(el: ET.Element):
    return (el.tag, el.get(A + "name"), ET.tostring(el))


def _read(path: Path, what: str) -> ET.Element:
    try:
        return ET.parse(path).getroot()
    except ET.ParseError as e:
        raise KoseiError(f"invalid manifest of {what}: {e}") from None


def _drop_removed(parent: ET.Element, blocked: set, package: str) -> None:
    for child in list(parent):
        if child.get(T + "node") == "remove":
            k = _key(child, package)
            if k:
                blocked.add(k)
            parent.remove(child)


def merge(project: Project, deps: Deps) -> Path:
    """Return the manifest to link with; also stored in project.merged_manifest."""
    libs = [(a, a.root / "AndroidManifest.xml") for a in deps.aars if (a.root / "AndroidManifest.xml").is_file()]
    if not libs:
        project.merged_manifest = project.manifest
        return project.manifest

    root = _read(project.manifest, "the app")
    app = root.find("application")
    if app is None:
        app = ET.SubElement(root, "application")
    blocked: set = set()
    _drop_removed(root, blocked, project.package_name)
    _drop_removed(app, blocked, project.package_name)

    present = {k for k in (_key(c, project.package_name) for c in root) if k} | \
        {k for k in (_key(c, project.package_name) for c in app) if k}
    queries = root.find("queries")
    present_queries = {_query_key(c) for c in queries} if queries is not None else set()
    insert_at = list(root).index(app)
    added = 0

    for aar, mf in libs:
        lib_root = _read(mf, aar.name)
        lib_pkg = lib_root.get("package") or aar.package or project.package_name
        for child in lib_root:
            if child.tag in ROOT_TAGS:
                target, container = child, root
            elif child.tag == "queries":
                for q in child:
                    q_copy = copy.deepcopy(q)
                    _substitute(q_copy, project.package_name, lib_pkg)
                    qk = _query_key(q_copy)
                    if qk not in present_queries:
                        if queries is None:
                            queries = ET.Element("queries")
                            root.insert(insert_at, queries)
                            insert_at += 1
                        queries.append(q_copy)
                        present_queries.add(qk)
                        added += 1
                continue
            elif child.tag == "application":
                for item in child:
                    if item.tag not in APP_TAGS:
                        continue
                    item = copy.deepcopy(item)
                    _substitute(item, project.package_name, lib_pkg)
                    _qualify_classes(item, lib_pkg)
                    k = _key(item)
                    if k and (k in present or k in blocked):
                        continue
                    app.append(item)
                    if k:
                        present.add(k)
                    added += 1
                continue
            else:
                continue
            item = copy.deepcopy(target)
            _substitute(item, project.package_name, lib_pkg)
            k = _key(item)
            if k and (k in present or k in blocked):
                continue
            container.insert(insert_at, item)
            insert_at += 1
            if k:
                present.add(k)
            added += 1

    out = project.merged_dir / "AndroidManifest.xml"
    out.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(root)
    tmp = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    if not out.exists() or out.read_bytes() != tmp:
        out.write_bytes(tmp)
    if state.verbose or added:
        info(f"merged manifests of {len(libs)} libraries ({added} entries added)")
    project.merged_manifest = out
    return out
