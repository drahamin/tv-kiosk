#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "Rahamin Kiosk system setup must run as root" >&2
  exit 1
fi

APP_DIR=${KIOSK_APP_DIR:-/opt/tv-kiosk}
KIOSK_USER=${KIOSK_USER:-kiosk}
KIOSK_UID=$(id -u "$KIOSK_USER")
STATE_DIR=/var/lib/rahamin-kiosk
if [ -r /etc/tv-kiosk/kiosk.env ]; then
  . /etc/tv-kiosk/kiosk.env
fi
# Older Mom images enter here directly after their first GitHub fast-forward.
# Bring up the existing protected check-in before optional display repairs.
if [ "${KIOSK_VARIANT:-auto}" = mom ] && [ "$KIOSK_USER" = kiosk ]; then
  if command -v nginx >/dev/null && [ -s /etc/tv-kiosk/mom-cloudflare.env ]; then
    sh "$APP_DIR/scripts/rahamin-kiosk-mom-edge" ||
      echo "Mom edge unavailable; retrying during normal setup" >&2
  fi
  if command -v openssl >/dev/null && ! systemctl is-active --quiet tv-kiosk-fleet.timer; then
    (
      printf 'XDG_RUNTIME_DIR=/run/user/%s\nKIOSK_FLEET_VARIANT=mom\n' "$KIOSK_UID" > /etc/tv-kiosk/fleet-runtime.env &&
      install -m 0644 "$APP_DIR/systemd/tv-kiosk-fleet.timer" "$APP_DIR/systemd/tv-kiosk-fleet.service" /etc/systemd/system/ &&
      systemctl daemon-reload &&
      systemctl enable --now tv-kiosk-fleet.timer &&
      systemctl start --no-block tv-kiosk-fleet.service
    ) || echo "Early reporting unavailable; retrying during normal setup" >&2
  fi
fi
# Maintenance is independent of the dashboard edge and must not block updates.
if [ "$KIOSK_USER" = kiosk ] && [ -f "$APP_DIR/pilot/pitv-manager.timer" ]; then
  sh "$APP_DIR/pilot/install.sh" "$APP_DIR" || echo "Optional Tailscale controller unavailable" >&2
fi
if [ "${KIOSK_VARIANT:-auto}" = mom ]; then
  KIOSK_APP_DIR="$APP_DIR" sh "$APP_DIR/scripts/apply-mom-maintenance.sh" mom ||
    echo "Mom maintenance tunnel needs attention; continuing kiosk setup" >&2
fi
if [ -z "${KIOSK_HARDWARE_PROFILE:-}" ]; then
  HARDWARE_MODEL=$(tr -d '\000' < /proc/device-tree/model 2>/dev/null || printf 'Raspberry Pi')
  KIOSK_HARDWARE_PROFILE=$(KIOSK_PROFILE=auto KIOSK_HARDWARE_MODEL="$HARDWARE_MODEL" sh "$APP_DIR/scripts/detect-hardware-profile")
  printf 'KIOSK_HARDWARE_PROFILE=%s\n' "$KIOSK_HARDWARE_PROFILE" >> /etc/tv-kiosk/kiosk.env
fi

# The first dual-HDMI Rahamin release exposed HDMI 2 in Admin but left the
# shipped five-page configuration disabled. Enable it exactly once on Pi 4/5
# installations. The marker prevents later updates from undoing a deliberate
# manual disable in Admin.
HARDWARE_MODEL=${HARDWARE_MODEL:-$(tr -d '\000' < /proc/device-tree/model 2>/dev/null || printf 'Raspberry Pi')}
# Pi 3: avoid speculative reads of adjacent compressed pages. Leave disk
# swap, mixed configurations, and administrator-managed swap sizes alone.
case "$HARDWARE_MODEL" in
  "Raspberry Pi 3 "*)
    if awk 'NR>1 && $1 !~ /^\/dev\/zram[0-9]+$/ {other=1} END {exit !(NR>1 && !other)}' /proc/swaps; then
      if [ "$(cat /proc/sys/vm/page-cluster)" != 0 ]; then
        sysctl -q -w vm.page-cluster=0 || true
      fi
    fi
    ;;
