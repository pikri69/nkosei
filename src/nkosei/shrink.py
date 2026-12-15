"""R8 code shrinking (tree-shaking, optimisation, obfuscation) for release builds.

Enabled with `[build] shrink = true` in nkosei.toml (applies to --release builds) or `nkosei build --shrink`.
Rules come from: aapt2 (keeps manifest components, layout views, onClick handlers), nkosei's defaults,
app/proguard-rules.pro, `[build] proguard = [...]` and the proguard.txt of every AAR.
R8 itself is inside your d8.dex, nothing extra to download.
"""
from pathlib import Path

from nkosei import config
from nkosei.deps import Deps
from nkosei.project import Project

DEFAULT_RULES = """# nkosei default rules
-keepattributes Signature,InnerClasses,EnclosingMethod,Exceptions,*Annotation*
-keepattributes SourceFile,LineNumberTable
-renamesourcefileattribute SourceFile

-keepclassmembers enum * {
    public static **[] values();
    public static ** valueOf(java.lang.String);
}
-keepclassmembers class * implements android.os.Parcelable {
    public static final ** CREATOR;
}
-keepclasseswithmembernames,includedescriptorclasses class * {
    native <methods>;
}
-keepclassmembers class * implements java.io.Serializable {
    static final long serialVersionUID;
    private static final java.io.ObjectStreamField[] serialPersistentFields;
    private void writeObject(java.io.ObjectOutputStream);
    private void readObject(java.io.ObjectInputStream);
    java.lang.Object writeReplace();
    java.lang.Object readResolve();
}
-keepclassmembers class * {
    @android.webkit.JavascriptInterface <methods>;
}
-keepclassmembers class **.R$* {
    public static <fields>;
}
"""

MISSING_HINT = ("\nhint: R8 reports classes that are referenced but not present. Usually the library is optional;"
                " add `-dontwarn the.package.**` to app/proguard-rules.pro (or keep rules with -keep).")


def rule_files(project: Project, deps: Deps) -> list:
    files = []
    if project.proguard_aapt.is_file():
        files.append(project.proguard_aapt)
    defaults = project.build / "proguard-defaults.pro"
    if not defaults.exists() or defaults.read_text(encoding="utf-8") != DEFAULT_RULES:
        defaults.write_text(DEFAULT_RULES, encoding="utf-8")
    files.append(defaults)
    for aar in deps.aars:
        if (aar.root / "proguard.txt").is_file():
            files.append(aar.root / "proguard.txt")
    user = [project.path / "app" / "proguard-rules.pro"]
    user += [project.path / p for p in config.get(project.config, "build", "proguard", [])]
    files += [p for p in user if p.is_file()]
    return files


def r8_args(project: Project, deps: Deps, rules: list, input_jar: Path, lib: Path) -> list:
    args = ["--release", "--min-api", project.min_sdk, "--lib", lib,
            "--pg-map-output", project.build / "mapping.txt"]
    for r in rules:
        args += ["--pg-conf", r]
    if not config.get(project.config, "build", "obfuscate", True):
        args.append("--no-minification")
    args += ["--output", project.bin, input_jar, *deps.jars]
    return args
