import glob
import io
import os
import re
import tempfile
import zipfile

import fsops
from tools.fs.ext4 import Ext4Error, Ext4Filesystem

from ..binary import hexpatch, patch_elf_symbol
from ..context import PatchContext
from ..framework import edit_framework

# OnePlus 15 (24863) hardware-specific overlays and feature flags that break
# display geometry, haptics, or VRR on generic GSI target devices.
_OP15_DISPLAY_OVERLAYS = (
    "android_framework_res_overlay.display.product.24863.apk",
    "oplus_framework_res_overlay.display.product.24863.apk",
)

_DISABLE_FEATURES_BY_FILE = {
    "etc/permissions/oplus.product.display_features.xml": (
        "oplus.software.display.origin_roundcorner_support",
        "oplus.software.display.screen_select",
    ),
    "etc/permissions/oplus.feature.android.xml": (
        "oplus.software.vibrator_qcom_lmvibrator",
        "oplus.software.vibrator_lmvibrator",
        "oplus.software.vibrator_richctap",
        "oplus.hardware.vibrator_oplus_v1",
        "oplus.software.vibration_keyboard_convert",
        "oplus.hardware.vibrator_xlinear_type",
        "oplus.hardware.vibrator_style_switch",
        "oplus.software.vibrator_luxunvibrator",
    ),
    "etc/permissions/com.oppo.features_allnet_android.xml": (
        "oplus.software.vibrator_qcom_lmvibrator",
    ),
    "etc/permissions/oplus.product.feature_multimedia_unique.xml": (
        "oplus.software.audio.haptic_channel_support",
        "oplus.software.haptic_vibrator_v1.support",
        "oplus.software.video.sr_support",
        "oplus.software.video.osie_support",
    ),
}

_DISABLE_STD_FEATURES_BY_FILE = {
    "etc/permissions/oplus.product.feature_video_unique.xml": (
        "oplus.software.video.sr_support",
        "oplus.software.video.osie_support",
    ),
}

_OPLUS_PERF_INIT_HAL_SYM = (
    "_ZN6vendor5oplus8hardware11performance"
    "26OplusPerformanceController7initHalEv"
)

_STRIP_PROP_PREFIXES = (
    "persist.sys.force_sw_gles=",
    "dalvik.vm.heapsize=",
    "ro.sf.lcd_density=",
    "ro.oplus.sys.unirender.composeuni.enable=",
    "persist.sys.unirender.composeuni.enable=",
    "persist.sys.altair.composeuni.enable=",
    "ro.display.underscreen.lightsensor.",
    "ro.oplus.haptic.lra_",
    "ro.audio.spatializer_type=",
    "ro.audio.ihaladaptervendorextension_enabled=",
    "ro.oplus.audio.effect.type=",
    "ro.oplus.audio.product.para=",
    "ro.oplus.audio.holo_audio_version=",
    "ro.oplus.audio.support.stepless_volume=",
    "ro.oplus.audio.aidl_volume=",
)

_COLOR_MODE_THROW_RE = re.compile(
    r"^(    :cond_\d+\n)"
    r"    new-instance v0, Ljava/lang/IllegalArgumentException;\n"
    r".*?"
    r'    const-string v2, "Invalid colorMode: "\n'
    r".*?"
    r"    throw v0\n"
    r"(\.end method)",
    re.M | re.S,
)

_WAIT_FOR_SERVICE = (
    "Landroid/os/ServiceManager;->waitForService"
    "(Ljava/lang/String;)Landroid/os/IBinder;"
)
_CHECK_SERVICE = (
    "Landroid/os/ServiceManager;->checkService"
    "(Ljava/lang/String;)Landroid/os/IBinder;"
)
_KEEP_WAIT_SERVICES = {"installd", "cotaservice"}


def get_display_name(ctx: PatchContext) -> str | None:
    version = ctx.partition_prop("system").get_value(
        "ro.build.version.oplusrom"
    )
    if not version:
        return None
    version = version.split("V")[1]
    names = {
        "coloros": "ColorOS",
        "realmeui": "RealmeUI",
        "oxygenos": "OxygenOS",
    }
    return f"{names[ctx.rom_type]} [{version}]"