esac
DUAL_HDMI_DEFAULT_MARKER="$STATE_DIR/dual-hdmi-default-v1"
KIOSK_CONFIG="/home/$KIOSK_USER/.config/tv-kiosk/kiosk.json"
case "${KIOSK_VARIANT:-auto}:$HARDWARE_MODEL" in
  rahamin:*"Raspberry Pi 4"*|rahamin:*"Raspberry Pi 5"*|mom:*"Raspberry Pi 4"*|mom:*"Raspberry Pi 5"*)
    if [ ! -e "$DUAL_HDMI_DEFAULT_MARKER" ] && [ -f "$KIOSK_CONFIG" ]; then
      python3 - "$KIOSK_CONFIG" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path, encoding="utf-8") as handle:
    config = json.load(handle)
config["secondary_display_enabled"] = True
config.setdefault("secondary_display_url", "http://192.168.0.10:8123")
config.setdefault("secondary_zoom_percent", 100)
with open(path, "w", encoding="utf-8") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")
PY
      chown "$KIOSK_USER:$KIOSK_USER" "$KIOSK_CONFIG"
    fi
    install -d -m 0755 "$STATE_DIR"
    touch "$DUAL_HDMI_DEFAULT_MARKER"
    ;;
esac

# Current Raspberry Pi OS Lite releases do not always consume userconf.txt
# before this root-owned first-boot installer runs. In that case useradd creates
# the kiosk account with a locked shadow entry. LightDM may start the first
# session, but SSH and later user services are rejected after reboot. Give only
# locked/passwordless kiosk accounts a discarded random password. SSH password
# authentication remains disabled; this merely makes key-only login and the
# graphical service account valid across reboots and updates.
KIOSK_PASSWORD_STATE=$(passwd -S "$KIOSK_USER" 2>/dev/null | awk '{print $2}')
case "$KIOSK_PASSWORD_STATE" in
  L|LK|NP)
    KIOSK_RANDOM_PASSWORD=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
    printf '%s:%s\n' "$KIOSK_USER" "$KIOSK_RANDOM_PASSWORD" | chpasswd
    unset KIOSK_RANDOM_PASSWORD
    ;;
esac

if [ "$KIOSK_HARDWARE_PROFILE" = zero ]; then
  cat > /etc/default/zramswap <<'EOF'
ALGO=zstd
PERCENT=50
PRIORITY=100
EOF
  cat > /etc/sysctl.d/90-rahamin-kiosk-zero.conf <<'EOF'
vm.swappiness=80
vm.vfs_cache_pressure=100
vm.dirty_background_ratio=5
vm.dirty_ratio=15
EOF
  install -m 0755 "$APP_DIR/scripts/rahamin-zramswap" /usr/local/sbin/rahamin-zramswap
  install -d -m 0755 /etc/systemd/system/zramswap.service.d
  cat > /etc/systemd/system/zramswap.service.d/rahamin-kiosk.conf <<'EOF'
[Service]
ExecStart=
ExecStart=/usr/local/sbin/rahamin-zramswap
EOF
  systemctl daemon-reload
  systemctl reset-failed zramswap.service >/dev/null 2>&1 || true
  systemctl enable --now zramswap.service >/dev/null 2>&1 || true
  systemctl disable --now dphys-swapfile.service >/dev/null 2>&1 || true

fi

# The completed kiosk installation no longer needs cloud-init. Disabling its
# generator removes the cloud-final ordering cycle and boot-screen warning.
install -d -m 0755 /etc/cloud
touch /etc/cloud/cloud-init.disabled

# Keep a known, recoverable maintenance key on every kiosk. This also repairs
# early images that were provisioned with a public key whose private half was
# not retained on the maintenance Mac.
if [ -s "$APP_DIR/config/kiosk-admin.pub" ]; then
  install -d -m 0700 -o "$KIOSK_USER" -g "$KIOSK_USER" "/home/$KIOSK_USER/.ssh"
  install -m 0600 -o "$KIOSK_USER" -g "$KIOSK_USER" "$APP_DIR/config/kiosk-admin.pub" "/home/$KIOSK_USER/.ssh/authorized_keys"
