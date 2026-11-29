# MysticGSI

A tool to build a GSI (Generic System Image) from stock Android firmware.

Supported firmware: 
- full OTA zips (`payload.bin`)  
- fastboot packages  
- `super.img`, sparse images  
- `system.new.dat`  
- Samsung tars  
- Huawei `UPDATE.APP`  
- Unisoc `.pac`  
- LG `.kdz`  
- Oppo `.ozip`  
- QFIL packages  
- Sony `.sin`  
- Pixel factory images  

Partitions can be ext4, EROFS or F2FS.

## Setup

This project requires Python 3.10+.

### Automatic setup

#### macOS / Linux

On macOS, install Homebrew and Xcode Command Line Tools first.

```sh
git clone https://github.com/MysticGSI/mysticgsi.git && cd mysticgsi
./setup_host.py
```

#### Windows

Install Python 3 and Git if you haven't already. Make sure both are added to PATH.
We recommend using WinGet:

```cmd
winget install --id Python.Python.3.14 --exact --source winget
winget install --id Git.Git --exact --source winget
```

```cmd
git clone https://github.com/MysticGSI/mysticgsi.git && cd mysticgsi
python setup_host.py
```

On macOS, Debian/Ubuntu, Arch, Fedora, openSUSE and Windows, the script installs system packages and
creates `.venv`. On NixOS, it checks the development shell. Native image
tools and the Apktool JAR are bundled with the repository.

### Manual setup

Swap `requirements.txt` for `requirements-dev.txt` if you want the dev tools.
The bundled Apktool JAR needs Java; native image tools are under
`tools/bin/<platform>/<architecture>`.

<details>
<summary>macOS</summary>

```sh
xcode-select --install
brew install python@3.13 curl aria2 gpatch openssl@3 openjdk@17
export PATH="$(brew --prefix openjdk@17)/bin:$PATH"
"$(brew --prefix python@3.13)/bin/python3.13" -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

</details>

<details>
<summary>Ubuntu / Debian</summary>

```sh
sudo apt-get update
sudo apt-get install -y python3 python3-venv python3-pip curl aria2 \
    openssl patch ca-certificates libarchive-tools default-jre-headless
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

</details>

<details>
<summary>Arch</summary>

```sh
sudo pacman -Syu --needed python python-pip curl aria2 openssl patch \
    libarchive jre17-openjdk-headless
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

</details>

<details>
<summary>Fedora and others (RHEL, etc)</summary>

```sh
sudo dnf update -y
sudo dnf install -y --skip-unavailable python3 python3-pip curl aria2 openssl patch \
    ca-certificates libarchive java-openjdk-headless
python -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

</details>

<details>
<summary>openSUSE (Tumbleweed, Leap)</summary>

