import re
import shutil
from pathlib import Path

from nkosei.constants import DEFAULT_MIN_SDK, DEFAULT_TARGET_SDK, TEMPLATES, USER_TEMPLATES
from nkosei.util import KoseiError

JAVA_KEYWORDS = set("""abstract assert boolean break byte case catch char class const continue default do double else
enum extends final finally float for goto if implements import instanceof int interface long native new package private
protected public return short static strictfp super switch synchronized this throw throws transient try void volatile
while true false null""".split())

PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+$")

PROJECT_TOML = f"""[app]
version_code = 1
version_name = "1.0"
min_sdk = {DEFAULT_MIN_SDK}
target_sdk = {DEFAULT_TARGET_SDK}

[dependencies]
# resolved from Google Maven / Maven Central, e.g.:
# maven = ["androidx.appcompat:appcompat:1.6.1"]
maven = []
"""

GITIGNORE = "build/\n*.apk\nnkosei.local.toml\n"


def validate_package(name: str) -> None:
    if not PACKAGE_RE.match(name) or any(p in JAVA_KEYWORDS for p in name.split(".")):
        raise KoseiError(f"invalid package name '{name}' (example: com.example.hello)")


def _available_templates() -> list[str]:
    names = set()
    for base in (USER_TEMPLATES, TEMPLATES):
        if base.is_dir():
            names.update(p.name for p in base.iterdir() if p.is_dir())
    return sorted(names)


def _resolve_template(template: str) -> Path:
    for base in (USER_TEMPLATES, TEMPLATES):
        candidate = base / template
        if candidate.is_dir():
            return candidate
    explicit = Path(template).expanduser()
    if explicit.is_dir():
        return explicit.resolve()
    available = _available_templates()
    hint = f" (available: {', '.join(available)})" if available else ""
    raise KoseiError(f"template '{template}' not found{hint}")


def create_project(app_name: str, package_name: str = None, path: Path = None, template: str = "default") -> bool:
    path = path or Path(".")
    template_dir = _resolve_template(template)

    if package_name is None:
        clean_name = "".join(c.lower() for c in app_name if c.isalnum()) or "myapp"
        if clean_name[0].isdigit() or clean_name in JAVA_KEYWORDS:
            clean_name = "app" + clean_name
        package_name = f"com.example.{clean_name}"
    validate_package(package_name)

    path.mkdir(parents=True, exist_ok=True)
    project_folder = path / app_name if path.name != app_name else path
    if project_folder.exists() and any(project_folder.iterdir()):
        raise KoseiError(f"'{project_folder}' already exists and is not empty")

    shutil.copytree(template_dir, project_folder, dirs_exist_ok=True)

    main_dir = project_folder / "app" / "src" / "main"
    package_dir = main_dir / "java" / "package"
    if package_dir.is_dir():
        target_dir = main_dir / "java" / Path(*package_name.split("."))
        target_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(package_dir), str(target_dir))

    for file_path in project_folder.rglob("*"):
        if not file_path.is_file():
            continue
        try:
            text = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        updated = text.replace("{package_name}", package_name).replace("{app_name}", app_name)
        if updated != text:
            file_path.write_text(updated, encoding="utf-8")

    if not (project_folder / "nkosei.toml").exists():
        (project_folder / "nkosei.toml").write_text(PROJECT_TOML, encoding="utf-8")
    if not (project_folder / ".gitignore").exists():
        (project_folder / ".gitignore").write_text(GITIGNORE, encoding="utf-8")

    print(f"[*] App project '{app_name}' created!")
    return True