def patch_binder_monitor(ctx: PatchContext) -> None:
    system_ext = ctx.partition_dirs.get("system_ext")
    if not system_ext:
        ctx.log("Skipping oplus binder monitor patch: no system_ext")
        return

    path = os.path.join(system_ext, "lib64", "liboplusbindermonitor.so")

    # cbnz x20, #0x18; mov w0, #0x40  ->  mov w0, #0x38
    # (purpose of the patch is no longer known)

    hexpatch(ctx, path, "D40000B500088052", "D40000B500078052")


def _patch_surfaceflinger_hwc(ctx: PatchContext) -> None:
    # OxygenOS 17 surfaceflinger sends an OPPO-specific HIDL HWC command
    # (0x8000000) that standard composer@2.4 HALs reject with BAD_PARAMETER,
    # leaving the display stuck on splash. Return early from that helper.
    sf = os.path.join(ctx.system_root(), "bin", "surfaceflinger")
    hexpatch(
        ctx,
        sf,
        "3F2303D5FD7BBEA9F44F01A9FD030091F303012A41008052F40300AAEB170094",
        "C0035FD6FD7BBEA9F44F01A9FD030091F303012A41008052F40300AAEB170094",
    )


def _patch_inputflinger_powerkey(ctx: PatchContext) -> None:
    # android::saupwkProcessKey in lib_inputflingerEx.so blocks InputReader
    # for ~75s on every KEY_POWER press calling AServiceManager_getService for
    # OPPO's absent IOplusProject HAL, triggering Watchdog soft-reboots.
    system_ext = ctx.partition_dirs.get("system_ext")
    if not system_ext:
        return
    path = os.path.join(system_ext, "lib64", "lib_inputflingerEx.so")
    hexpatch(
        ctx,
        path,
        "3F2303D5FF8301D1FD7B03A9F52300F9F44F05A9FDC30091",
        "C0035FD6FF8301D1FD7B03A9F52300F9F44F05A9FDC30091",
    )


def _ensure_zygote_and_mediaserver(ctx: PatchContext) -> None:
    system = ctx.system_root()
    init_hw = os.path.join(system, "etc", "init", "hw")
    z64 = os.path.join(init_hw, "init.zygote64.rc")
    z64_32 = os.path.join(init_hw, "init.zygote64_32.rc")
    if os.path.isfile(z64) and not os.path.exists(z64_32):
        fsops.copy_file(z64, z64_32)

    ms64 = os.path.join(system, "bin", "mediaserver64")
    ms = os.path.join(system, "bin", "mediaserver")
    if os.path.isfile(ms64) and not os.path.lexists(ms):
        fsops.symlink("/system/bin/mediaserver64", ms)


def _patch_oplus_performance_hal(ctx: PatchContext) -> None:
    # OplusPerformanceController::initHal() calls blocking
    # AServiceManager_getService("vendor.oplus.hardware.performance.IPerformance/default")
    # without caching failure, stalling mediaserver/audioserver/livepicker by
    # 5-15s on every ringtone, audio track, or video codec start on non-Oplus
    # vendors. Patch initHal() to immediately return false (mov w0, #0; ret).
    system = ctx.system_root()
    targets = [
        os.path.join(system, "lib64", "liboplusvideoboostservice.so"),
        os.path.join(system, "lib64", "oplus_performance_shared.so"),
    ]
    system_ext = ctx.partition_dirs.get("system_ext")
    if system_ext:
        targets.append(
            os.path.join(system_ext, "lib64", "libaudioclientextimpl.so")
        )
    for path in targets:
        patch_elf_symbol(ctx, path, _OPLUS_PERF_INIT_HAL_SYM, "00008052C0035FD6")