fi

# Keep HDMI enabled when a Samsung TV powers up slowly or briefly drops HPD.
# EDID remains enabled so multi-profile Pis use the TV's preferred mode. The
# Zero profile uses a stable 1080p60 fallback to keep GPU/memory load bounded.
BOOT_CONFIG=/boot/firmware/config.txt
[ -f "$BOOT_CONFIG" ] || BOOT_CONFIG=/boot/config.txt
if [ -f "$BOOT_CONFIG" ]; then
  sed -i '/^# BEGIN Rahamin Kiosk HDMI$/,/^# END Rahamin Kiosk HDMI$/d' "$BOOT_CONFIG"
  # Replace the marker used by earlier images before writing the managed block.
  sed -i '/^# Rahamin Pi Zero Samsung HDMI:/,/^max_framebuffers=1$/d' "$BOOT_CONFIG"
  cat >> "$BOOT_CONFIG" <<'EOF'

# BEGIN Rahamin Kiosk HDMI
# Read the connected TV EDID, but keep HDMI/HPD asserted during slow TV startup.
display_auto_detect=1
hdmi_force_hotplug=1
hdmi_drive=2
hdmi_force_edid_audio=1
disable_overscan=1
EOF
  if [ "$KIOSK_HARDWARE_PROFILE" = zero ]; then
    cat >> "$BOOT_CONFIG" <<'EOF'
# Stable CEA 1080p60 fallback for the resource-constrained Pi Zero.
hdmi_group=1
hdmi_mode=16
max_framebuffers=1
EOF
  else
    case "$(tr -d '\000' </proc/device-tree/model 2>/dev/null || true)" in
      *"Raspberry Pi 4"*|*"Raspberry Pi 5"*)
        cat >> "$BOOT_CONFIG" <<'EOF'
# Two scanout framebuffers allow independent Rahamin and Baiamonte HDMI TVs.
max_framebuffers=2
EOF
        ;;
    esac
  fi
  cat >> "$BOOT_CONFIG" <<'EOF'
# END Rahamin Kiosk HDMI
EOF
fi

# Full KMS on current Raspberry Pi OS does not consistently honor the legacy
# hdmi_force_hotplug setting after the primary TV drops HPD. Keep a forced
# fallback only on HDMI-A-1. HDMI-A-2 must remain EDID-driven: forcing that
# connector with the kernel's `D` flag prevents vc4_hdmi from publishing the
# Samsung TV's CEC physical address and can also leave a 1080p TV looking like
# a failed 4K mode. The browser controller restores the second output when its
# real HPD/EDID returns.
BOOT_CMDLINE=/boot/firmware/cmdline.txt
[ -f "$BOOT_CMDLINE" ] || BOOT_CMDLINE=/boot/cmdline.txt
if [ "${KIOSK_VARIANT:-auto}" != rahamin ] && [ "${KIOSK_VARIANT:-auto}" != mom ]; then
  BOOT_CMDLINE=
elif [ -f "$BOOT_CMDLINE" ]; then
  case "$HARDWARE_MODEL" in
    *"Raspberry Pi 4"*|*"Raspberry Pi 5"*) ;;
    *) BOOT_CMDLINE= ;;
  esac
fi
if [ -n "$BOOT_CMDLINE" ] && [ -f "$BOOT_CMDLINE" ]; then
  python3 - "$BOOT_CMDLINE" "${KIOSK_VARIANT:-auto}" "$HARDWARE_MODEL" <<'PY'
import sys

path, variant, model = sys.argv[1:]
with open(path, encoding="utf-8") as handle:
    tokens = handle.read().split()
tokens = [token for token in tokens if not token.startswith(("video=HDMI-A-1:", "video=HDMI-A-2:"))]
tokens.append("video=HDMI-A-1:3840x2160@30D")
with open(path, "w", encoding="utf-8") as handle:
    handle.write(" ".join(tokens) + "\n")
PY
fi