```sh
sudo zypper refresh
sudo zypper install -y --no-recommends python3 python3-base curl aria2 openssl patch \
    ca-certificates bsdtar 7zip erofs-utils e2fsprogs java-21-openjdk-headless
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Python is versioned on openSUSE (`python313`, `python313-base`); the `python3`
names resolve to whichever version is current. `python3 -m venv` already
bundles pip, so `python3-pip` is not needed. On Leap, use
`java-17-openjdk-headless` if `java-21-openjdk-headless` is unavailable.

</details>

<details>
<summary>NixOS</summary>

```sh
nix --extra-experimental-features 'nix-command flakes' develop
python3 cli.py build <name> <firmware> --type <type>
```

</details>

<details>
<summary>Windows</summary>

```cmd
winget install --id 7zip.7zip --exact --source winget
winget install --id aria2.aria2 --exact --source winget
winget install --id EclipseAdoptium.Temurin.26.JDK --exact --source winget
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
```

</details>



## Usage

```sh
.venv/bin/python cli.py build <name> <firmware|URL> [--type <type>] [--format <lz4|lz4hc|lzma>] [--compress]
.venv/bin/python cli.py rebuild <name> [--compress]
.venv/bin/python cli.py list
.venv/bin/python cli.py clean
```

On Windows, run from the repository root:

```cmd
.venv\Scripts\python.exe cli.py build test D:\path\to\firmware.tar
```

F2FS extraction on Windows needs a local NTFS working directory that allows
case sensitivity. Use an up-to-date Python for Windows directory permissions.

### Incremental OTA payloads (experimental)

Incremental `payload.bin` packages require a matching previous firmware build:

```sh
.venv/bin/python cli.py build myrom update.zip --base-firmware previous-full-ota.zip
```

You can also pass a directory containing already-extracted **raw, unsparsed**
`system.img`, `product.img`, etc. The extractor checks the previous image's
manifest-declared byte range against `old_partition_info`. Extra bytes after
that range are ignored, as with a padded raw partition dump. Source extents
cannot read past the declared range. Operation data/source hashes and the final
`new_partition_info` size and SHA-256 are checked when supplied by the manifest.
A mismatch aborts extraction; a failed partition does not replace its output.

Supported incremental operations: `SOURCE_COPY`, `SOURCE_BSDIFF`,
`BROTLI_BSDIFF`, and `PUFFDIFF` (BSDIFF-based PUF1), plus the normal
full-replacement, zero and discard operations. Separate salted verity hash
trees and interleaved Reed-Solomon FEC are regenerated before checking the
target partition hash. All 28 partitions in the tested Nothing OS 1.1.6 → 1.1.7
update match the independent full target OTA.

PUFFDIFF uses a small native helper. With Rust/Cargo 1.83+ installed, build it
once from the repository root:

```sh
cargo build --release --locked --manifest-path tools/puffpatch/Cargo.toml
```

Alternatively, `./setup_host.py --dev --puffdiff` installs the usual host/Python
dependencies and builds the helper. Runtime lookup also accepts `PUFFPATCH`
as an executable path or `mystic-puffpatch` on PATH. Verity/FEC and the other
operations use Python and do not require this helper.

`ZUCCHINI`, ZUCCHINI-backed PUF1 patches, and `LZ4DIFF_*` are **not** implemented
and produce an explicit error. Every partition needed for a GSI must use
supported features.
The prior firmware must match exactly: the nearest version is not sufficient.
BSDIFF/PUFFDIFF operations buffer their source, patch streams, and result;
very large operations can require substantial RAM.

See [real OTA validation and reproduction steps](docs/incremental-ota-testing.md).

### Commands

```sh
build - Build a new ROM image
rebuild - Rebuild an existing ROM image
list - List all builds
clean - Clean up all builds
```

### Command-line options

```sh
name - Name of the build
firmware or URL - Path to the firmware or URL to download it from
--type <type> - ROM type; default is auto (use an explicit type if detection fails)
--base-firmware <path> - Matching previous full firmware or raw image directory
--compress - Compress the output image into a ZIP
--add <tag> - Add a tag to the build name
--no-debloat - Keep the apps the patch set would otherwise remove
--no-merge - Build separate images instead of merging partitions into system
--format <lz4|lz4hc|lzma> - Build EROFS with this compressor instead of ext4
--avb-key /path/to/key.pem - Sign with the specified RSA private key
```

By default, an image is signed with AOSP's AVB RSA-2048 test key. You can pass `--avb-key /path/to/key.pem` to sign with your own RSA private key.

To keep separate system and product partitions:

```sh
.venv/bin/python cli.py build lg firmware.kdz --no-merge --compress
```

This writes `*-system.img`, `*-product.img`, and images for any other partitions
normally merged into system. Partitions already inside system stay there.
The ZIP contains each image as `<partition>.img`; `rebuild` keeps this layout.
These images require a device that mounts the separate partitions.

By default, images are ext4. `--format` builds EROFS instead, typically
30-50% smaller: lz4hc saves less than lzma but reads faster on the device.
The target device's kernel and fstab must support EROFS, and lzma needs
`CONFIG_EROFS_FS_ZIP_LZMA`. `rebuild` keeps the format of the original build.

Example:

```sh
.venv/bin/python cli.py build raven \
    https://dl.google.com/dl/android/aosp/raven-up1a.231105.003-factory-76a795d5.zip \
    --type pixel --compress
```

## Development

See [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request.

```sh
.venv/bin/ruff check .
.venv/bin/python -m unittest discover -s tests -v
```

Patch files of 50 MiB or more are stored xz-compressed (`<name>.xz`) and unpacked during builds. After adding one, run `./tools/assets.py pack` and commit the `.xz` files (or `.xz.000`, `.xz.001`, ... for split archives).  

`./tools/assets.py status` shows what's packed.

## License

Apache License 2.0, see [LICENSE](LICENSE). Bundled avbtool is MIT-licensed;
see [tools/avb/LICENSE](tools/avb/LICENSE). Third-party files under `patches/`
have separate terms; see [NOTICE](NOTICE).
