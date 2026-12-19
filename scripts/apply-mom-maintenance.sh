#!/bin/sh
# Never provision a tunnel or touch an existing generic cloudflared service.
set -eu
[ "${1:-}" = mom ] || exit 0
[ "$(id -u)" -eq 0 ] || exit 1

APP_DIR=${KIOSK_APP_DIR:-/opt/tv-kiosk}
TOKEN=/etc/tv-kiosk/mom-maintenance.token
UNIT=tv-kiosk-mom-maintenance.service
DEST=/etc/systemd/system/$UNIT
[ -s "$TOKEN" ] && [ -f "$TOKEN" ] && [ ! -L "$TOKEN" ] || exit 0
case "$(stat -c '%u:%g:%a' "$TOKEN")" in
  0:0:400|0:0:600) ;;
  *) echo "Mom maintenance tunnel not started: token must be root-only" >&2; exit 1 ;;
esac
# Keep the supported standalone installation on existing offsite units.
# Neither the per-device assignment nor the installer belongs in this release.
standalone=/usr/local/libexec/pi-tv-mom-maintenance/cloudflared
if [ -x "$standalone" ] && [ -f "$DEST" ] &&
   grep -Fq "ExecStart=$standalone tunnel " "$DEST"; then
  systemctl enable --now --no-block "$UNIT"
  exit 0
fi
if [ ! -x /usr/bin/cloudflared ]; then
  echo "Mom maintenance tunnel not started: install the supported cloudflared package" >&2
  exit 1
fi
if ! cmp -s "$APP_DIR/systemd/$UNIT" "$DEST"; then
  install -m 0644 "$APP_DIR/systemd/$UNIT" "$DEST"
  systemctl daemon-reload
fi
# Do not restart a healthy tunnel during routine kiosk updates.
systemctl enable --now --no-block "$UNIT"
