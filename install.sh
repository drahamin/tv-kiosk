#!/bin/sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "Run this installer as root: sudo ./install.sh" >&2
  exit 1
fi

SOURCE_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
APP_DIR=/opt/tv-kiosk
KIOSK_USER=${KIOSK_USER:-kiosk}
KIOSK_PORT=${KIOSK_PORT:-8999}
KIOSK_UPDATE_BRANCH=${KIOSK_UPDATE_BRANCH:-main}
KIOSK_PROFILE=${KIOSK_PROFILE:-auto}
KIOSK_VARIANT=${KIOSK_VARIANT:-auto}
BAIAMONTE_TV_URL=${BAIAMONTE_TV_URL:-http://192.168.0.10:8123}
MOM_EDGE_ENV=${MOM_EDGE_ENV:-/etc/tv-kiosk/mom-cloudflare.env}
if [ -r "$MOM_EDGE_ENV" ]; then
  . "$MOM_EDGE_ENV"
fi
MOM_BAIAMONTE_ORIGIN=${MOM_BAIAMONTE_ORIGIN:-}
MOM_MIAMI_ADSB_ORIGIN=${MOM_MIAMI_ADSB_ORIGIN:-}
MOM_MIAMI_AIRPORT_ORIGIN=${MOM_MIAMI_AIRPORT_ORIGIN:-}
MOM_MIAMI_AIS_ORIGIN=${MOM_MIAMI_AIS_ORIGIN:-}
CLOUDFLARE_ACCESS_CLIENT_ID=${CLOUDFLARE_ACCESS_CLIENT_ID:-}
CLOUDFLARE_ACCESS_CLIENT_SECRET=${CLOUDFLARE_ACCESS_CLIENT_SECRET:-}
WIFI_PRIMARY_SSID=${WIFI_PRIMARY_SSID:-Home}
WIFI_SECONDARY_SSID=${WIFI_SECONDARY_SSID:-Baiamonte}
WIFI_PSK=${WIFI_PSK:-}
WIFI_PRIMARY_PSK=${WIFI_PRIMARY_PSK:-$WIFI_PSK}
WIFI_SECONDARY_PSK=${WIFI_SECONDARY_PSK:-$WIFI_PSK}
CLOUDCONNEXA_PROFILE_FILE=${CLOUDCONNEXA_PROFILE_FILE:-}

HARDWARE_MODEL=$(tr -d '\000' < /proc/device-tree/model 2>/dev/null || printf 'Raspberry Pi')
HARDWARE_PROFILE=$(KIOSK_PROFILE="$KIOSK_PROFILE" KIOSK_HARDWARE_MODEL="$HARDWARE_MODEL" sh "$SOURCE_DIR/scripts/detect-hardware-profile")
case "$KIOSK_VARIANT" in
  auto)
    if [ "$HARDWARE_PROFILE" = zero ]; then
      INSTALL_VARIANT=baiamonte
    else
      INSTALL_VARIANT=rahamin
    fi
    ;;
  baiamonte|rahamin|mom) INSTALL_VARIANT=$KIOSK_VARIANT ;;
  *)
    echo "KIOSK_VARIANT must be auto, baiamonte, rahamin, or mom" >&2
    exit 1
    ;;
esac
if { [ "$INSTALL_VARIANT" = rahamin ] || [ "$INSTALL_VARIANT" = mom ]; } && [ "$HARDWARE_PROFILE" = zero ]; then
  echo "The Rahamin and Mom dual-display kiosks require a Raspberry Pi 3 or newer." >&2
  exit 1
fi
if [ "$INSTALL_VARIANT" = mom ]; then
  [ -z "$CLOUDCONNEXA_PROFILE_FILE" ] || { echo "The Mom kiosk is VPN-free; do not provide CLOUDCONNEXA_PROFILE_FILE" >&2; exit 1; }
  for required in MOM_BAIAMONTE_ORIGIN MOM_MIAMI_ADSB_ORIGIN MOM_MIAMI_AIRPORT_ORIGIN MOM_MIAMI_AIS_ORIGIN CLOUDFLARE_ACCESS_CLIENT_ID CLOUDFLARE_ACCESS_CLIENT_SECRET; do
    eval "value=\${$required:-}"
    [ -n "$value" ] || { echo "The Mom kiosk requires $required" >&2; exit 1; }
  done
fi
echo "Installing $INSTALL_VARIANT kiosk on $HARDWARE_MODEL ($HARDWARE_PROFILE profile)"

if [ "${KIOSK_APT_UPDATED:-0}" != 1 ]; then
  apt-get update
fi
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
  avahi-daemon cec-utils git labwc lightdm network-manager openssh-server pipewire pipewire-pulse python3 qrencode wireplumber wtype
