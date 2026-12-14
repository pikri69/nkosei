from pathlib import Path

from nkosei import aapt, apk, dalvikvm, deps, setup
from nkosei.project import Project
from nkosei.util import KoseiError, info, set_log


def build(project_dir: Path, release: bool = False) -> Project:
    if not setup.ensure_dependencies():
        raise KoseiError("toolchain incomplete")

    project = Project(project_dir, release=release)
    project.prepare()
    set_log(project.build / "build.log")
    info(f"building '{project.app_name}' ({'release' if release else 'debug'})")

    resolved = deps.resolve(project)
    aapt.compile_resources(project, resolved)
    aapt.link_resources(project, resolved)
    project.write_build_config()
    dalvikvm.compile_java(project, resolved)
    dalvikvm.compile_classes(project, resolved)
    apk.assemble(project, resolved)

    info(f"built '{project.app_name}' -> {project.signed_apk.name}")
    return project
