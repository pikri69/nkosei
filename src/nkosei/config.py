"""Optional per-project settings from <project>/nkosei.toml.

[app]            name, version_code, version_name, min_sdk, target_sdk
[build]          java_version            (e.g. "11"; omit to use ecj's default)
[dependencies]   maven = ["group:artifact:version", ...]
[signing]        key, cert, key_pass_env, key_pass (used only by `nkosei build --release`)

nkosei.local.toml has the same format and overrides nkosei.toml; put key_pass there.
"""
from pathlib import Path

from nkosei.util import KoseiError, warn

try:
    import tomllib
except ImportError:  # Python < 3.11
    tomllib = None


def _read(path: Path) -> dict:
    if not path.is_file():
        return {}
    if tomllib is None:
        raise KoseiError("nkosei.toml needs Python 3.11+")
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, OSError) as e:
        raise KoseiError(f"cannot read {path.name}: {e}") from None


def load(project_dir: Path) -> dict:
    """nkosei.toml, overridden section-by-section by nkosei.local.toml (keep that one out of git)."""
    base = _read(Path(project_dir) / "nkosei.toml")
    local = _read(Path(project_dir) / "nkosei.local.toml")
    if "key_pass" in base.get("signing", {}):
        warn("key_pass is stored in nkosei.toml; move it to nkosei.local.toml (git-ignored) so it is not committed")
    merged = dict(base)
    for section, values in local.items():
        if isinstance(values, dict) and isinstance(merged.get(section), dict):
            merged[section] = {**merged[section], **values}
        else:
            merged[section] = values
    return merged


def get(cfg: dict, section: str, key: str, default=None):
    value = cfg.get(section, {})
    return value.get(key, default) if isinstance(value, dict) else default