if [ "$INSTALL_VARIANT" != mom ]; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends network-manager-openvpn openvpn
fi
if [ "$HARDWARE_PROFILE" = zero ]; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends cog zram-tools
else
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends chromium
fi
if [ "$INSTALL_VARIANT" = mom ]; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends nginx-light
  KIOSK_APT_UPDATED=1 sh "$SOURCE_DIR/scripts/install-mom-xwayland.sh" "$INSTALL_VARIANT" "$HARDWARE_MODEL" ||
    echo "Mom XWayland provisioning failed; single-screen Miami will remain available." >&2
fi

if ! id "$KIOSK_USER" >/dev/null 2>&1; then
  useradd --create-home --shell /bin/bash "$KIOSK_USER"
fi

groupadd --force autologin
groupadd --force nopasswdlogin
usermod --append --groups autologin,nopasswdlogin "$KIOSK_USER"
for group in audio video render input plugdev netdev tty; do
  if getent group "$group" >/dev/null 2>&1; then
    usermod --append --groups "$group" "$KIOSK_USER"
  fi
done

if [ "$SOURCE_DIR" != "$APP_DIR" ]; then
  rm -rf "$APP_DIR"
  mkdir -p "$APP_DIR"
  cp -a "$SOURCE_DIR"/. "$APP_DIR"/
fi

chown -R root:root "$APP_DIR"
chmod +x "$APP_DIR/app/server.py" "$APP_DIR/scripts/update-kiosk.sh" "$APP_DIR/scripts/launch-browser.sh" "$APP_DIR/scripts/browser-controller.py" "$APP_DIR/scripts/startup-chime.py" "$APP_DIR/scripts/apply-system-config.sh" "$APP_DIR/scripts/detect-hardware-profile" "$APP_DIR/scripts/rahamin-kiosk-network" "$APP_DIR/scripts/rahamin-kiosk-cleanup" "$APP_DIR/scripts/rahamin-kiosk-action" "$APP_DIR/scripts/rahamin-kiosk-remote" "$APP_DIR/scripts/rahamin-kiosk-audio" "$APP_DIR/scripts/rahamin-kiosk-chime" "$APP_DIR/scripts/rahamin-kiosk-cloudconnexa" "$APP_DIR/scripts/rahamin-kiosk-mom-edge"

mkdir -p /etc/tv-kiosk /etc/lightdm/lightdm.conf.d "/home/$KIOSK_USER/.config/openbox" "/home/$KIOSK_USER/.config/labwc" "/home/$KIOSK_USER/.config/tv-kiosk"
if [ -n "$CLOUDCONNEXA_PROFILE_FILE" ]; then
  install -m 0600 "$CLOUDCONNEXA_PROFILE_FILE" /etc/tv-kiosk/cloudconnexa-baiamonte-dashboard.ovpn
fi
if [ "$INSTALL_VARIANT" = mom ]; then
  umask 077
  python3 - "$MOM_EDGE_ENV" "$MOM_BAIAMONTE_ORIGIN" "$MOM_MIAMI_ADSB_ORIGIN" "$MOM_MIAMI_AIRPORT_ORIGIN" "$MOM_MIAMI_AIS_ORIGIN" "$CLOUDFLARE_ACCESS_CLIENT_ID" "$CLOUDFLARE_ACCESS_CLIENT_SECRET" <<'PY'
import shlex
import sys
from pathlib import Path

keys = (
    "MOM_BAIAMONTE_ORIGIN",
    "MOM_MIAMI_ADSB_ORIGIN",
    "MOM_MIAMI_AIRPORT_ORIGIN",
    "MOM_MIAMI_AIS_ORIGIN",
    "CLOUDFLARE_ACCESS_CLIENT_ID",
    "CLOUDFLARE_ACCESS_CLIENT_SECRET",
)
target = Path(sys.argv[1])
target.write_text("".join(f"{key}={shlex.quote(value)}\n" for key, value in zip(keys, sys.argv[2:])), encoding="utf-8")
PY
  chmod 0600 "$MOM_EDGE_ENV"
  rm -f /etc/tv-kiosk/cloudconnexa-baiamonte-dashboard.ovpn
fi
cat > /etc/tv-kiosk/kiosk.env <<EOF
KIOSK_PORT=$KIOSK_PORT
KIOSK_UPDATE_BRANCH=$KIOSK_UPDATE_BRANCH
KIOSK_HARDWARE_PROFILE=$HARDWARE_PROFILE
KIOSK_VARIANT=$INSTALL_VARIANT
EOF

cat > /etc/lightdm/lightdm.conf.d/50-tv-kiosk.conf <<EOF
[Seat:*]
autologin-user=$KIOSK_USER
autologin-user-timeout=0
autologin-session=labwc
user-session=labwc
xserver-command=X -s 0 -dpms
EOF