BROWSER_PACKAGE=
MOM_PACKAGE=
# New installations include qrencode. Only repair an older installation
# when HA confirms it actually needs enrollment. Never block updates on it.
if [ -f /run/tv-kiosk-reporting/pair.html ] && ! command -v qrencode >/dev/null; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends qrencode ||
    echo "QR tool unavailable; use the displayed device ID"
fi
if [ "$KIOSK_HARDWARE_PROFILE" = zero ] && ! command -v cog >/dev/null 2>&1; then
  BROWSER_PACKAGE=cog
elif [ "$KIOSK_HARDWARE_PROFILE" != zero ] && ! command -v chromium >/dev/null 2>&1; then
  BROWSER_PACKAGE=chromium
fi
BAIAMONTE_EDGE_STAGE="/home/$KIOSK_USER/.config/tv-kiosk/baiamonte-cloudflare.env"
BAIAMONTE_EDGE_ENV=/etc/tv-kiosk/baiamonte-cloudflare.env
if [ -s "$BAIAMONTE_EDGE_STAGE" ]; then
  install -m 0600 -o root -g root "$BAIAMONTE_EDGE_STAGE" "$BAIAMONTE_EDGE_ENV"
  rm -f "$BAIAMONTE_EDGE_STAGE"
fi
if { [ "${KIOSK_VARIANT:-auto}" = mom ] || { [ "${KIOSK_VARIANT:-auto}" = baiamonte ] && [ -s "$BAIAMONTE_EDGE_ENV" ]; }; } && ! command -v nginx >/dev/null 2>&1; then
  MOM_PACKAGE=nginx-light
fi
if ! command -v cec-ctl >/dev/null 2>&1 || ! command -v cec-client >/dev/null 2>&1 || ! command -v wtype >/dev/null 2>&1 || ! command -v labwc >/dev/null 2>&1 || ! command -v wlr-randr >/dev/null 2>&1 || ! command -v xdotool >/dev/null 2>&1 || ! command -v openvpn >/dev/null 2>&1 || ! dpkg-query -W -f='${Status}' network-manager-openvpn 2>/dev/null | grep -q 'install ok installed' || [ -n "$BROWSER_PACKAGE" ] || [ -n "$MOM_PACKAGE" ]; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends cec-utils v4l-utils labwc network-manager-openvpn openvpn wlr-randr wtype xdotool $BROWSER_PACKAGE $MOM_PACKAGE
fi

# Pi Zero requires 2.4 GHz. Pi 4/5 kiosks prefer the less congested 5 GHz
# radio for full-screen dashboards, maps, and updates. An original Pi 3 is
# left on automatic band selection because some models are 2.4 GHz-only.
case "$HARDWARE_MODEL" in
  *"Raspberry Pi Zero"*) WIFI_BAND=bg ;;
  *"Raspberry Pi 4"*|*"Raspberry Pi 5"*) WIFI_BAND=a ;;
  *) WIFI_BAND= ;;
esac
for WIFI_CONNECTION in "Rahamin WiFi Home" "Rahamin WiFi Baiamonte" "Rahamin WiFi Charnock Home"; do
  if nmcli connection show "$WIFI_CONNECTION" >/dev/null 2>&1; then
    nmcli connection modify "$WIFI_CONNECTION" 802-11-wireless.band "$WIFI_BAND" || true
  fi
done

# Older builds selected Openbox even though the optimized Chromium and CEC
# units use native Wayland. Keep every update pinned to the matching labwc
# session so the browser starts full-screen instead of waiting indefinitely.
install -d -m 0755 /etc/lightdm/lightdm.conf.d
cat > /etc/lightdm/lightdm.conf.d/50-tv-kiosk.conf <<EOF
[Seat:*]
autologin-user=$KIOSK_USER
autologin-user-timeout=0
autologin-session=labwc
user-session=labwc
EOF

# Early images could leave the dedicated home owned by root, which prevents
# pcmanfm, Chromium, and WirePlumber from creating normal session state.
if [ ! -e "$STATE_DIR/home-ownership-v1" ]; then
  install -d -m 0755 -o "$KIOSK_USER" -g "$KIOSK_USER" "/home/$KIOSK_USER/Desktop" "/home/$KIOSK_USER/.cache" "/home/$KIOSK_USER/.local/state"
  chown -R "$KIOSK_USER:$KIOSK_USER" "/home/$KIOSK_USER"
  install -d -m 0755 "$STATE_DIR"
  touch "$STATE_DIR/home-ownership-v1"
