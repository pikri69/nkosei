"""Java compile (ecj) and dexing (d8), both run on Android's own dalvikvm. No JDK needed."""
import os
import shutil
import zipfile
from pathlib import Path

from nkosei import config
from nkosei.constants import DALVIK_VM_CANDIDATES, TOOLCHAIN
from nkosei.deps import Deps
from nkosei.project import Project
from nkosei.util import KoseiError, fingerprint, info, run

ECJ_MAIN = "org.eclipse.jdt.internal.compiler.batch.Main"
D8_MAIN = "com.android.tools.r8.D8"
ARGFILE_THRESHOLD = 100_000  # characters
DEFAULT_JAVA_VERSION = "1.8"  # same as the old ecj18 wrapper (-8)


def find_vm() -> str:
    vm = shutil.which("dalvikvm") or next((p for p in DALVIK_VM_CANDIDATES if Path(p).exists()), None)
    if not vm:
        raise KoseiError("dalvikvm not found (this tool must run on Android/Termux)")
    return vm


def _vm_cmd(classpath: Path, main: str) -> list:
    return [find_vm(), "-Xcompiler-option", "--compiler-filter=speed", "-Xmx512m", "-cp", classpath, main]


def _ecj_cmd() -> list:
    wrapper = TOOLCHAIN / "ecj18"  # optional local wrapper script, used if you have one
    if wrapper.is_file() and os.access(wrapper, os.X_OK):
        return [wrapper]
    return _vm_cmd(TOOLCHAIN / "ecj.jar", ECJ_MAIN)


def compile_java(project: Project, deps: Deps) -> None:
    app_sources = project.java_sources()
    if not app_sources:
        raise KoseiError("no .java files found in app/src/main/java")
    sources = sorted({*app_sources, *project.generated.rglob("*.java")})

    classpath = [TOOLCHAIN / "android.classes.jar"]
    if (TOOLCHAIN / "lambda-stubs.jar").is_file():
        classpath.append(TOOLCHAIN / "lambda-stubs.jar")
    classpath += deps.jars

    java_version = str(config.get(project.config, "build", "java_version", DEFAULT_JAVA_VERSION))
    classes_dir = project.bin / "classes"
    fp = fingerprint(project.path, sources, extra=f"java={java_version}",
                     stat_files=[*classpath])
    if project.current("java", fp, classes_dir) and any(classes_dir.rglob("*.class")):
        return

    info("compiling java")
    shutil.rmtree(classes_dir, ignore_errors=True)  # drop classes of deleted/renamed sources
    classes_dir.mkdir(parents=True)

    args = ["-proc:none", "-nowarn", "-encoding", "UTF-8"]
    if java_version:
        args += ["-source", str(java_version), "-target", str(java_version)]
    args += ["-cp", os.pathsep.join(map(str, classpath)), "-d", classes_dir, *sources]

    if sum(len(str(a)) + 1 for a in args) > ARGFILE_THRESHOLD:
        argfile = project.build / "ecj.args"
        argfile.write_text("\n".join(f'"{a}"' for a in args), encoding="utf-8")
        args = [f"@{argfile}"]

    run([*_ecj_cmd(), *args], "java compile", strip=f"{project.path}/")
    project.done("java", fp)


def _pack_classes(classes_dir: Path, jar: Path) -> None:
    """Deterministic jar of all .class files (keeps the d8 command line short)."""
    with zipfile.ZipFile(jar, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(classes_dir.rglob("*.class")):
            zi = zipfile.ZipInfo(f.relative_to(classes_dir).as_posix(), (1980, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, f.read_bytes())


def compile_classes(project: Project, deps: Deps) -> None:
    jar = project.bin / "classes.jar"
    _pack_classes(project.bin / "classes", jar)

    fp = fingerprint(project.path, [jar], extra=f"min={project.min_sdk}|release={project.release}",
                     stat_files=deps.jars)
    if project.current("dex", fp) and list(project.bin.glob("classes*.dex")):
        return

    info("compiling classes (dex)")
    for old in project.bin.glob("classes*.dex"):
        old.unlink()

    run([
        *_vm_cmd(TOOLCHAIN / "d8.dex", D8_MAIN),
        "--release" if project.release else "--debug",
        "--min-api", project.min_sdk,
        "--lib", TOOLCHAIN / "android.classes.jar",
        "--output", project.bin,
        jar, *deps.jars,
    ], "dexing (d8)")
    if not list(project.bin.glob("classes*.dex")):
        raise KoseiError("d8 finished but produced no classes.dex")
    project.done("dex", fp)
