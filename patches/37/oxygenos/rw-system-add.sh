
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

# Xiaomi Mi A3 (laurel_sprout) runtime overrides
if [ "$(getprop ro.product.vendor.device)" = "laurel_sprout" ]; then
    setprop debug.sf.disable_client_composition_cache 0
    setprop persist.sys.force_sw_gles 0
    setprop persist.oplus.display.vrr 0
    setprop persist.sys.unirender.composeuni.enable 0
    setprop persist.sys.altair.composeuni.enable 0
fi
