import argparse
import sys
import traceback
from pathlib import Path

from . import setup
from .build import build
from .device import install_and_launch
from .generator import create_project
from .logs import stream as stream_logs
from .project import clean_project
from .util import KoseiError, state

__version__ = "0.2.0"

HELP_FOOTER = """\
configuration (nkosei.toml & nkosei.local.toml):
  Optional TOML files in the project root (nkosei.local.toml overrides nkosei.toml):
    [app]          name, version_code, version_name, min_sdk, target_sdk
    [build]        java_version (default: "1.8"), shrink, obfuscate, proguard, r8_heap
    [dependencies] maven = ["group:artifact:version", ...]
    [signing]      key, cert, key_pass_env, key_pass (used only with -r/--release)

environment variables:
  NKOSEI_HOME           Base directory for toolchain, templates & cache (default: ~/.nkosei)
  NKOSEI_TOOLCHAIN_URL  Custom release base URL for 'nkosei setup'
  NKOSEI_MAVEN_REPOS    Comma-separated Maven repository URLs
  NKOSEI_KEY_PASS       Password for encrypted PKCS#8 release signing key
"""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nkosei",
        description="Compiles, packages, and signs Android APKs directly on Android via Termux.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"nkosei {__version__}")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-v", "--verbose", action="store_true", help="Show every command and its output")

    sub = parser.add_subparsers(dest="command", required=True)

    new = sub.add_parser(
        "new",
        parents=[common],
        help="Create a new Android app project",
        description="Create a new Android app project from a built-in or custom template.",
    )
    new.add_argument("name", help="App name (e.g. 'Hello')")
    new.add_argument("package", nargs="?", default=None, help="Package name (default: com.example.<name>)")
    new.add_argument("directory", nargs="?", type=Path, default=None, help="Target directory (default: current directory)")
    new.add_argument("-p", "--package-name", dest="flag_package", metavar="PACKAGE", help="Override package name")
    new.add_argument("-d", "--dir", dest="flag_dir", type=Path, metavar="DIR", help="Override target directory")
    new.add_argument(
        "-t",
        "--template",
        dest="flag_template",
        metavar="TEMPLATE",
        default="default",
        help="Template name in ~/.nkosei/templates, built-in (default, default1), or path (default: default)",
    )

    subcommand_meta = (
        ("build", "Build a signed APK", "Compile resources, Java, DEX, and package/sign an APK."),
        ("run", "Build, install and launch the app", "Build, install (via pm or system installer), and launch the app."),
    )
    for name, text, desc in subcommand_meta:
        p = sub.add_parser(name, parents=[common], help=text, description=desc)
        p.add_argument("project", nargs="?", type=Path, default=Path("."), help="Project directory (default: .)")
        p.add_argument(
            "-r",
            "--release",
            action="store_true",
            help="Release build signed with [signing] from nkosei.toml / nkosei.local.toml",
        )
        p.add_argument(
            "-s",
            "--shrink",
            action="store_true",
            help="Shrink/obfuscate with R8 (release builds do this when [build] shrink = true)",
        )
        if name == "run":
            p.add_argument("-l", "--logs", action="store_true", help="Follow the app's logcat after launching")

    clean = sub.add_parser(
        "clean",
        parents=[common],
        help="Remove build artifacts",
        description="Remove build/ artifacts and stage caches without deleting built APKs.",
    )
    clean.add_argument("project", nargs="?", type=Path, default=Path("."), help="Project directory (default: .)")
    clean.add_argument("-c", "--cache", action="store_true", help="Also clear the shared pre-dexed library cache")

    lg = sub.add_parser(
        "logcat",
        parents=[common],
        help="Show only your app's log (needs adb for other apps' logs)",
        description="Stream logcat filtered to the app's package/PID (uses adb if connected, else local logcat).",
    )
    lg.add_argument("project", nargs="?", type=Path, default=Path("."), help="Project directory (default: .)")
    lg.add_argument("-c", "--clear", action="store_true", help="Clear the log buffer first")
    lg.add_argument("-a", "--all", action="store_true", help="Do not filter by app")

    st = sub.add_parser(
        "setup",
        parents=[common],
        help="Download and set up toolchain dependencies",
        description="Download and verify toolchain files into ~/.nkosei/toolchain/.",
    )
    st.add_argument("-f", "--force", action="store_true", help="Force redownload all dependencies")

    sub.add_parser(
        "doctor",
        parents=[common],
        help="Check that everything needed is installed",
        description="Verify Python, aapt2, dalvikvm, toolchain files, and optional tools.",
    )

    original = parser.format_help

    def format_all_help() -> str:
        parts = [original()]
        for s in dict.fromkeys(sub.choices.values()):
            parts.append(s.format_help())
        parts.append(HELP_FOOTER)
        return "\n".join(parts)

    parser.format_help = format_all_help
    return parser


def _dispatch(args) -> int:
    if args.command == "new":
        package = args.flag_package or args.package
        directory = args.flag_dir or args.directory or Path(".")
        return 0 if create_project(
            app_name=args.name,
            package_name=package,
            path=directory.resolve(),
            template=args.flag_template,
        ) else 1
    if args.command == "clean":
        clean_project(args.project, cache=args.cache)
        return 0
    if args.command == "logcat":
        stream_logs(args.project.resolve(), clear=args.clear, show_all=args.all)
        return 0
    if args.command == "setup":
        return 0 if setup.setup_toolchain(force=args.force) else 1
    if args.command == "doctor":
        return 0 if setup.doctor() else 1
    project = build(args.project.resolve(), release=args.release, shrink=True if args.shrink else None)
    if args.command == "run":
        install_and_launch(project, project.signed_apk)
        if args.logs:
            stream_logs(project.path)
    return 0


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    state.verbose = getattr(args, "verbose", False)
    try:
        return _dispatch(args)
    except KoseiError as e:
        print(f"[x] {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n[x] interrupted", file=sys.stderr)
        return 130
    except Exception as e:  # unexpected: short message, full traceback only with -v
        if state.verbose:
            traceback.print_exc()
        print(f"[x] unexpected error: {type(e).__name__}: {e}  (re-run with -v for details)", file=sys.stderr)
        return 1
