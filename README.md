<div align="center">

# nkosei

[![Python Version](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/platform-Android%20%7C%20Termux-orange.svg)](https://termux.dev)

Compiles, packages, and signs Android APKs directly on Android via Termux. No host machine, JDK, Android Studio, or desktop SDK required.

Fork of [farhaanaliii/kosei](https://github.com/farhaanaliii/kosei).

</div>

## Changes from `kosei`

- **APK install fallback in `nkosei run`:** When `pm install` fails or isn't permitted, copies the APK to `/sdcard/Download/.nkosei_tmp.apk` (overwritten on each run) before invoking `termux-open`, avoiding *"There was a problem parsing the package"* errors from Termux `FileProvider` streams. Falls back to the original APK path with a warning if `/sdcard/Download` isn't accessible or copying fails (e.g. before running `termux-setup-storage`).

## Build Pipeline

```text
resolve deps      ->  app/libs/*.jar|aar + Maven coordinates from nkosei.toml (cached in ~/.nkosei/cache)
aapt2 compile     ->  res/ (app + AARs) into .flat files
aapt2 link        ->  .flat + manifest -> unsigned .apk + R.java (+ R for AAR packages)
BuildConfig.java  ->  generated (DEBUG, APPLICATION_ID, VERSION_CODE, VERSION_NAME, BUILD_TYPE)
ecj (dalvikvm)    ->  .java -> .class
d8 (dalvikvm)     ->  .class + dependency jars -> classes.dex (+ classes2.dex ... automatically)
python            ->  add dex + native libs, align (4 B / 16 KiB for .so), sign v1 + v2
```

Every stage is skipped when its inputs are unchanged. Deleted or renamed sources never leave stale classes behind.

## Requirements

- **Termux** (F-Droid or GitHub release)
- **Python >= 3.11** (`pkg install python`; stdlib only, no extra Python packages needed)
- **aapt2** (`pkg install aapt2`)
- **dalvikvm** *(built into Android)*
- **Toolchain** in `~/.nkosei/toolchain/` (downloaded via `nkosei setup`)
- **termux-tools** (`pkg install termux-tools`) + `termux-setup-storage` *(recommended for `nkosei run` system installer fallback)*
- **openssl-tool** (`pkg install openssl-tool`) *(only if your release signing key is password-protected or to generate/inspect keys)*

`zipalign`, `apksigner`, `keytool`, and OpenJDK are **not** needed: alignment and RSA v1 + v2 APK signing are implemented in pure Python, and Java/DEX compilation runs directly on Android's `dalvikvm`.

## Install

```bash
git clone https://github.com/pikri69/nkosei.git
cd nkosei

# Using uv (recommended)
uv venv && uv pip install -e .

# Or using standard venv
python -m venv .venv && .venv/bin/pip install -e .

# Download toolchain & verify environment
nkosei setup
nkosei doctor
```

> **Tip:** Add `export PATH="/path/to/nkosei/.venv/bin:$PATH"` to your `~/.bashrc` or `~/.zshrc` so `nkosei` is available everywhere.

## Usage

```bash
nkosei new Hello -p com.mycompany.hello -d ./projects
nkosei new Hello -t mytemplate        # use custom template (name in ~/.nkosei/templates or path)
nkosei build ./projects/Hello          # debug APK, signed with debug.pk8
nkosei build [project] --release       # release APK, signed with [signing] from nkosei.toml / nkosei.local.toml
nkosei run [project] [--release]       # build, install (via pm or system installer), and launch
nkosei clean [project]                 # remove build/ directory (keeps built .apk files in project root)
nkosei setup [-f]                      # download (or force-redownload) toolchain files
nkosei doctor                          # check all required and optional dependencies
nkosei --version                       # print installed version
```

`nkosei new` also accepts positional arguments: `nkosei new <name> [package] [directory]`. If omitted, the package name defaults to `com.example.<name>`.

Add `-v` / `--verbose` to any subcommand to print every executed subprocess and its output. The most recent build is always logged to `build/build.log`.

**Outputs:**
- `build/<App>_unsigned.apk`
- `build/<App>_aligned.apk`
- `<App>_v<versionName>.apk` in the project root

### Custom Templates

Pass `-t` / `--template` with a template name from `~/.nkosei/templates/` (or `$NKOSEI_HOME/templates/`), the built-in `default`, or a directory path. When creating a project:

- `app/src/main/java/package/` is moved to match the chosen package path.
- `{package_name}` and `{app_name}` are replaced across text files in the template.
- `nkosei.toml` and `.gitignore` (ignoring `build/`, `*.apk`, and `nkosei.local.toml`) are created if the template doesn't already include them.

## Project Layout

```text
MyApp/
├── app/
│   ├── libs/                       # local .jar and .aar dependencies
│   └── src/main/
│       ├── AndroidManifest.xml
│       ├── java/                   # Java sources (custom BuildConfig.java skips auto-generation)
│       ├── res/                    # Android resources
│       ├── assets/                 # optional raw assets
│       └── jniLibs/<abi>/*.so      # optional native libs (16 KiB aligned; overrides AAR jni/)
├── nkosei.toml                     # optional project config
├── nkosei.local.toml               # optional local overrides (git-ignored)
├── build/                          # intermediates, stage cache, build.log
└── <App>_v<versionName>.apk        # final signed APK
```

## Configuration (`nkosei.toml` & `nkosei.local.toml`)

Both files are optional and live in the project root. `nkosei.local.toml` overrides `nkosei.toml` section-by-section and should be added to `.gitignore` to keep secrets like `key_pass` out of version control.

```toml
[app]
name = "My App"              # optional; defaults to @string/app_name or folder name
version_code = 1
version_name = "1.0"
min_sdk = 24
target_sdk = 34

[build]
java_version = "1.8"         # default Java source/target version (set "" for ecj's own default)

[dependencies]
maven = ["androidx.appcompat:appcompat:1.6.1"]

[signing]                    # used only when --release is passed
key = "~/.nkosei/toolchain/release_key.pk8"       # PKCS#8 DER (or unencrypted PEM) RSA key
cert = "~/.nkosei/toolchain/release_key.x509.pem" # X.509 PEM certificate
key_pass_env = "NKOSEI_KEY_PASS"                  # env var checked for encrypted keys
```

Put your local key password in `nkosei.local.toml`:

```toml
[signing]
key_pass = "your-key-password"
```

- `version_code`, `version_name`, `min_sdk`, and `target_sdk` fall back to `AndroidManifest.xml`, then `1`, `"1.0"`, `24`, and `34`.
- Relative `key` and `cert` paths are resolved from the project root (`~` is expanded). Only RSA keys are supported.
- For encrypted PKCS#8 DER keys, password lookup order is: env var (`key_pass_env`, default `NKOSEI_KEY_PASS`), then `key_pass` in `nkosei.local.toml`, then an interactive prompt (when stdin is a TTY). Setting `key_pass` in `nkosei.toml` prints a warning.

### Generating & Verifying a Release Key (No `keytool` Needed)

```bash
# Generate self-signed X.509 certificate + private key
openssl req -x509 -newkey rsa:2048 -keyout release_key.pem -out release_key.x509.pem -days 10000 -subj "/CN=Your Name"

# Convert private key to unencrypted PKCS#8 DER (or omit -nocrypt to encrypt with a password)
openssl pkcs8 -topk8 -nocrypt -outform DER -in release_key.pem -out release_key.pk8

# Verify which certificate signed a built APK
python -c 'import zipfile, subprocess; data = zipfile.ZipFile("App_v1.0.apk").read("META-INF/CERT.RSA"); subprocess.run(["openssl", "pkcs7", "-inform", "DER", "-print_certs", "-noout"], input=data)'
```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `NKOSEI_HOME` | `~/.nkosei` | Base directory for `toolchain/`, `templates/`, and `cache/` |
| `NKOSEI_TOOLCHAIN_URL` | Upstream `v0.1.0` release | Custom base URL hosting `toolchain.tar.gz`, individual files, and `checksums.sha256` |
| `NKOSEI_MAVEN_REPOS` | Google Maven, Maven Central | Comma-separated list of Maven repository URLs |
| `NKOSEI_KEY_PASS` | *(unset)* | Default env var for decrypting an encrypted PKCS#8 release key (overridable via `key_pass_env`) |

## Dependencies

- `app/libs/*.jar` and `app/libs/*.aar` are picked up automatically.
- `maven = [...]` resolves transitive dependencies from POMs (Google Maven, then Maven Central). Highest version wins; `test`, `provided`, `system`, and `optional` scopes are skipped.
- **AARs:** `classes.jar`, `libs/*.jar`, `res/`, `assets/`, and `jni/` native libraries (aligned to 16 KiB) are merged automatically. Resources use `--auto-add-overlay` so app resources override AAR resources, `R.java` is generated for each AAR package, and project `app/src/main/jniLibs/` overrides AAR `jni/` libraries. **AndroidManifest.xml files inside AARs are not merged**, so copy any required permissions, services, or activities into your own manifest.
- **Not supported:** Gradle-only module metadata (certain `-android` / KMP artifacts), BOM imports, Kotlin sources, and annotation processors.

## Toolchain (`~/.nkosei/toolchain/`)

| File | Purpose |
|---|---|
| `android.jar` | Android framework resources for `aapt2 link -I` |
| `android.classes.jar` | Android framework classes for `ecj` and `d8 --lib` |
| `ecj.jar` | Eclipse Java Compiler run on `dalvikvm` (an executable `ecj18` wrapper in `toolchain/` is used instead if present) |
| `d8.dex` | Android D8 dexer run on `dalvikvm` |
| `debug.pk8`, `debug.x509.pem` | Default debug signing keypair |
| `lambda-stubs.jar` *(optional)* | Allows `ecj` to compile Java 8 lambdas against `android.jar` |

`nkosei setup` downloads `toolchain.tar.gz` (or missing individual files) and verifies SHA-256 checksums against `checksums.sha256`.

## Credits

- Original project by [Farhan Ali](https://github.com/farhaanaliii) ([farhaanaliii/kosei](https://github.com/farhaanaliii/kosei)).
- Fork maintained by [pikri69](https://github.com/pikri69).
