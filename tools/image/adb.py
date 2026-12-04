"""Configure ADB authentication in a system-as-root debug image."""

import base64
import binascii
from pathlib import Path
import struct
import tempfile

import fsops

_KEY_FORMAT = struct.Struct("<II256s256sI")


def read_public_key(path: str) -> bytes:
    with Path(path).expanduser().open("rb") as stream:
        raw = stream.read(4097)
    lines = raw.strip().splitlines()
    error = "expected one ADB public key (adbkey.pub), not a private key"
    if len(raw) > 4096 or len(lines) != 1:
        raise ValueError(error)
    token = lines[0].split(maxsplit=1)[0]
    try:
        words, _, modulus, _, exponent = _KEY_FORMAT.unpack(
            base64.b64decode(token, validate=True)
        )
    except (binascii.Error, struct.error):
        raise ValueError(error) from None
    if words != 64 or not modulus[0] & 1 or exponent < 3 or not exponent & 1:
        raise ValueError(error)

    # The adbkey.pub comment may contain the host's username or hostname.
    return token + b"\n"


def install_public_key(image_root: str, public_key: bytes) -> None:
    root = Path(image_root)
    system = root / "system"
    if (
        (root / "build.prop").exists()
        or not system.is_dir()
        or system.is_symlink()
    ):
        raise ValueError("--adb-pubkey requires a system-as-root image")
    target = root / "adb_keys"
    if not target.is_symlink() and target.exists() and not target.is_file():
        raise ValueError("/adb_keys is not a regular file")

    # Pixel points /adb_keys at /product; never follow that image symlink
    # on the host. Replace the link itself inside the staged image.
    with tempfile.TemporaryDirectory(dir=root) as staging:
        key = Path(staging) / "adb_keys"
        key.write_bytes(public_key)
        key.chmod(0o644)
        key.replace(target)


def set_auth_mode(
    image_root: str,
    *,
    require_auth: bool,
    separate_product: str | None = None,
) -> None:
    root = Path(image_root)
    product = root / "product"
    if separate_product is not None:
        product = Path(separate_product)
    elif fsops.readlink(product) == "/system/product":
        if fsops.islink(root / "system"):
            raise ValueError("unexpected symlink for /system in image")
        product = root / "system" / "product"

    # init loads product props after system_ext and vendor. Do not write
    # to an external /product or guess when the ROM has no modern layout.
    etc = product / "etc"
    props = etc / "build.prop"
    if (
        any(fsops.islink(p) for p in (product, etc, props))
        or not props.is_file()
    ):
        raise ValueError(
            "the build must include a regular /product/etc/build.prop"
        )

    with props.open(encoding="utf-8", errors="surrogateescape") as stream:
        lines = [
            line
            for line in stream
            if line.split("=", 1)[0].strip() != "ro.adb.secure"
        ]
    with props.open("w", encoding="utf-8", errors="surrogateescape") as stream:
        body = "".join(lines)
        if body and not body.endswith("\n"):
            stream.write(body + "\n")
        else:
            stream.write(body)
        stream.write(f"ro.adb.secure={int(require_auth)}\n")