fi

install -d -m 0755 -o "$KIOSK_USER" -g "$KIOSK_USER" "/home/$KIOSK_USER/.config/labwc" "/home/$KIOSK_USER/.config/openbox"
LABWC_AUTOSTART="$APP_DIR/session/labwc-autostart"
case "${KIOSK_VARIANT:-auto}:$HARDWARE_MODEL" in
  mom:*"Raspberry Pi 4"*|mom:*"Raspberry Pi 5"*)
    LABWC_AUTOSTART="$APP_DIR/session/labwc-autostart-mom"
    sh "$APP_DIR/scripts/install-mom-xwayland.sh" "$KIOSK_VARIANT" "$HARDWARE_MODEL" ||
      echo "Mom XWayland provisioning failed; single-screen Miami will remain available." >&2
    ;;
esac
install -m 0755 -o "$KIOSK_USER" -g "$KIOSK_USER" "$LABWC_AUTOSTART" "/home/$KIOSK_USER/.config/labwc/autostart"
install -m 0644 -o "$KIOSK_USER" -g "$KIOSK_USER" "$APP_DIR/session/labwc-rc.xml" "/home/$KIOSK_USER/.config/labwc/rc.xml"
install -m 0755 -o "$KIOSK_USER" -g "$KIOSK_USER" "$APP_DIR/session/openbox-autostart" "/home/$KIOSK_USER/.config/openbox/autostart"

install -m 0755 "$APP_DIR/scripts/rahamin-kiosk-network" /usr/local/sbin/rahamin-kiosk-network
install -m 0755 "$APP_DIR/scripts/rahamin-kiosk-cleanup" /usr/local/sbin/rahamin-kiosk-cleanup
install -m 0755 "$APP_DIR/scripts/rahamin-kiosk-action" /usr/local/sbin/rahamin-kiosk-action
install -m 0755 "$APP_DIR/scripts/rahamin-kiosk-action-request" /usr/local/sbin/rahamin-kiosk-action-request
install -m 0755 "$APP_DIR/scripts/rahamin-kiosk-cloudconnexa" /usr/local/sbin/rahamin-kiosk-cloudconnexa
install -m 0755 "$APP_DIR/scripts/rahamin-kiosk-mom-edge" /usr/local/sbin/rahamin-kiosk-mom-edge
install -m 0755 "$APP_DIR/scripts/os_maintenance.py" /usr/local/sbin/pi-tv-os
for unit in tv-kiosk-wifi-recovery.service tv-kiosk-wifi-recovery.timer tv-kiosk-os@.service tv-kiosk-os.timer; do
  install -m 0644 "$APP_DIR/systemd/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --now tv-kiosk-wifi-recovery.timer
systemctl enable --now tv-kiosk-os.timer
if [ ! -e /var/lib/pi-tv-os/status.json ] || grep -q '"state": "failed"' /var/lib/pi-tv-os/status.json; then
  systemctl start --no-block tv-kiosk-os@initial.service
fi
install -m 0755 "$APP_DIR/scripts/rahamin-kiosk-baiamonte-edge" /usr/local/sbin/rahamin-kiosk-baiamonte-edge
rm -f /etc/sudoers.d/90-rahamin-kiosk-network /etc/sudoers.d/91-rahamin-kiosk-action

for unit in tv-kiosk-web.service tv-kiosk-update.service tv-kiosk-update.timer tv-kiosk-action.service tv-kiosk-action.path tv-kiosk-network.service tv-kiosk-network.path tv-kiosk-cloudconnexa.service; do
  install -m 0644 "$APP_DIR/systemd/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable --now tv-kiosk-update.timer tv-kiosk-action.path tv-kiosk-network.path >/dev/null