# Kernel 4.14 (Xiaomi Mi A3 / laurel_sprout) compatibility patches for Android 17
# com.android.tethering APEX binaries. Generated at build time from the ROM's own
# tethering APEX and bind-mounted only on ro.product.vendor.device=laurel_sprout
# via init.laurel_sprout.rc so newer-kernel GSI targets remain untouched.
_LAUREL_BPF_HEXPATCHES = {
    "bin/netbpfload": (
        "bin/netbpfload_laurel",
        0o755,
        (
            # Skip fstat().st_dev check ("file %s is on device %llu, while we are on
            # device %llu") which fails only because netbpfload is bind-mounted from
            # /system rather than residing on the /apex/com.android.tethering block dev.
            (
                "258340f99f0005eb41210054e11b40f93ffc00f1",
                "258340f99f0005eb1f2003d5e11b40f93ffc00f1",
            ),
            # Bypass hardcoded Android V+/25Q2/25Q4/26Q3 minimum kernel & LTS version
            # checks (4.19/5.4/5.10/5.15) while keeping all real BPF/BTF checks intact.
            (
                "bf2303d5c0035fd6690800d01f4910712971443948010054",
                "bf2303d5c0035fd6730800d0cb0000142971443948010054",
            ),
        ),
        None,
    ),
    "lib64/libnetd_updatable.so": (
        "lib64/libnetd_updatable_laurel.so",
        0o644,
        (
            # Bypass kernel < 4.19 and < 5.4 version gates in libnetd_updatable
            (
                "780000f01f491071c808005408b3403988080036",
                "780000f01f4910714600001408b3403988080036",
            ),
            (
                "687e12531f010571e81c0054680000f008714039",
                "687e12531f010571e7000014680000f008714039",
            ),
            # Skip 4.19+ cgroup_skb (prog_netd_{egress,ingress}_stats) attach & self-test;
            # 4.14 uses the loaded xtbpf, schedact_ingress_account, and cgroupsock progs.
            (
                "e0030391e60a009400e4006fc0ffffb000e43291",
                "e0030391e60a009438050014c0ffffb000e43291",
            ),
        ),
        None,
    ),
    "lib64/libservice-connectivity.so": (
        "lib64/libservice-connectivity_laurel.so",
        0o644,
        (
            # Ignore missing 5.8+ map_netd_local_net_note_op_ringbuf in
            # LocalNetEventHandler::GetRingbuf() instead of aborting system_server.
            (
                "e0000094e82340b9e8010035480000b008fd42f9",
                "e0000094e82340b91f2003d5480000b008fd42f9",
            ),
        ),
        # Stub LoopbackEventHandler::Start() -> return 0 (no 5.8+ netd ringbuf map)
        "_ZN7android3net12eventpolling20LoopbackEventHandler5StartEv",
    ),
}


def _extract_tethering_apex_payload(apex_path: str, out_img: str) -> bool:
    try:
        with zipfile.ZipFile(apex_path, "r") as zf:
            names = set(zf.namelist())
            if "apex_payload.img" in names:
                with zf.open("apex_payload.img") as src, open(out_img, "wb") as dst:
                    dst.write(src.read())
                return True
            if "original_apex" in names:
                with zipfile.ZipFile(io.BytesIO(zf.read("original_apex")), "r") as inner:
                    if "apex_payload.img" not in inner.namelist():
                        return False
                    with inner.open("apex_payload.img") as src, open(out_img, "wb") as dst:
                        dst.write(src.read())
                    return True
    except (OSError, zipfile.BadZipFile):
        return False
    return False


def _prepare_laurel_bpf_compat(ctx: PatchContext) -> None:
    system = ctx.system_root()
    apex_dir = os.path.join(system, "apex")
    candidates = sorted(
        glob.glob(os.path.join(apex_dir, "*android.tethering*.apex"))
    )
    if not candidates:
        return

    with tempfile.TemporaryDirectory(prefix="tethering_bpf_") as tmp:
        payload_img = os.path.join(tmp, "apex_payload.img")
        if not _extract_tethering_apex_payload(candidates[0], payload_img):
            return

        staged: list[tuple[str, str, int]] = []
        try:
            with Ext4Filesystem(payload_img) as ext4:
                for apex_rel, (sys_rel, mode, patches, stub_sym) in (
                    _LAUREL_BPF_HEXPATCHES.items()
                ):
                    inode = ext4.lookup(apex_rel)
                    if not inode or not inode.is_file:
                        return
                    tmp_bin = os.path.join(tmp, os.path.basename(sys_rel))
                    with open(tmp_bin, "wb") as out_f:
                        ext4.write_file(inode, out_f)
                    with open(tmp_bin, "rb") as chk_f:
                        raw = chk_f.read()
                    for old_hex, _ in patches:
                        if bytes.fromhex(old_hex) not in raw:
                            return
                    for old_hex, new_hex in patches:
                        hexpatch(ctx, tmp_bin, old_hex, new_hex)
                    if stub_sym and not patch_elf_symbol(
                        ctx, tmp_bin, stub_sym, "00008052c0035fd6"
                    ):
                        return
                    staged.append((tmp_bin, os.path.join(system, sys_rel), mode))
        except (OSError, Ext4Error):
            return

        for src_path, dst_path, mode in staged:
            os.makedirs(os.path.dirname(dst_path), exist_ok=True)
            fsops.copy_file(src_path, dst_path)
            os.chmod(dst_path, mode)


