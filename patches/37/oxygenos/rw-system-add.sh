
mount -o bind /mnt/phh/empty_dir /vendor/app/qti-logkit || true
mount -o bind /mnt/phh/empty_dir /vendor/app/qti-logkit-lite || true
mount -o bind /system/mystic/vo /vendor/overlay || true
mount -o bind /mnt/phh/empty /vendor/apex || true
mount -o bind /system/mystic/group /vendor/etc/group || true
mount -o bind /system/mystic/passwd /vendor/etc/passwd || true
mount -o bind /system/mystic/virtual_audio_policy_configuration.xml /odm/etc/virtual_audio_policy_configuration.xml || true

mount -o bind /system/lib/vndk-"$vndk"/libgui.so /vendor/lib/libgui_vendor.so || true
mount -o bind /system/lib64/vndk-"$vndk"/libgui.so /vendor/lib64/libgui_vendor.so || true

mount -o bind /system/lib/vndk-"$vndk"/libbinder.so /vendor/lib/libbinder.so || true
mount -o bind /system/lib64/vndk-"$vndk"/libbinder.so /vendor/lib64/libbinder.so || true

mount -o bind /system/lib/vndk-"$vndk"/libbinder.so /vendor/lib/vndk/libbinder.so || true
mount -o bind /system/lib64/vndk-"$vndk"/libbinder.so /vendor/lib64/vndk/libbinder.so || true

mount -o bind /system/lib/vndk-sp-"$vndk"/libcutils.so /vendor/lib/libcutils.so || true
mount -o bind /system/lib64/vndk-sp-"$vndk"/libcutils.so /vendor/lib64/libcutils.so || true

mount -o bind /system/lib/vndk-sp-"$vndk"/libcutils.so /vendor/lib/vndk-sp/libcutils.so || true
mount -o bind /system/lib64/vndk-sp-"$vndk"/libcutils.so /vendor/lib64/vndk-sp/libcutils.so || true

mount -o bind /system/lib/libpdx_default_transport.so /vendor/lib/libpdx_default_transport.so || true
mount -o bind /system/lib64/libpdx_default_transport.so /vendor/lib64/libpdx_default_transport.so || true

mount -o bind /system/lib/libpdx_default_transport.so /vendor/lib/vndk/libpdx_default_transport.so || true
mount -o bind /system/lib64/libpdx_default_transport.so /vendor/lib64/vndk/libpdx_default_transport.so || true

# drop qcom stuffs for non qcom devices
if ! getprop ro.hardware | grep -qiE -e qcom -e mata;then
    mount -o bind /mnt/phh/empty_dir /system/app/imssettings || true
    mount -o bind /mnt/phh/empty_dir /system/priv-app/ims || true
    mount -o bind /mnt/phh/empty_dir /system/app/ims || true
    mount -o bind /mnt/phh/empty_dir /system/app/QtiTelephonyService || true
    mount -o bind /mnt/phh/empty_dir /system/app/datastatusnotification || true
fi

vendor_overlays=$(ls /vendor/overlay)

for overlay in $vendor_overlays; do
    if [[ ! $overlay == *"utout"* ]] && [[ ! $overlay == *"DarkTheme"* ]] && [[ ! $overlay == *"framework"* ]]; then
        if [ -f "/vendor/overlay/$overlay" ]; then
            mount -o bind /system/phh/empty "/vendor/overlay/$overlay" || true
        fi
        if [ -d "/vendor/overlay/$overlay" ]; then
             mount -o bind /mnt/phh/empty_dir "/vendor/overlay/$overlay" || true
        fi
    fi
done

if getprop ro.vendor.build.fingerprint | grep -qiE '^samsung/' ;then
    mount -o bind /mnt/phh/empty_dir "/vendor/overlay" || true
fi

# Fix no Earpiece in audio_policy
for f in \
    /odm/etc/audio_policy_configuration.xml \
    /vendor/etc/audio_policy_configuration.xml; do
    [ ! -f "$f" ] && continue
    if ! grep -q "<item>Earpiece</item>" "$f"; then
        # shellcheck disable=SC2010
        ctxt="$(ls -lZ "$f" | grep -oE 'u:object_r:[^:]*:s0')"
        b="$(echo "$f" | tr / _)"
        cp -a "$f" "/mnt/phh/$b"
        sed -i "s|<attachedDevices>|<attachedDevices><item>Earpiece</item>|g" "/mnt/phh/$b"
        chcon "$ctxt" "/mnt/phh/$b"
        mount -o bind "/mnt/phh/$b" "$f"
    fi
done

frp_node="$(getprop ro.frp.pst)"
chown -h system.system $frp_node
chmod 0660 $frp_node

# Drop samsung overlays
if getprop ro.vendor.build.fingerprint | grep -qiE '^samsung'; then
    mount -o bind /system/phh/empty /vendor/overlay
fi