if command -v openssl >/dev/null && [ "$KIOSK_USER" = kiosk ]; then
  printf 'XDG_RUNTIME_DIR=/run/user/%s\n' "$KIOSK_UID" > /etc/tv-kiosk/fleet-runtime.env
  if [ "${KIOSK_VARIANT:-auto}" = mom ]; then
    printf 'KIOSK_FLEET_VARIANT=mom\n' >> /etc/tv-kiosk/fleet-runtime.env
  fi
  for unit in tv-kiosk-fleet.timer tv-kiosk-fleet.service; do
    install -m 0644 "$APP_DIR/systemd/$unit" "/etc/systemd/system/$unit"
  done
  systemctl daemon-reload
  systemctl enable --now tv-kiosk-fleet.timer
fi
if [ "${KIOSK_VARIANT:-auto}" = mom ]; then
  systemctl disable --now tv-kiosk-cloudconnexa.service >/dev/null 2>&1 || true
  rm -f /etc/tv-kiosk/cloudconnexa-baiamonte-dashboard.ovpn
  /usr/local/sbin/rahamin-kiosk-mom-edge
  if [ -s /etc/tv-kiosk/display.crt ] && [ -s /etc/tv-kiosk/display.key ] &&
     [ ! -L /etc/tv-kiosk/display.key ] && stat -c '%u:%g:%a' /etc/tv-kiosk/display.key | grep -Eq '^0:0:(400|600)$'; then
    mtls=/etc/nginx/conf.d/tv-kiosk-mtls.conf
    # Migrate only our exact previous template, preserving local customizations.
    if [ -f "$mtls" ] && [ ! -L "$mtls" ] &&
       sed '/proxy_ssl_verify_depth 4;/d' "$APP_DIR/config/tv-kiosk-mtls.conf" | cmp -s - "$mtls"; then
      cp -p "$mtls" "$mtls.before-depth"
      install -m 0644 "$APP_DIR/config/tv-kiosk-mtls.conf" "$mtls"
      if ! nginx -t || ! systemctl reload nginx.service; then
        mv "$mtls.before-depth" "$mtls"
      fi
    fi
    if [ ! -e "$mtls" ]; then
      install -m 0644 "$APP_DIR/config/tv-kiosk-mtls.conf" "$mtls"
      if nginx -t; then
        systemctl reload nginx.service
      else
        mv "$mtls" "$mtls.invalid"
      fi
    fi
  fi
elif [ "${KIOSK_VARIANT:-auto}" = baiamonte ] && [ -s "$BAIAMONTE_EDGE_ENV" ]; then
  systemctl disable --now tv-kiosk-cloudconnexa.service >/dev/null 2>&1 || true
  /usr/local/sbin/rahamin-kiosk-baiamonte-edge
  if [ -f "$KIOSK_CONFIG" ]; then
    python3 - "$KIOSK_CONFIG" <<'PY'
import json
import sys

path = sys.argv[1]
with open(path, encoding="utf-8") as handle:
    config = json.load(handle)
for page in config.get("pages", []):
    if page.get("enabled") and page.get("url", "").startswith(("http://192.168.0.10:8101", "http://192.168.0.10:8123")):
        page["url"] = "http://127.0.0.1:18101"
with open(path, "w", encoding="utf-8") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")
PY
    chown "$KIOSK_USER:$KIOSK_USER" "$KIOSK_CONFIG"
  fi
elif [ -s /etc/tv-kiosk/cloudconnexa-baiamonte-dashboard.ovpn ]; then
  systemctl enable --now tv-kiosk-cloudconnexa.service >/dev/null
else
  systemctl disable --now tv-kiosk-cloudconnexa.service >/dev/null 2>&1 || true
fi

install -d -m 0755 -o "$KIOSK_USER" -g "$KIOSK_USER" "/home/$KIOSK_USER/.config/systemd/user"
BROWSER_UNIT="/home/$KIOSK_USER/.config/systemd/user/tv-kiosk-browser.service"
BROWSER_CHANGED=false
if ! cmp -s "$APP_DIR/systemd/tv-kiosk-browser.service" "$BROWSER_UNIT"; then
  install -m 0644 -o "$KIOSK_USER" -g "$KIOSK_USER" "$APP_DIR/systemd/tv-kiosk-browser.service" "$BROWSER_UNIT"
  BROWSER_CHANGED=true