cp "$APP_DIR/session/openbox-autostart" "/home/$KIOSK_USER/.config/openbox/autostart"
cp "$APP_DIR/session/labwc-autostart" "/home/$KIOSK_USER/.config/labwc/autostart"
cp "$APP_DIR/session/labwc-rc.xml" "/home/$KIOSK_USER/.config/labwc/rc.xml"
if [ ! -e "/home/$KIOSK_USER/.config/tv-kiosk/kiosk.json" ]; then
  if [ "$INSTALL_VARIANT" = baiamonte ]; then
    if [ "$HARDWARE_PROFILE" = zero ]; then
      DEFAULT_CONFIG="$APP_DIR/config/kiosk-zero.json"
    else
      DEFAULT_CONFIG="$APP_DIR/config/kiosk-baiamonte.json"
    fi
    cp "$DEFAULT_CONFIG" "/home/$KIOSK_USER/.config/tv-kiosk/kiosk.json"
    python3 - "$BAIAMONTE_TV_URL" "/home/$KIOSK_USER/.config/tv-kiosk/kiosk.json" <<'PY'
import json, sys
url, target = sys.argv[1:]
with open(target, encoding="utf-8") as handle:
    config = json.load(handle)
config["pages"][0]["url"] = url
with open(target, "w", encoding="utf-8") as handle:
    json.dump(config, handle, indent=2)
    handle.write("\n")
PY
  elif [ "$INSTALL_VARIANT" = mom ]; then
    cp "$APP_DIR/config/kiosk-mom.json" "/home/$KIOSK_USER/.config/tv-kiosk/kiosk.json"
  else
    cp "$APP_DIR/config/kiosk.json" "/home/$KIOSK_USER/.config/tv-kiosk/kiosk.json"
  fi
  if [ "$INSTALL_VARIANT" = mom ] || [ "$INSTALL_VARIANT" = rahamin ]; then
    python3 - "$APP_DIR/app" "/home/$KIOSK_USER/.config/tv-kiosk/kiosk.json" "$HARDWARE_MODEL" <<'PY'
import json, sys
from pathlib import Path
sys.path.insert(0,sys.argv[1])
import sites
path = Path(sys.argv[2])
cfg = json.loads(path.read_text())
cfg.update(title="Pi TV Kiosk", pages=[dict(name="Miami",url=sites.LOCAL["miami"],enabled=True)],
           secondary_display_url=sites.LOCAL["baiamonte"],
           secondary_display_enabled=any(model in sys.argv[3] for model in ("Raspberry Pi 4","Raspberry Pi 5")))
sites.store(path,sites.normalize(cfg))
PY
  fi
fi
if [ "$INSTALL_VARIANT" = mom ]; then
  "$APP_DIR/scripts/rahamin-kiosk-mom-edge"
fi
chown -R "$KIOSK_USER:$KIOSK_USER" "/home/$KIOSK_USER"
chmod +x "/home/$KIOSK_USER/.config/openbox/autostart"
chmod +x "/home/$KIOSK_USER/.config/labwc/autostart"

# Direct installs can preload the same two roaming Wi-Fi choices as the image.
# Existing image profiles are updated in place, while Ethernet remains DHCP.
if [ -n "$WIFI_PRIMARY_PSK" ] || [ -n "$WIFI_SECONDARY_PSK" ]; then
  for wifi_slot in primary secondary; do
    if [ "$wifi_slot" = primary ]; then
      wifi_ssid=$WIFI_PRIMARY_SSID
      wifi_password=$WIFI_PRIMARY_PSK
      wifi_priority=20
    else
      wifi_ssid=$WIFI_SECONDARY_SSID
      wifi_password=$WIFI_SECONDARY_PSK
      wifi_priority=10
    fi
    [ -n "$wifi_ssid" ] && [ -n "$wifi_password" ] || continue
    wifi_name="Rahamin WiFi $wifi_ssid"
    nmcli connection show "$wifi_name" >/dev/null 2>&1 || nmcli connection add type wifi ifname wlan0 con-name "$wifi_name" ssid "$wifi_ssid"
    nmcli connection modify "$wifi_name" connection.autoconnect yes connection.autoconnect-priority "$wifi_priority" connection.autoconnect-retries 0 802-11-wireless.band bg 802-11-wireless.hidden yes 802-11-wireless.powersave 2 ipv4.method auto ipv6.method auto wifi-sec.key-mgmt wpa-psk wifi-sec.psk "$wifi_password"
  done
fi

"$APP_DIR/scripts/apply-system-config.sh"

install -m 0644 "$APP_DIR/systemd/tv-kiosk-web.service" /etc/systemd/system/
install -m 0644 "$APP_DIR/systemd/tv-kiosk-update.service" /etc/systemd/system/
install -m 0644 "$APP_DIR/systemd/tv-kiosk-update.timer" /etc/systemd/system/

systemctl daemon-reload
systemctl enable avahi-daemon.service ssh.service tv-kiosk-web.service tv-kiosk-update.timer lightdm.service
systemctl set-default graphical.target

echo "Rahamin Kiosk installed. Reboot to start the full-screen display."
