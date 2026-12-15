from pathlib import Path

from nkosei import aapt, apk, dalvikvm, deps, manifests, setup, validate
from nkosei.project import Project
from nkosei.util import KoseiError, info, set_log


def build(project_dir: Path, release: bool = False, shrink: bool | None = None) -> Project:
    if not setup.ensure_dependencies():
        raise KoseiError("toolchain incomplete")

    project = Project(project_dir, release=release, shrink=shrink)
    project.prepare()
    set_log(project.build / "build.log")
    flavor = ("release" if release else "debug") + (" + R8" if project.shrink else "")
    info(f"building '{project.app_name}' ({flavor})")

    validate.check_manifest(project)
    resolved = deps.resolve(project)
    manifests.merge(project, resolved)
    aapt.compile_resources(project, resolved)
    aapt.link_resources(project, resolved)
    project.write_build_config()
    dalvikvm.compile_java(project, resolved)
    validate.check_components(project, resolved)
    dalvikvm.compile_classes(project, resolved)
    apk.assemble(project, resolved)

    info(f"built '{project.app_name}' -> {project.signed_apk.name}")
    return project