fi
# kiosk.env may be root-only on Mom because the installer also handles edge
# credentials. Give the unprivileged browser only the two non-secret fields
# it needs, rather than changing access to the system environment file.
case "${KIOSK_VARIANT:-auto}:$HARDWARE_MODEL" in
  mom:*"Raspberry Pi 4"*|mom:*"Raspberry Pi 5"*)
    BROWSER_DROPIN="$BROWSER_UNIT.d"
    install -d -m 0755 -o "$KIOSK_USER" -g "$KIOSK_USER" "$BROWSER_DROPIN"
    [ -f "$BROWSER_DROPIN/50-mom-display.conf" ] || BROWSER_CHANGED=true
    install -m 0644 -o "$KIOSK_USER" -g "$KIOSK_USER"       "$APP_DIR/systemd/tv-kiosk-browser-mom.conf" "$BROWSER_DROPIN/50-mom-display.conf"
    ;;
esac
REMOTE_UNIT="/home/$KIOSK_USER/.config/systemd/user/tv-kiosk-remote.service"
REMOTE_CHANGED=false
# Older dual-output Miami installations pinned each HDMI via separate scripts.
# Keep both units and port assignments but use a single input decoder.
PRIMARY_CEC="/home/$KIOSK_USER/.config/systemd/user/tv-kiosk-miami-cec.service"
if grep -Fq 'miami-tv-cec.py listen' "$PRIMARY_CEC" 2>/dev/null &&
   grep -Fq 'miami-tv-cec.py secondary' "$REMOTE_UNIT.d/90-miami-display-routing.conf" 2>/dev/null; then
  for port in 0 1; do
    unit=$PRIMARY_CEC
    if [ "$port" = 1 ]; then unit=$REMOTE_UNIT; fi
    install -d -o "$KIOSK_USER" -g "$KIOSK_USER" -m 0755 "$unit.d"
    if ! cmp -s "$APP_DIR/systemd/pitv-cec-$port.conf" "$unit.d/95-pitv-port.conf"; then
      install -m 0644 -o "$KIOSK_USER" -g "$KIOSK_USER" "$APP_DIR/systemd/pitv-cec-$port.conf" "$unit.d/95-pitv-port.conf"
      REMOTE_CHANGED=true
    fi
  done
fi
if ! cmp -s "$APP_DIR/systemd/tv-kiosk-remote.service" "$REMOTE_UNIT"; then
  install -m 0644 -o "$KIOSK_USER" -g "$KIOSK_USER" "$APP_DIR/systemd/tv-kiosk-remote.service" "$REMOTE_UNIT"
  REMOTE_CHANGED=true
fi
# Mom's kiosk.env is root-only. Pass just its non-secret role to the user
# remote listener without changing other variants or display modes.
case "${KIOSK_VARIANT:-auto}:$HARDWARE_MODEL" in
  mom:*"Raspberry Pi 4"*|mom:*"Raspberry Pi 5"*)
    REMOTE_DROPIN="$REMOTE_UNIT.d"
    install -d -m 0755 -o "$KIOSK_USER" -g "$KIOSK_USER" "$REMOTE_DROPIN"
    if ! cmp -s "$APP_DIR/systemd/tv-kiosk-remote-mom.conf" "$REMOTE_DROPIN/50-mom-panel.conf"; then
      install -m 0644 -o "$KIOSK_USER" -g "$KIOSK_USER" \
        "$APP_DIR/systemd/tv-kiosk-remote-mom.conf" "$REMOTE_DROPIN/50-mom-panel.conf"
      REMOTE_CHANGED=true
    fi
    ;;
esac
AUDIO_UNIT="/home/$KIOSK_USER/.config/systemd/user/tv-kiosk-audio.service"
AUDIO_CHANGED=false
if ! cmp -s "$APP_DIR/systemd/tv-kiosk-audio.service" "$AUDIO_UNIT"; then
  install -m 0644 -o "$KIOSK_USER" -g "$KIOSK_USER" "$APP_DIR/systemd/tv-kiosk-audio.service" "$AUDIO_UNIT"
  AUDIO_CHANGED=true
