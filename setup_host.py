#!/usr/bin/env python3

from pathlib import Path
import argparse
import os
import platform
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
MIN_PYTHON = (3, 10)


BREW_PACKAGES = [
    "python@3.13",
    "curl",
    "aria2",
    "gpatch",
    "openssl@3",
    "openjdk@17",
]

APT_PACKAGES = [
    "python3",
    "python3-venv",
    "python3-pip",
    "curl",
    "aria2",
    "openssl",
    "patch",
    "ca-certificates",
    "libarchive-tools",
]

PACMAN_PACKAGES = [
    "python",
    "python-pip",
    "curl",
    "aria2",
    "openssl",
    "patch",
    "libarchive",
]

WINGET_PACKAGES = [
    "7zip.7zip",
    "aria2.aria2",
    "EclipseAdoptium.Temurin.26.JDK",
]

DNF_PACKAGES = [
    "python3",
    "python3-pip",
    "curl",
    "aria2",
    "openssl",
    "patch",
    "ca-certificates",
    "libarchive",
    "java-openjdk-headless"
]

# openSUSE splits libarchive (bsdtar), 7-Zip and erofs-utils into their own
# packages, and python3 -m venv ships pip through ensurepip, so python3-pip is
# not needed here.
ZYPPER_PACKAGES = [
    "python3",
    "python3-base",
    "curl",
    "aria2",
    "openssl",
    "patch",
    "ca-certificates",
    "bsdtar",
    "7zip",
    "erofs-utils",
    "e2fsprogs",
]


def as_root(cmd):
    if os.getuid() != 0:
        root_command = shutil.which("sudo") or shutil.which("doas")
        if not root_command:
            raise RuntimeError("sudo or doas is required to install packages")
        cmd = [root_command, *cmd]
    subprocess.run(cmd, check=True)


def setup_macos(dev):
    if not shutil.which("brew"):
        raise RuntimeError("install Homebrew first: https://brew.sh")

    print("Installing Homebrew packages")
    subprocess.run(["brew", "install", *BREW_PACKAGES], check=True)

    prefix = subprocess.run(
        ["brew", "--prefix", "python@3.13"], capture_output=True, text=True, check=True
    )
    make_venv(Path(prefix.stdout.strip()) / "bin/python3.13", dev)


def setup_debian(dev):
    print("Installing apt packages")
    as_root(["apt-get", "update"])
    as_root(["apt-get", "install", "-y", *APT_PACKAGES])
    if not shutil.which("java"):
        print("Java not found. Installing default-jre-headless")
        as_root(["apt-get", "install", "-y", "default-jre-headless"])
    make_venv("python3", dev)


def setup_arch(dev):
    print("Installing pacman packages")
    as_root(["pacman", "-Syu", "--needed", *PACMAN_PACKAGES])
    if not shutil.which("java"):
        print("Java not found. Installing jre17-openjdk-headless")
        as_root(["pacman", "-S", "--needed", "jre17-openjdk-headless"])
    make_venv("python", dev)


def setup_nixos():
    print("Building the Nix dev shell")
    subprocess.run(
        [
            "nix",
            "--extra-experimental-features",
            "nix-command flakes",
            "develop",
            str(ROOT),
            "--command",
            "python3",
            "-c",
            "import tools",
        ],
        cwd=ROOT,
        check=True,
    )
    print("Done. Enter the environment with: nix develop")
    print("Then run builds with: python3 cli.py build <name> <firmware>")


def setup_windows(dev):
    if not shutil.which("winget"):
        raise RuntimeError("install App Installer first to get winget")

    print("Installing winget packages")
    for package in WINGET_PACKAGES:
        result = subprocess.run(
            [
                "winget", "install", "--id", package,
                "--exact", "--source", "winget",
            ],
        )
        if (result.returncode & 0xFFFFFFFF) not in (0, 0x8A15002B):
            result.check_returncode()
    make_venv(sys.executable, dev)


def setup_fedora(dev):
    print("Installing dnf packages")
    as_root(["dnf", "update", "-y"])
    as_root(["dnf", "install", "-y", "--skip-unavailable", *DNF_PACKAGES])
    if not shutil.which("java"):
        print("Java not found. Installing java-openjdk-headless")
        as_root(["dnf", "install", "-y", "java-openjdk-headless"])
    make_venv("python3", dev)


