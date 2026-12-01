import os

from .context import PatchContext


def hexpatch(
    ctx: PatchContext, filepath: str, original: str, patched: str
) -> None:
    if not os.path.exists(filepath):
        ctx.log(f"hexpatch: {filepath} not found")
        return

    with open(filepath, "rb+") as file:
        data = file.read().hex().upper()
        data = data.replace(original.upper(), patched.upper())

        file.seek(0)
        file.write(bytes.fromhex(data))
        file.truncate()


def patch_init(ctx: PatchContext) -> None:
    system = ctx.system_root()
    init_path = os.path.join(system, "bin", "init")

    # security_setenforce(1) -> security_setenforce(0): permissive SELinux
    hexpatch(
        ctx,
        init_path,
        "1F0400710001005420008052",
        "1F0400710001005400008052",
    )
    # Android 17 / OxygenOS 17 init:
    # tbnz w8, #0, ...; mov w0, w22 -> nop; mov w0, #0 before setenforce
    hexpatch(
        ctx,
        init_path,
        "BF060071E8079F1A0801164A08010037E003162A",
        "BF060071E8079F1A0801164A1F2003D500008052",
    )