fi
CHIME_UNIT="/home/$KIOSK_USER/.config/systemd/user/tv-kiosk-chime.service"
if ! cmp -s "$APP_DIR/systemd/tv-kiosk-chime.service" "$CHIME_UNIT"; then
  install -m 0644 -o "$KIOSK_USER" -g "$KIOSK_USER" "$APP_DIR/systemd/tv-kiosk-chime.service" "$CHIME_UNIT"
fi
install -d -m 0755 -o "$KIOSK_USER" -g "$KIOSK_USER" "/home/$KIOSK_USER/.config/systemd/user/default.target.wants"
DISPLAY_DISABLED="/home/$KIOSK_USER/.config/tv-kiosk/display-disabled"
if [ -e "$DISPLAY_DISABLED" ]; then
  rm -f "/home/$KIOSK_USER/.config/systemd/user/default.target.wants/tv-kiosk-browser.service"
else
  ln -sf ../tv-kiosk-browser.service "/home/$KIOSK_USER/.config/systemd/user/default.target.wants/tv-kiosk-browser.service"
fi
ln -sf ../tv-kiosk-remote.service "/home/$KIOSK_USER/.config/systemd/user/default.target.wants/tv-kiosk-remote.service"
ln -sf ../tv-kiosk-audio.service "/home/$KIOSK_USER/.config/systemd/user/default.target.wants/tv-kiosk-audio.service"
ln -sf ../tv-kiosk-chime.service "/home/$KIOSK_USER/.config/systemd/user/default.target.wants/tv-kiosk-chime.service"

# Commit helpers, protected request units, and the browser unit to storage before any browser
# load is started. This protects the installation if an undervoltage reset occurs.
sync

if pgrep -x labwc >/dev/null 2>&1; then
  pkill -HUP -x labwc || true
fi

# The kiosk does not need a desktop shell or panel behind Chromium. Removing
# them saves roughly 40 MB on the Pi and leaves a clean background during boot.
pkill -u "$KIOSK_USER" -f '/usr/bin/lwrespawn /usr/bin/pcmanfm-pi' 2>/dev/null || true
pkill -u "$KIOSK_USER" -f '/usr/bin/lwrespawn /usr/bin/wf-panel-pi' 2>/dev/null || true
pkill -u "$KIOSK_USER" -x pcmanfm 2>/dev/null || true
pkill -u "$KIOSK_USER" -x wf-panel-pi 2>/dev/null || true

if [ -S "/run/user/$KIOSK_UID/bus" ]; then
  runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --user daemon-reload || true
  if [ -e "$DISPLAY_DISABLED" ]; then
    runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --no-block --user disable --now tv-kiosk-browser.service || true
  else
    runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --user enable tv-kiosk-browser.service || true
  fi
  if [ -f "/home/$KIOSK_USER/.config/tv-kiosk/browser-controller.py" ]; then
    pkill -u "$KIOSK_USER" -f "/home/$KIOSK_USER/.config/tv-kiosk/browser-controller.py" 2>/dev/null || true
    rm -f "/home/$KIOSK_USER/.config/tv-kiosk/browser-controller.py"
    BROWSER_CHANGED=true
  fi
  if [ "$BROWSER_CHANGED" = true ] && [ ! -e "$DISPLAY_DISABLED" ]; then
    runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --no-block --user restart tv-kiosk-browser.service || true
  fi
  runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --user enable tv-kiosk-remote.service || true
  if [ "$REMOTE_CHANGED" = true ] || ! pgrep -u "$KIOSK_USER" -f "$APP_DIR/scripts/rahamin-kiosk-remote" >/dev/null 2>&1; then
    runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --no-block --user restart tv-kiosk-remote.service || true
  fi
  runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --user enable tv-kiosk-audio.service || true
  runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --user enable tv-kiosk-chime.service || true
  if [ "$AUDIO_CHANGED" = true ] || ! runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --user is-active --quiet tv-kiosk-audio.service; then
    runuser -u "$KIOSK_USER" -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --no-block --user restart tv-kiosk-audio.service || true
  fi
fi

/usr/local/sbin/rahamin-kiosk-cleanup