def zypper_install(packages):
    # zypper aborts the whole transaction when one name does not resolve, so
    # retry one by one and let the rest through.
    try:
        as_root(
            [
                "zypper", "--non-interactive", "install", "--no-recommends",
                *packages,
            ]
        )
        return
    except subprocess.CalledProcessError:
        print("Package set failed, retrying individually")

    missing = []
    for package in packages:
        try:
            as_root(
                [
                    "zypper", "--non-interactive", "install", "--no-recommends",
                    package,
                ]
            )
        except subprocess.CalledProcessError:
            missing.append(package)
    if missing:
        print("Could not install: " + ", ".join(missing))


def setup_opensuse(dev):
    print("Installing zypper packages")
    as_root(["zypper", "--non-interactive", "refresh"])
    zypper_install(ZYPPER_PACKAGES)
    if not shutil.which("java"):
        for package in ("java-21-openjdk-headless", "java-17-openjdk-headless"):
            print(f"Java not found. Installing {package}")
            zypper_install([package])
            if shutil.which("java"):
                break
    make_venv("python3", dev)


def check_distro():
    release = {}
    with open("/etc/os-release", encoding="utf-8") as source:
        for line in source:
            key, separator, value = line.strip().partition("=")
            if separator:
                release[key] = value.strip('"\'')

    distros = {release.get("ID", ""), *release.get("ID_LIKE", "").split()}
    if distros & {"debian", "ubuntu"}:
        return "debian"
    if "arch" in distros:
        return "arch"
    if "nixos" in distros:
        return "nixos"
    if "fedora" in distros:
        return "fedora"
    if distros & {"opensuse", "suse"} or any(
        d.startswith("opensuse") for d in distros
    ):
        return "opensuse"
    raise RuntimeError("Unsupported Linux distro")


def make_venv(python, dev):
    version = subprocess.run(
        [str(python), "-c", "import sys; print(*sys.version_info[:2])"],
        capture_output=True,
        text=True,
        check=True,
    )
    if tuple(map(int, version.stdout.split())) < MIN_PYTHON:
        raise RuntimeError("Python 3.10 or newer is required")

    venv = ROOT / ".venv"
    venv_python = venv / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python"
    )
    requirements = ROOT / ("requirements-dev.txt" if dev else "requirements.txt")

    subprocess.run([str(python), "-m", "venv", str(venv)], check=True)
    subprocess.run(
        [str(venv_python), "-m", "pip", "install", "-r", str(requirements)],
        check=True,
    )
    print(f"Done. Build a GSI with: {venv_python} cli.py build <name> <firmware>")


def build_puffpatch():
    cargo = shutil.which("cargo")
    if not cargo:
        raise RuntimeError(
            "PUFFDIFF needs Rust/Cargo. Install Rust from https://rustup.rs, "
            "then rerun setup_host.py --puffdiff"
        )
    subprocess.run(
        [
            cargo,
            "build",
            "--release",
            "--locked",
            "--manifest-path",
            str(ROOT / "tools/puffpatch/Cargo.toml"),
            "--target-dir",
            str(ROOT / "tools/puffpatch/target"),
        ],
        cwd=ROOT,
        check=True,
    )



def main():
    parser = argparse.ArgumentParser(
        description="Install MysticGSI dependencies"
    )
    parser.add_argument("--dev", action="store_true")
    parser.add_argument(
        "--puffdiff",
        action="store_true",
        help="also build the PUFFDIFF helper (requires Rust/Cargo)",
    )
    args = parser.parse_args()
    dev = args.dev

    system = platform.system()
    if system == "Darwin":
        setup_macos(dev)
    elif system == "Linux":
        distro = check_distro()
        if distro == "debian":
            setup_debian(dev)
        elif distro == "arch":
            setup_arch(dev)
        elif distro == "nixos":
            setup_nixos()
        elif distro == "fedora":
            setup_fedora(dev)
        elif distro == "opensuse":
            setup_opensuse(dev)
    elif system == "Windows":
        setup_windows(dev)
    else:
        raise RuntimeError(f"Unsupported OS: {system}")
    if args.puffdiff:
        build_puffpatch()


if __name__ == "__main__":
    main()
