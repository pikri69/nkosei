def doctor() -> bool:
    from .dalvikvm import find_vm
    from .util import KoseiError

    ok = True

    def line(good: bool, text: str, required: bool = True) -> None:
        nonlocal ok
        mark = "ok" if good else ("MISSING" if required else "optional")
        print(f"  [{mark:>8}] {text}")
        if required and not good:
            ok = False

    print("nkosei doctor")
    line(sys.version_info >= (3, 11), f"python {sys.version.split()[0]} (needs 3.11+ for nkosei.toml)")
    line(bool(shutil.which("aapt2")), "aapt2          (pkg install aapt2)")
    try:
        line(True, f"dalvikvm       {find_vm()}")
    except KoseiError:
        line(False, "dalvikvm       (must run on Android)")
    for name in DEPENDENCIES:
        line((TOOLCHAIN / name).exists(), f"toolchain/{name}")
    for name in OPTIONAL_DEPENDENCIES:
        line((TOOLCHAIN / name).exists(), f"toolchain/{name}", required=False)
    line(bool(shutil.which("openssl")), "openssl        (only for encrypted signing keys)", required=False)
    print("all good" if ok else "problems found - see MISSING above")
    return ok
