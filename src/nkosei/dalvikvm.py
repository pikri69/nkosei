"""Java compile (ecj) and dexing (d8), both run on Android's own dalvikvm. No JDK needed."""
import os
import re
import shutil
import zipfile
from pathlib import Path

from nkosei import config, shrink
from nkosei.constants import CACHE, DALVIK_VM_CANDIDATES, TOOLCHAIN
from nkosei.deps import Deps
from nkosei.project import Project
from nkosei.util import KoseiError, fingerprint, info, run

ECJ_MAIN = "org.eclipse.jdt.internal.compiler.batch.Main"
D8_MAIN = "com.android.tools.r8.D8"
R8_MAIN = "com.android.tools.r8.R8"
ARGFILE_THRESHOLD = 100_000  # characters
DEFAULT_JAVA_VERSION = "1.8"  # same as the old ecj18 wrapper (-8)


def find_vm() -> str:
    vm = shutil.which("dalvikvm") or next((p for p in DALVIK_VM_CANDIDATES if Path(p).exists()), None)
    if not vm:
        raise KoseiError("dalvikvm not found (this tool must run on Android/Termux)")
    return vm


def _vm_cmd(classpath: Path, main: str, heap: str = "512m") -> list:
    return [find_vm(), "-Xcompiler-option", "--compiler-filter=speed", f"-Xmx{heap}", "-cp", classpath, main]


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


def _dex_num(p: Path) -> int:
    return int(re.sub(r"\D", "", p.stem) or 1)


def _jar_id(project: Project, jar: Path) -> str:
    """Identity of a library jar that survives `nkosei clean` (AARs are re-extracted, so mtime is useless)."""
    try:
        return f"{jar.relative_to(project.aar_dir).as_posix()}:{jar.stat().st_size}"   # dir name holds the AAR hash
    except ValueError:
        st = jar.stat()
        return f"{jar.name}:{st.st_size}:{st.st_mtime_ns}"


def _predex_libs(project: Project, deps: Deps) -> list:
    """Dex all library jars once; the result is cached across builds and projects."""
    fp = fingerprint(project.path, extra=f"libdex|{project.min_sdk}|{project.release}|"
                     + "|".join(sorted(_jar_id(project, j) for j in deps.jars)))
    cache = CACHE / "dex" / fp[:24]
    if not (cache / "classes.dex").is_file():
        info("dexing libraries (cached for the next builds)")
        tmp = cache.with_name(cache.name + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        run([
            *_vm_cmd(TOOLCHAIN / "d8.dex", D8_MAIN),
            "--release" if project.release else "--debug",
            "--min-api", project.min_sdk,
            "--lib", TOOLCHAIN / "android.classes.jar",
            "--output", tmp, *deps.jars,
        ], "dexing libraries (d8)")
        if not (tmp / "classes.dex").is_file():
            raise KoseiError("d8 produced no dex for the libraries")
        shutil.rmtree(cache, ignore_errors=True)
        tmp.rename(cache)
        _prune_dex_cache(keep=cache)
    return sorted(cache.glob("classes*.dex"), key=_dex_num)


def _prune_dex_cache(keep: Path, limit: int = 6) -> None:
    root = CACHE / "dex"
    dirs = sorted((d for d in root.iterdir() if d.is_dir() and d != keep), key=lambda d: d.stat().st_mtime, reverse=True)
    for old in dirs[limit - 1:]:
        shutil.rmtree(old, ignore_errors=True)


def _run_r8(project: Project, deps: Deps, jar: Path) -> None:
    rules = shrink.rule_files(project, deps)
    fp = fingerprint(project.path, [jar, *rules],
                     extra=f"r8|{project.min_sdk}|{config.get(project.config, 'build', 'obfuscate', True)}",
                     stat_files=deps.jars)
    if project.current("dex", fp) and list(project.bin.glob("classes*.dex")):
        return
    info("shrinking with R8 (this can take a while)")
    for old in project.bin.glob("classes*.dex"):
        old.unlink()
    heap = str(config.get(project.config, "build", "r8_heap", "512m"))
    try:
        run([*_vm_cmd(TOOLCHAIN / "d8.dex", R8_MAIN, heap),
             *shrink.r8_args(project, deps, rules, jar, TOOLCHAIN / "android.classes.jar")],
            "shrinking (R8)", strip=f"{project.path}/")
    except KoseiError as e:
        if "issing class" in str(e) or "issing definition" in str(e):
            raise KoseiError(str(e) + shrink.MISSING_HINT) from None
        raise
    if not list(project.bin.glob("classes*.dex")):
        raise KoseiError("R8 finished but produced no classes.dex")
    project.done("dex", fp)


def compile_classes(project: Project, deps: Deps) -> None:
    jar = project.bin / "classes.jar"
    _pack_classes(project.bin / "classes", jar)

    deps.extra_dex = []
    if project.shrink:
        _run_r8(project, deps, jar)
        return

    # pre-dex libraries separately (cached); only the app is dexed on every build
    predex = bool(deps.jars) and project.min_sdk >= 21
    if predex:
        deps.extra_dex = _predex_libs(project, deps)

    fp = fingerprint(project.path, [jar], extra=f"min={project.min_sdk}|release={project.release}|predex={predex}",
                     stat_files=deps.jars)
    if project.current("dex", fp) and list(project.bin.glob("classes*.dex")):
        return

    info("compiling classes (dex)")
    for old in project.bin.glob("classes*.dex"):
        old.unlink()

    cmd = [
        *_vm_cmd(TOOLCHAIN / "d8.dex", D8_MAIN),
        "--release" if project.release else "--debug",
        "--min-api", project.min_sdk,
        "--lib", TOOLCHAIN / "android.classes.jar",
        "--output", project.bin,
    ]
    if predex:
        for lib in deps.jars:
            cmd += ["--classpath", lib]      # needed for desugaring only; classes are not copied
        cmd.append(jar)
    else:
        cmd += [jar, *deps.jars]
    run(cmd, "dexing (d8)")
    if not list(project.bin.glob("classes*.dex")):
        raise KoseiError("d8 finished but produced no classes.dex")
    project.done("dex", fp)