# Prevent Settings -> About device crash when ro.product.cpuinfo is unset
# (OplusDeviceInfoUtils.getCpuName returns null and trips Kotlin non-null check
# in DeviceProcessorConfig.getProcessorName)
if [ -z "$(getprop ro.product.cpuinfo)" ] && [ -z "$(getprop ro.product.oplus.cpuinfo)" ]; then
    soc_model="$(getprop ro.soc.model)"
    [ -z "$soc_model" ] && soc_model="$(getprop ro.board.platform)"
    [ -z "$soc_model" ] && soc_model="$(getprop ro.hardware)"
    [ -n "$soc_model" ] && resetprop_phh ro.product.cpuinfo "$soc_model"
fi

# Enable weather-based Flux wallpaper appearances (e.g. Sublime Grandeur) on
# GSI targets with ro.product.first_api_level < 36 without altering first_api_level
if [ -z "$(getprop ro.separate.soft)" ]; then
    resetprop_phh ro.separate.soft 24924
fi

# Xiaomi Mi A3 (laurel_sprout) device-specific overrides (60Hz / Adreno 610 / SM6125)
if [ "$(getprop ro.product.vendor.device)" = "laurel_sprout" ]; then
    # Hardware GLES / SkiaGL rendering, ADPF hint sessions, and Codec2 HW decoder acceleration
    resetprop_phh debug.egl.hw 1
    resetprop_phh debug.sf.hw 1
    resetprop_phh debug.hwui.renderer skiagl
    resetprop_phh debug.hwui.use_buffer_age true
    resetprop_phh debug.hwui.use_hint_manager true
    resetprop_phh debug.renderengine.backend skiaglthreaded
    resetprop_phh vendor.gfx.perf_hint CL_PERF_HINT_HIGH_QCOM
    resetprop_phh ro.hwui.texture_cache_size 96
    resetprop_phh ro.hwui.layer_cache_size 64
    resetprop_phh ro.hwui.r_buffer_cache_size 12
    resetprop_phh debug.stagefright.ccodec 4
    resetprop_phh ro.boostcodecallocate.enable 1

    # 60Hz SurfaceFlinger work durations (clear legacy phase offsets first so
    # SurfaceFlinger validateSysprops does not abort)
    resetprop_phh --delete ro.surface_flinger.vsync_event_phase_offset_ns || true
    resetprop_phh --delete ro.surface_flinger.vsync_sf_event_phase_offset_ns || true
    resetprop_phh --delete debug.sf.early_phase_offset_ns || true
    resetprop_phh --delete debug.sf.early_gl_phase_offset_ns || true
    resetprop_phh --delete debug.sf.early_app_phase_offset_ns || true
    resetprop_phh --delete debug.sf.early_gl_app_phase_offset_ns || true
    resetprop_phh --delete debug.sf.high_fps_late_app_phase_offset_ns || true
    resetprop_phh --delete debug.sf.high_fps_late_sf_phase_offset_ns || true
    resetprop_phh --delete debug.sf.high_fps_early_phase_offset_ns || true
    resetprop_phh --delete debug.sf.high_fps_early_gl_phase_offset_ns || true
    resetprop_phh --delete debug.sf.high_fps_early_app_phase_offset_ns || true
    resetprop_phh --delete debug.sf.high_fps_early_gl_app_phase_offset_ns || true
    resetprop_phh debug.sf.use_phase_offsets_as_durations 1
    resetprop_phh debug.sf.late.sf.duration 10500000
    resetprop_phh debug.sf.late.app.duration 16600000
    resetprop_phh debug.sf.early.sf.duration 13500000
    resetprop_phh debug.sf.early.app.duration 16600000
    resetprop_phh debug.sf.earlyGl.sf.duration 13500000
    resetprop_phh debug.sf.earlyGl.app.duration 16600000
    resetprop_phh debug.sf.enable_gl_backpressure 0
    resetprop_phh debug.sf.disable_backpressure 1

    # Keep HWC DEVICE composition, cap concurrent BlurService windows, and disable unsupported VRR/HDR/SF blur
    resetprop_phh ro.surface_flinger.supports_background_blur 0
    resetprop_phh persist.sys.oplus.blur.max_active_windows 1
    resetprop_phh sys.unirender.composeuni.boot 0
    resetprop_phh persist.renderengine.shader_disk_cache 1
    resetprop_phh ro.launcher.blur.appLaunch 0
    resetprop_phh debug.sf.oplus_display_trace.enable 0
    resetprop_phh debug.sf.disable_client_composition_cache 0
    resetprop_phh persist.oplus.display.vrr 0
    resetprop_phh persist.oplus.display.vrr.adfr 0
    resetprop_phh persist.oplus.display.vrr.pdfr 0
    resetprop_phh persist.sys.feature.localhdr_version 0
    resetprop_phh persist.sys.feature.uhdr.support false
    resetprop_phh persist.sys.feature.dolby_vision 0
    resetprop_phh persist.sys.feature.dolby_vision_app 0
    resetprop_phh persist.sys.feature.hdr_vision_app 0
    resetprop_phh vendor.display.force_tonemapping 0

    # Mono speaker / audio offload compatibility
    resetprop_phh ro.audio.spatializer_enabled false
    resetprop_phh ro.oplus.audio.effect.speaker_geq false
    resetprop_phh audio.offload.video false
fi
