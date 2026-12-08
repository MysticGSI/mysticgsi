import datetime
import json
import os
import re
import tempfile
import traceback
import zipfile
from pathlib import Path
from typing import ClassVar

import fsops
import tools
from tools.config import DEFAULT_PARTITIONS
from tools.image.adb import install_public_key, set_auth_mode
from tools.isa import find_cpu_features
from tools.porting import naming
from tools.porting.context import PatchContext
from tools.porting.pipeline import run as run_patches
from tools.porting.properties import SettingsProp

SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
UNSAFE_CHARS = re.compile(r"[^A-Za-z0-9._-]")


def sanitize_name(value: object, fallback: str = "unknown") -> str:
    value = UNSAFE_CHARS.sub("_", str(value)).strip("._-")
    return value[:96] or fallback


def safe_name(value: object, what: str) -> str:
    value = str(value)
    if not SAFE_NAME.match(value) or value in (".", ".."):
        raise ValueError(
            f"invalid {what}: {value!r} -- allowed: letters, digits, dot, "
            f"dash, underscore (max 64 chars)"
        )
    return value


SIZE_UNITS = ["Bytes", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB", "ZiB", "YiB"]


def bytes_to_human(b: int) -> str:
    d = ""
    s = 0

    while b >= 1024:
        remainder = b % 1024
        d = f".{remainder * 100 // 1024:02d}"
        b //= 1024
        s += 1

    return f"{b}{d} {SIZE_UNITS[s]}"


def replace_image_size(text: str, system_size: int) -> str:
    """Updates the "Raw Image Size:" line of a build summary."""
    return re.sub(
        r"Raw Image Size: [^\n<]*",
        f"Raw Image Size: {bytes_to_human(system_size)}",
        text,
    )


patches_dir = "patches"
tmp_dir = "tmp"
output_dir = "out"


class StubLogger:
    def set_progress(self, progress: int) -> None: ...

    def set_state(self, state: str) -> None: ...

    def add(self, message: str) -> None:
        print(message)


class RomPorter:
    PARTITION_NAMES: ClassVar[list[str]] = DEFAULT_PARTITIONS

    def __init__(self, rom_name: str, variant_tag: str = "") -> None:
        self.images_dir = ""
        self.logger = StubLogger()
        self.patch_context = PatchContext(
            partition_dirs={},
            image_files={},
            log=self.log,
            patches_dir=patches_dir,
        )
        # Partition -> {path in its image: SELinux label}.
        self.stock_labels: dict[str, dict[str, str]] = {}
        self.rom_name = safe_name(rom_name, "rom_name")
        self.rom_type = "auto"
        self.variant_tag = variant_tag
        self.override_rom_type = "default"
        self.is_64bit_only = False
        self.programs_32bit_only = []
        self.debloat = True
        self.no_merge = False
        # EROFS compressor; None builds ext4.
        self.erofs_format: str | None = None
        self.image_partitions = ["system"]
        self.output_images = {}
        self.avb_key = None
        self.adb_pubkey: bytes | None = None
        self.adb_insecure = False
        self.base_firmware = None
        self.work_dir = f"{tmp_dir}/{rom_name}"
        self.cpu_warning = ""

    @property
    def partition_dirs(self) -> dict[str, str]:
        return self.patch_context.partition_dirs

    @partition_dirs.setter
    def partition_dirs(self, value: dict[str, str]) -> None:
        self.patch_context.partition_dirs = value

    @property
    def image_files(self) -> dict[str, str]:
        return self.patch_context.image_files

    @image_files.setter
    def image_files(self, value: dict[str, str]) -> None:
        self.patch_context.image_files = value

    @property
    def props(self) -> dict[str, SettingsProp]:
        return self.patch_context.props

    @props.setter
    def props(self, value: dict[str, SettingsProp]) -> None:
        self.patch_context.props = value

    def log(self, message: str) -> None:
        self.logger.add(message)

    def build(self, filename: str) -> int:
        if not os.path.exists(tmp_dir):
            os.mkdir(tmp_dir)
        if not os.path.exists(self.work_dir):
            os.mkdir(self.work_dir)

        self.logger.set_progress(10)
        self.logger.set_state("extract")

        res = self._extract_firmware(os.path.abspath(filename).split("?")[0])
        if res != 0:
            self.log("Extracting firmware failed. Check logs.")
            return -1

        self.logger.set_progress(30)
        self.logger.set_state("unpack")

        res = self._unpack_partitions()
        if res != 0:
            self.log("Unpacking images failed. Check logs.")
            return -1

        self.logger.set_progress(50)
        self.logger.set_state("patch")

        res = self.patch()
        if res != 0:
            self.log("Patching failed. Check logs.")
            return -1

        self.logger.set_progress(70)
        self.logger.set_state("prepare")

        res = self.prepare()
        if res != 0:
            self.log("Preparing failed. Check logs")
            return -1

        self.logger.set_progress(90)

        res = self._create_system_image()
        if res != 0:
            self.log("Making image failed. Check logs.")
            return -1

        arch = "64-bit only" if self.is_64bit_only else "32/64-bit"
        self.output = (
            f"<b>{self.get_display_name()} ({arch})\n"
            f"Ported from {self.device_model} ({self.device_codename})\n\n"
            f"Info</b>: <pre>{self.build_info_text}</pre>"
        )

        self.logger.set_progress(100)
        self.logger.set_state("done")
        self.log("Done!")

        return 0

    def _unpack_image(self, name: str, path: str, out: str) -> int:
        fs = tools.detect_filesystem(path)
        self.log(f"Unpacking {name} ({fs})")
        rc = tools.unpack_filesystem(path, out, fs_type=fs, logger=self.log)
        if rc != 0:
            return -1
        labels = tools.read_labels(path, fs, logger=self.log)
        if labels is not None:
            self.stock_labels[name] = labels
        return 0

    def _unpack_partitions(self) -> int:
        self.partition_dirs.clear()
        self.stock_labels.clear()
        if "system" not in self.image_files:
            self.log("Firmware contains no system image")
            return -1
        for name, path in self.image_files.items():
            out = os.path.join(self.images_dir, name)
            if self._unpack_image(name, path, out) != 0:
                return -1
            self.partition_dirs[name] = out
        return 0

    def _extract_firmware(self, archive_path: str) -> int:
        self.images_dir = os.path.join(self.work_dir, "images")
        if self.base_firmware:
            base_path = os.path.abspath(os.path.expanduser(self.base_firmware))
            if Path(base_path).resolve().is_relative_to(Path(self.images_dir).resolve()):
                self.log(
                    "Previous firmware must be outside the build's images directory"
                )
                return -1
            if not os.path.exists(base_path):
                self.log(f"Previous firmware not found: {base_path}")
                return -1
        fsops.rmrf(f"{self.images_dir}")
        os.mkdir(self.images_dir)

        self.image_files.clear()
        source_images = None
        base_dir = None
        try:
            if self.base_firmware:
                source_images = {}
                if os.path.isdir(base_path):
                    # Caller supplied already-converted raw partition images.
                    source_dir = base_path
                elif os.path.isfile(base_path):
                    base_dir = tempfile.mkdtemp(
                        prefix="base_images_", dir=self.work_dir
                    )
                    self.log(
                        "Extracting previous full firmware for incremental OTA..."
                    )
                    if tools.extract_firmware(
                        archive_path=base_path,
                        output_dir=base_dir,
                        target_partitions=RomPorter.PARTITION_NAMES,
                        logger=self.log,
                    ) != 0:
                        self.log("Could not extract previous firmware")
                        return -1
                    source_dir = base_dir
                else:
                    self.log(f"Previous firmware not found: {base_path}")
                    return -1

                for part in RomPorter.PARTITION_NAMES:
                    image = os.path.join(source_dir, f"{part}.img")
                    if os.path.isfile(image):
                        source_images[part] = image
                if not source_images:
                    self.log(
                        "No raw <partition>.img files found in previous firmware"
                    )
                    return -1

            rc = tools.extract_firmware(
                archive_path=archive_path,
                output_dir=self.images_dir,
                target_partitions=RomPorter.PARTITION_NAMES,
                logger=self.log,
                source_images=source_images,
            )
        finally:
            # Never leave another full firmware's extracted images on disk.
            if base_dir:
                fsops.rmrf(base_dir)
        if rc != 0:
            self.log(f"Firmware extraction failed ({rc})")
            return -1

        for _, _, files in os.walk(self.images_dir):
            for f in files:
                partition = f.split(".")[0]
                if partition in RomPorter.PARTITION_NAMES:
                    self.image_files[partition] = os.path.join(
                        self.images_dir, f
                    )

        if "system" not in self.image_files:
            return -1

        return 0

    def get_rom_name(self) -> str:
        self.patch_context.rom_type = self.rom_type
        return naming.get_rom_name(self.patch_context)

    def get_display_name(self) -> str:
        self.patch_context.rom_type = self.rom_type
        return naming.get_display_name(self.patch_context, self.variant_tag)

    def patch(self) -> int:
        ctx = self.patch_context
        ctx.rom_type = self.rom_type
        ctx.override_rom_type = self.override_rom_type
        ctx.debloat = self.debloat
        ctx.no_merge = self.no_merge
        ctx.patches_dir = patches_dir
        try:
            ctx.resolve_partitions()
            ctx.capture_info()
            run_patches(ctx)
            if self.adb_pubkey is not None:
                install_public_key(
                    self.partition_dirs["system"], self.adb_pubkey
                )
                self.log("Installed a personal ADB public key for debugging")
            self.rom_type = ctx.rom_type
            self.device_model = ctx.info.device_model
            self.device_codename = ctx.info.device_codename
            self.android_version = ctx.info.android_version
            self.build_incremental = ctx.info.build_incremental
            self.is_64bit_only = ctx.is_64bit_only
            self.programs_32bit_only = ctx.programs_32bit_only
            self.build_info_text = ctx.build_summary()
        except Exception as e:
            traceback.print_exc()
            self.log(f"Patching failed: {type(e).__name__}: {e}")
            return -1
        return 0

    def _get_system_root(self) -> str:
        return self.patch_context.system_root()

    def prepare(self) -> int:
        self.log(
            "Keeping dynamic partitions separate.."
            if self.no_merge else "Merging dynamic partitions.."
        )
        self.image_partitions = ["system"]
        system_dir = self.partition_dirs["system"]
        # Partition -> where its root ended up in the system tree.
        placements = {}

        for i in self.image_files:
            if i in ("system", "vendor", "odm"):
                continue
            if i == "mi_ext" and self.rom_type != "hyperos":
                continue

            try:
                if self.partition_dirs[i] in (
                    f"{system_dir}/system/{i}",
                    f"{system_dir}/{i}",
                ):
                    continue

                if self.no_merge:
                    self.image_partitions.append(i)
                    continue

                if self.rom_type not in (
                    "miui",
                    "hyperos",
                    "joyui",
                    "itel",
                    "nothing",
                ) and i in ("system_ext", "product"):
                    fsops.rmrf(f"{system_dir}/system/{i}")
                    fsops.rmrf(f"{system_dir}/{i}")
                    fsops.cp_r(
                        f"{self.partition_dirs[i]}",
                        f"{system_dir}/system/{i}/",
                    )
                    fsops.symlink(f"/system/{i}", f"{system_dir}/{i}")
                    placements[i] = f"/system/{i}"
                else:
                    fsops.rmrf(f"{system_dir}/{i}")
                    fsops.cp_r(
                        f"{self.partition_dirs[i]}", f"{system_dir}/{i}"
                    )
                    placements[i] = f"/{i}"
            except Exception:
                traceback.print_exc()

                return -1

        if self.adb_pubkey is not None or self.adb_insecure:
            try:
                set_auth_mode(
                    system_dir,
                    require_auth=not self.adb_insecure,
                    separate_product=(
                        self.partition_dirs["product"]
                        if "product" in self.image_partitions
                        else None
                    ),
                )
            except (OSError, ValueError) as e:
                self.log(f"Cannot configure ADB authentication: {e}")
                return -1

        self._save_stock_labels(placements)
        for part in self.image_partitions:
            if part == "system":
                continue
            with open(
                os.path.join(self.images_dir, f"{part}_stock_labels.json"),
                "w",
                encoding="utf-8",
            ) as stream:
                json.dump(self.stock_labels.get(part, {}), stream)
        return 0

    def _save_stock_labels(self, placements: dict[str, str]) -> None:
        """
        Writes the stock labels of everything merged into the system tree,
        keyed by final path, for the image stage (and later rebuilds).
        """
        labels = dict(self.stock_labels.get("system", {}))
        for part, prefix in placements.items():
            for path, label in self.stock_labels.get(part, {}).items():
                labels[prefix if path == "/" else prefix + path] = label
        with open(
            os.path.join(self.images_dir, "stock_labels.json"),
            "w",
            encoding="utf-8",
        ) as f:
            json.dump(labels, f)

    def _warn_cpu_features(self) -> None:
        self.cpu_warning = ""
        system = self._get_system_root()
        found = {}
        for relative_path in (
            "bin/init",
            "bin/bootstrap/linker64",
            "bin/linker64",
            "bin/app_process64",
            "bin/servicemanager",
            "bin/hwservicemanager",
            "bin/surfaceflinger",
        ):
            path = os.path.join(system, relative_path)
            if not os.path.lexists(path) or fsops.islink(path):
                continue
            features = find_cpu_features(path)
            if features is None:
                self.log(
                    f"Warning: could not check CPU instructions in "
                    f"system/{relative_path}"
                )
                continue
            for feature in sorted(features):
                found.setdefault(feature, f"system/{relative_path}")
        if found:
            evidence = ", ".join(
                f"{feature} ({path})"
                for feature, path in sorted(found.items())
            )
            self.cpu_warning = (
                f"Newer ARM instructions found: {evidence}. Devices lacking "
                "these features may fail to boot; runtime CPU checks may "
                "provide fallbacks."
            )
            self.log("Warning: " + self.cpu_warning)

    def _write_image(self, output_name: str) -> int | None:
        """
        Builds and signs the prepared partitions before replacing outputs.
        Returns the signed system image size, or None.
        """
        self._warn_cpu_features()
        out_dir = os.path.join(output_dir, self.rom_name)
        os.makedirs(out_dir, exist_ok=True)

        images = {}
        sizes = {}
        image_dirs = {
            part: self.partition_dirs[part] for part in self.image_partitions
        }
        with tempfile.TemporaryDirectory(
            prefix="image-", dir=out_dir
        ) as staging:
            for part in self.image_partitions:
                source_dir = self.partition_dirs[part]
                image = os.path.join(staging, f"{part}.img")
                labels_name = (
                    "stock_labels.json" if part == "system"
                    else f"{part}_stock_labels.json"
                )
                self.logger.set_state("mke2fs")
                self.log(f"Making {part} image..")
                options = dict(
                    source_dir=source_dir,
                    output_image=image,
                    staging_dir=os.path.join(staging, part),
                    stock_labels_path=os.path.join(
                        self.images_dir, labels_name
                    ),
                    logger=self.log,
                    mount_point="/" if part == "system" else f"/{part}",
                    partition_dirs=image_dirs,
                )
                if self.erofs_format:
                    rc = tools.build_erofs_image(
                        compressor=self.erofs_format, **options
                    )
                else:
                    # Allocated blocks include the space small files need.
                    size = int(
                        fsops.disk_usage(source_dir) * 1.05
                        + 32 * 1024 * 1024
                    )
                    rc = tools.build_system_image(system_size=size, **options)
                if (
                    rc != 0
                    or not os.path.isfile(image)
                    or os.path.getsize(image) == 0
                ):
                    self.log(f"{part} image builder failed ({rc})")
                    return None
                self.logger.set_state("sign")
                if tools.sign_system_image(
                    image,
                    logger=self.log,
                    key_path=self.avb_key,
                    partition_name=part,
                ) != 0:
                    return None
                sizes[part] = os.path.getsize(image)
                suffix = f"-{part}" if self.no_merge else ""
                images[part] = f"{out_dir}/{output_name}{suffix}.img"

            for part, destination in images.items():
                os.replace(os.path.join(staging, f"{part}.img"), destination)

        self.output_name = output_name
        self.output_path = f"{out_dir}/{output_name}"
        self.output_images = images
        return sizes["system"]

    def _create_system_image(self) -> int:
        date = datetime.datetime.now().strftime("%Y%m%d")

        output_name = sanitize_name(
            f"{self.get_rom_name()}-{self.device_codename}"
            f"-{self.android_version}-{self.build_incremental}"
            f"-AB-{date}-MysticGSI"
        )
        if self.no_merge:
            output_name += "-separate"
        if self.adb_pubkey is not None:
            output_name += "-adb-debug"
        elif self.adb_insecure:
            output_name += "-adb-insecure"

        try:
            system_size = self._write_image(output_name)
            if system_size is None:
                return -1
            if self.adb_pubkey is not None:
                self.build_info_text += (
                    "ADB: authentication required; personal public key embedded\n"
                )
            elif self.adb_insecure:
                self.build_info_text += (
                    "ADB: authentication disabled; isolated local testing only\n"
                )
            if self.cpu_warning:
                self.build_info_text += (
                    f"CPU compatibility: {self.cpu_warning}\n"
                )
            if self.erofs_format:
                self.build_info_text += (
                    f"Filesystem: EROFS ({self.erofs_format})\n"
                )
            self.build_info_text += (
                f"Raw Image Size: {bytes_to_human(system_size)}\n"
            )
            if self.no_merge:
                self.build_info_text += (
                    "Separate partitions: "
                    f"{', '.join(self.image_partitions)}\n"
                )
            with open(
                os.path.join(output_dir, self.rom_name, "output.txt"), "w"
            ) as f:
                f.write(self.build_info_text)

        except Exception:
            traceback.print_exc()
            return -1

        return 0

    def rebuild(self, output_name: str) -> int | None:
        """
        Rebuilds image_partitions from the trees a previous build left in
        tmp/<rom_name>/images. Returns the system image size, or None.
        """
        self.images_dir = os.path.join(self.work_dir, "images")
        self.partition_dirs = {}
        for part in self.image_partitions:
            if part not in self.PARTITION_NAMES:
                self.log(f"Unknown image partition: {part}")
                return None
            path = os.path.join(self.images_dir, part)
            if not os.path.isdir(path):
                self.log(
                    f"No prepared {part} tree in {path}; "
                    "run a full build first"
                )
                return None
            self.partition_dirs[part] = path

        self.logger.set_progress(90)
        try:
            system_size = self._write_image(output_name)
        except Exception:
            traceback.print_exc()
            return None
        if system_size is None:
            return None

        stale_zip = f"{self.output_path}.zip"
        if os.path.exists(stale_zip):
            os.remove(stale_zip)
        self._set_recorded_size(
            os.path.join("out", self.rom_name, "output.txt"), system_size
        )
        self.logger.set_progress(100)
        self.logger.set_state("done")
        return system_size

    @staticmethod
    def _set_recorded_size(path: str, system_size: int) -> None:
        try:
            with open(path) as f:
                text = f.read()
        except OSError:
            return
        with open(path, "w") as f:
            f.write(replace_image_size(text, system_size))

    def compress_output(self) -> int:
        destination = f"{self.output_path}.zip"
        try:
            with tempfile.TemporaryDirectory(
                prefix="compress-", dir=os.path.dirname(destination)
            ) as staging:
                archive = os.path.join(staging, "image.zip")

                with zipfile.ZipFile(
                    archive,
                    "w",
                    compression=zipfile.ZIP_DEFLATED,
                    compresslevel=6,
                    allowZip64=True,
                ) as package:
                    for part, image in self.output_images.items():
                        package.write(image, arcname=f"{part}.img")

                if (
                    not os.path.isfile(archive)
                    or os.path.getsize(archive) == 0
                ):
                    return -1
                os.replace(archive, destination)
        except OSError as e:
            self.log(f"Compression failed: {e}")
            return -1
        self.log("Compressed successfully!")
        return 0