def _clean_multimedia_daemon_list(ctx: PatchContext) -> None:
    system_ext = ctx.partition_dirs.get("system_ext")
    if not system_ext:
        return
    xml_path = os.path.join(system_ext, "etc", "Multimedia_Daemon_List.xml")
    if not os.path.isfile(xml_path):
        return
    with open(xml_path, "r") as f:
        text = f.read()
    text = re.sub(
        r"(<name>vendor\.media\.vpp\.(?:sr|osie)\.internal\.enable</name>\s*"
        r"<attribute>)1(</attribute>)",
        r"\g<1>0\g<2>",
        text,
    )
    text = re.sub(
        r"(<name>audioBoostEnable</name>\s*<attribute>)true(</attribute>)",
        r"\g<1>false\g<2>",
        text,
    )
    text = re.sub(
        r"<mediaserver-boost>.*?</mediaserver-boost>",
        "<mediaserver-boost>\n    </mediaserver-boost>",
        text,
        flags=re.S,
    )
    text = re.sub(
        r"<media-sched-boost>.*?</media-sched-boost>",
        "<media-sched-boost>\n    </media-sched-boost>",
        text,
        flags=re.S,
    )
    with open(xml_path, "w") as f:
        f.write(text)


def _clean_op15_overlays_and_features(ctx: PatchContext) -> None:
    my_product = ctx.partition_dirs.get("my_product")
    if not my_product:
        return

    overlay_dir = os.path.join(my_product, "overlay")
    for apk in _OP15_DISPLAY_OVERLAYS:
        fsops.rmrf(os.path.join(overlay_dir, apk))

    for rel_path, features in _DISABLE_FEATURES_BY_FILE.items():
        xml_path = os.path.join(my_product, rel_path)
        if not os.path.isfile(xml_path):
            continue
        for feat in features:
            pattern = rf'<oplus-feature name="{re.escape(feat)}"\s*/>'
            fsops.sub_lines(xml_path, pattern, f"<!-- disabled: {feat} -->")

    for rel_path, features in _DISABLE_STD_FEATURES_BY_FILE.items():
        xml_path = os.path.join(my_product, rel_path)
        if not os.path.isfile(xml_path):
            continue
        for feat in features:
            pattern = rf'<feature name="{re.escape(feat)}"\s*/>'
            fsops.sub_lines(xml_path, pattern, f"<!-- disabled: {feat} -->")

    uni_xml = os.path.join(my_product, "etc", "sys_global_uni_render_list.xml")
    if os.path.isfile(uni_xml):
        fsops.sub_lines(
            uni_xml, r'<func_switch value="1"\s*/>', '<func_switch value="0"/>'
        )
        fsops.sub_lines(uni_xml, r'enable="1"', 'enable="0"')


def _strip_conflicting_props(prop_path: str) -> None:
    if not os.path.isfile(prop_path):
        return
    for prefix in _STRIP_PROP_PREFIXES:
        fsops.drop_lines(prop_path, f"^{re.escape(prefix)}")


def _clean_stock_system_props(ctx: PatchContext) -> None:
    system_prop = ctx.partition_prop("system")
    if system_prop and os.path.isfile(system_prop.path):
        bad_stock_lines = (
            r"^persist\.sys\.force_sw_gles=1$",
            r"^dalvik\.vm\.heapsize=36m$",
            r"^ro\.sf\.lcd_density=560$",
        )
        for pat in bad_stock_lines:
            fsops.drop_lines(system_prop.path, pat)

    system_ext_prop = ctx.partition_prop("system_ext")
    if system_ext_prop and os.path.isfile(system_ext_prop.path):
        fsops.set_props(
            system_ext_prop.path,
            "ro.audio.ihaladaptervendorextension_enabled",
            "false",
        )


def _find_smali(root: str, suffix: str) -> str | None:
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            full = os.path.join(dirpath, name)
            if full.endswith(suffix):
                return full
    return None


