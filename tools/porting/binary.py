import os
import struct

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


def _elf64_symbol_file_offset(data: bytes, symbol_name: str) -> int | None:
    if len(data) < 64 or data[:5] != b"\x7fELF\x02":
        return None

    e_phoff, e_shoff = struct.unpack_from("<QQ", data, 32)
    e_phentsize, e_phnum, e_shentsize, e_shnum = struct.unpack_from(
        "<HHHH", data, 54
    )

    loads: list[tuple[int, int, int]] = []
    for i in range(e_phnum):
        off = e_phoff + i * e_phentsize
        p_type, _, p_offset, p_vaddr, _, p_filesz, _, _ = struct.unpack_from(
            "<IIQQQQQQ", data, off
        )
        if p_type == 1:
            loads.append((p_vaddr, p_vaddr + p_filesz, p_offset))

    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh = struct.unpack_from("<IIQQQQIIQQ", data, off)
        sections.append(sh)

    target = symbol_name.encode("ascii")
    # SHT_DYNSYM (11) and SHT_SYMTAB (2)
    for sh in sections:
        sh_type, sh_offset, sh_size, sh_link, sh_entsize = (
            sh[1],
            sh[4],
            sh[5],
            sh[6],
            sh[9],
        )
        if sh_type not in (2, 11) or sh_entsize < 24 or sh_link >= len(sections):
            continue
        str_sec = sections[sh_link]
        strtab = data[str_sec[4] : str_sec[4] + str_sec[5]]
        for pos in range(sh_offset, sh_offset + sh_size, sh_entsize):
            st_name, _, _, st_shndx, st_value, _ = struct.unpack_from(
                "<IBBHQQ", data, pos
            )
            if st_shndx == 0 or st_value == 0:
                continue
            end = strtab.find(b"\x00", st_name)
            if end != -1 and strtab[st_name:end] == target:
                for start, stop, p_off in loads:
                    if start <= st_value < stop:
                        return p_off + (st_value - start)
    return None


def patch_elf_symbol(
    ctx: PatchContext, filepath: str, symbol_name: str, patch_hex: str
) -> bool:
    if not os.path.isfile(filepath):
        ctx.log(f"patch_elf_symbol: {filepath} not found")
        return False

    patch_bytes = bytes.fromhex(patch_hex)
    with open(filepath, "rb+") as file:
        data = file.read()
        offset = _elf64_symbol_file_offset(data, symbol_name)
        if offset is None or offset + len(patch_bytes) > len(data):
            ctx.log(f"patch_elf_symbol: {symbol_name} not found in {filepath}")
            return False
        file.seek(offset)
        file.write(patch_bytes)
    return True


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
