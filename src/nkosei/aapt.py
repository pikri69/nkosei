import shutil
from pathlib import Path

from nkosei.constants import TOOLCHAIN
from nkosei.deps import Deps
from nkosei.project import Project
from nkosei.util import fingerprint, info, need_tool, run

AAPT2_HINT = "pkg install aapt2"


def _flats(d: Path) -> list:
    return sorted(d.rglob("*.flat")) if d.exists() else []


def _files(d: Path) -> list:
    return [f for f in d.rglob("*") if f.is_file()] if d.is_dir() else []


def compile_resources(project: Project, deps: Deps) -> None:
    aapt2 = need_tool("aapt2", AAPT2_HINT)

    out = project.compiled / "app"
    res_files = _files(project.res)
    fp = fingerprint(project.path, res_files)
    if not project.current("res", fp, out):
        info("compiling resources")
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        if res_files:
            run([aapt2, "compile", "--dir", project.res, "-o", out], "resource compile", strip=f"{project.path}/")
        project.done("res", fp)

    keep = set()
    for aar in deps.aars:
        if not _files(aar.res):
            continue
        keep.add(aar.name)
        out = project.compiled / "aar" / aar.name
        if not project.current(f"res:{aar.name}", aar.digest, out):
            info(f"compiling resources of {aar.name}")
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir(parents=True)
            run([aapt2, "compile", "--dir", aar.res, "-o", out], f"resource compile ({aar.name})")
            project.done(f"res:{aar.name}", aar.digest)
    stale_root = project.compiled / "aar"
    if stale_root.exists():
        for d in stale_root.iterdir():
            if d.name not in keep:
                shutil.rmtree(d, ignore_errors=True)


def link_resources(project: Project, deps: Deps) -> None:
    aapt2 = need_tool("aapt2", AAPT2_HINT)

    lib_flats = [f for a in deps.aars for f in _flats(project.compiled / "aar" / a.name)]
    app_flats = _flats(project.compiled / "app")
    asset_dirs = [d for d in [project.assets, *(a.assets for a in deps.aars)] if d.is_dir()]
    extra_pkgs = sorted({a.package for a in deps.aars if a.package and a.package != project.package_name})

    params = (f"{project.min_sdk}|{project.target_sdk}|{project.version_code}|{project.version_name}|"
              f"{','.join(extra_pkgs)}|{project.package_name}")
    manifest = project.merged_manifest
    fp = fingerprint(project.path, [manifest, *lib_flats, *app_flats, *(f for d in asset_dirs for f in _files(d))],
                     extra=params)
    if project.current("link", fp, project.apk, project.proguard_aapt) and any(project.generated.rglob("R.java")):
        return

    info("linking resources")
    shutil.rmtree(project.generated, ignore_errors=True)
    project.generated.mkdir(parents=True)
    project.apk.unlink(missing_ok=True)
    project.proguard_aapt.unlink(missing_ok=True)

    args = [
        aapt2, "link",
        "-I", TOOLCHAIN / "android.jar",
        "--manifest", manifest,
        "--proguard", project.proguard_aapt,
        "--java", project.generated,
        "--min-sdk-version", project.min_sdk,
        "--target-sdk-version", project.target_sdk,
        "--version-code", project.version_code,
        "--version-name", project.version_name,
        "--auto-add-overlay",
        "-o", project.apk,
    ]
    for pkg in extra_pkgs:
        args += ["--extra-packages", pkg]
    for d in asset_dirs:
        args += ["-A", d]
    args += lib_flats
    for f in app_flats:
        args += ["-R", f]

    run(args, "resource linking", strip=f"{project.path}/")
    project.done("link", fp)