def _stub_void_method(text: str, signature: str) -> tuple[str, bool]:
    pat = re.compile(
        rf"^(\.method [^\n]*{re.escape(signature)}\n)"
        r".*?"
        r"(\.end method)",
        re.M | re.S,
    )

    def repl(match: re.Match[str]) -> str:
        return (
            f"{match.group(1)}"
            "    .locals 0\n\n"
            "    return-void\n"
            f"{match.group(2)}"
        )

    new_text, count = pat.subn(repl, text, count=1)
    return new_text, count > 0


def _replace_wait_for_service(root: str) -> bool:
    changed = False
    call_re = re.compile(
        r'(const-string [vp]\d+, "([^"]+)"\n(?:\s*\n)*'
        r"\s*invoke-static \{[vp]\d+\}, )"
        + re.escape(_WAIT_FOR_SERVICE)
    )
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            if not name.endswith(".smali"):
                continue
            path = os.path.join(dirpath, name)
            with open(path, "r") as f:
                text = f.read()
            if _WAIT_FOR_SERVICE not in text:
                continue

            def repl(match: re.Match[str]) -> str:
                if match.group(2) in _KEEP_WAIT_SERVICES:
                    return match.group(0)
                return match.group(1) + _CHECK_SERVICE

            new_text = call_re.sub(repl, text)
            if new_text != text:
                with open(path, "w") as f:
                    f.write(new_text)
                changed = True
    return changed


def _patch_oos17_frameworks(ctx: PatchContext) -> None:
    system = ctx.system_root()
    fw_dir = os.path.join(system, "framework")
    services_jar = os.path.join(fw_dir, "services.jar")
    oplus_jar = os.path.join(fw_dir, "oplus-services.jar")

    if os.path.isfile(services_jar):
        def edit_services(out_dir: str) -> bool:
            changed = False
            cds = _find_smali(
                out_dir,
                os.path.join(
                    "com", "android", "server", "display", "color",
                    "ColorDisplayService.smali",
                ),
            )
            if cds:
                with open(cds, "r") as f:
                    text = f.read()
                new_text, count = _COLOR_MODE_THROW_RE.subn(
                    r"\1    return-void\n\2", text, count=1
                )
                if count:
                    with open(cds, "w") as f:
                        f.write(new_text)
                    changed = True
            return changed

        edit_framework(services_jar, edit_services, no_debug_info=True)
        fsops.rmrf(os.path.join(fw_dir, "oat", "arm64", "services.*"))
        fsops.rmrf(os.path.join(fw_dir, "services.jar.fsv_meta"))

    if os.path.isfile(oplus_jar):
        def edit_oplus(out_dir: str) -> bool:
            changed = _replace_wait_for_service(out_dir)

            theia = _find_smali(
                out_dir,
                os.path.join("com", "android", "server", "theia", "TheiaUtil.smali"),
            )
            if theia:
                with open(theia, "r") as f:
                    text = f.read()
                for sig in (
                    "notePowerkeyProcessEvent(Ljava/lang/String;ZZ)V",
                    "notePowerkeyProcessStagePoint(Ljava/lang/String;)V",
                ):
                    text, did = _stub_void_method(text, sig)
                    changed = changed or did
                with open(theia, "w") as f:
                    f.write(text)

            for rel, sig in (
                (
                    os.path.join(
                        "com", "android", "server", "app", "features",
                        "GameGpuControlPanel.smali",
                    ),
                    "onBootCompleted()V",
                ),
                (
                    os.path.join(
                        "com", "android", "server", "am",
                        "AppErrorsExtImpl.smali",
                    ),
                    "notifyZygoteProcessAppCrashed("
                    "Landroid/content/Context;"
                    "Lcom/android/server/am/ProcessRecord;)V",
                ),
            ):
                target = _find_smali(out_dir, rel)
                if target:
                    with open(target, "r") as f:
                        text = f.read()
                    new_text, did = _stub_void_method(text, sig)
                    if did:
                        with open(target, "w") as f:
                            f.write(new_text)
                        changed = True

            zen = _find_smali(
                out_dir,
                os.path.join(
                    "com", "android", "server", "zenmode",
                    "ZenModeManagerExtImpl.smali",
                ),
            )
            if zen:
                with open(zen, "r") as f:
                    text = f.read()
                zen_re = re.compile(
                    r"^(    iget-object (v\d+), p0, "
                    r"Lcom/android/server/zenmode/ZenModeManagerExtImpl;"
                    r"->mNotificationLight:"
                    r"Lcom/android/server/lights/LogicalLight;\n)"
                    r"(\n)"
                    r"(    invoke-virtual \{\2\}, "
                    r"Lcom/android/server/lights/LogicalLight;"
                    r"->turnOff\(\)V\n)",
                    re.M,
                )
                new_text, count = zen_re.subn(
                    r"\1\n    if-eqz \2, :cond_no_notif_light\n\n"
                    r"\4\n    :cond_no_notif_light\n",
                    text,
                    count=1,
                )
                if count:
                    with open(zen, "w") as f:
                        f.write(new_text)
                    changed = True

            return changed

        edit_framework(oplus_jar, edit_oplus, no_debug_info=True)
        fsops.rmrf(os.path.join(fw_dir, "oat", "arm64", "oplus-services.*"))
        fsops.rmrf(os.path.join(fw_dir, "oplus-services.jar.fsv_meta"))


def patch(ctx: PatchContext) -> None:
    system_dir = ctx.partition_dirs["system"]
    my_product = ctx.partition_dirs.get("my_product")
    odm = ctx.partition_dirs.get("odm")
    system = ctx.system_root()

    patch_binder_monitor(ctx)

    if my_product and odm:
        my_product_audio_config = os.path.join(
            my_product, "etc", "audio_policy_configuration.xml"
        )
        odm_audio_config = os.path.join(
            odm, "etc", "virtual_audio_policy_configuration.xml"
        )
        mystic_path = "/system/mystic/virtual_audio_policy_configuration.xml"

        if os.path.exists(odm_audio_config):
            fsops.copy_file(odm_audio_config, os.path.join(system, "mystic"))

            if os.path.exists(my_product_audio_config):
                with open(my_product_audio_config, "r+") as f:
                    data = f.read()
                    data = data.replace(
                        "/odm/etc/virtual_audio_policy_configuration.xml",
                        mystic_path,
                    )

                    f.seek(0)
                    f.write(data)
                    f.truncate()

    phh_files = [
        "etc/fake_audio_policy_volume.xml",
        "etc/usb_audio_policy_configuration.xml",
    ]

    for i in phh_files:
        fsops.rmrf(os.path.join(system, i))

    # Merge my_* build.props so the build info reflects the device.
    for partition in ctx.image_files:
        if not partition.startswith("my_"):
            continue

        partition_dir = ctx.partition_dirs[partition]
        partition_prop_path = f"{partition_dir}/build.prop"
        if not os.path.exists(partition_prop_path):
            partition_prop_path = f"{partition_dir}/etc/build.prop"
            if not os.path.exists(partition_prop_path):
                continue

        remove_props = [
            "ro.product.odm.model",
            "ro.product.first_api_level",
            "ro.product.model",
            "ro.product.name",
            "ro.product.vendor.name",
            "ro.product.device",
            "ro.product.vendor.model",
            "ro.product.odm.name",
            "ro.product.bootimage.model",
            "ro.product.bootimage.name",
            "ro.zygote",
        ]

        for i in remove_props:
            fsops.drop_lines(partition_prop_path, i)

        if ctx.is_android_at_least(17):
            _strip_conflicting_props(partition_prop_path)

        fsops.append_file(
            partition_prop_path, f"{system_dir}/system/build.prop"
        )

        system_prop = ctx.reload_props(
            "system", f"{system_dir}/system/build.prop"
        )

        ctx.info.device_brand = system_prop.get_device_brand()
        ctx.info.device_manufacturer = system_prop.get_device_manufacturer()
        ctx.info.device_model = (
            system_prop.get_market_name() or system_prop.get_device_model()
        )
        ctx.info.device_codename = system_prop.get_device()
        ctx.info.build_fingerprint = system_prop.get_build_fingerprint()


def patch_frameworks(ctx: PatchContext) -> None:
    if not ctx.is_android_at_least(17):
        return
    _patch_oos17_frameworks(ctx)


def after_rom_patches(ctx: PatchContext) -> None:
    if not ctx.is_android_at_least(17):
        return

    _patch_surfaceflinger_hwc(ctx)
    _patch_inputflinger_powerkey(ctx)
    _patch_oplus_performance_hal(ctx)
    _prepare_laurel_bpf_compat(ctx)
    _ensure_zygote_and_mediaserver(ctx)
    _clean_multimedia_daemon_list(ctx)
    _clean_op15_overlays_and_features(ctx)
    _clean_stock_system_props(ctx)
