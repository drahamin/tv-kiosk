#!/bin/sh
set -eu

APP_DIR=${KIOSK_APP_DIR:-/opt/tv-kiosk}
BRANCH=${KIOSK_UPDATE_BRANCH:-main}
UPDATE_LOG_DIR=/var/log/tv-kiosk
UPDATE_LOG=$UPDATE_LOG_DIR/update.log

# Keep the latest unattended update transcript readable through maintenance
# SSH. The systemd journal is intentionally not available to the kiosk user.
# This script runs as root, so the transcript lives in a root-owned
# directory: a file in the kiosk account's own folder could be swapped for a
# link between creation and the redirect below, making root append to any file.
if id kiosk >/dev/null 2>&1 && install -d -m 0755 -o root -g root "$UPDATE_LOG_DIR" && [ ! -L "$UPDATE_LOG_DIR" ]; then
  rm -f "$UPDATE_LOG"
  install -m 0644 -o root -g root /dev/null "$UPDATE_LOG"
  exec >> "$UPDATE_LOG" 2>&1
fi

cd "$APP_DIR"
if systemctl list-units 'tv-kiosk-os@*.service' --state=activating --no-legend | grep -q tv-kiosk-os; then
  echo "OS maintenance active; skipped until next check"
  exit 0
fi

if ! git remote get-url origin >/dev/null 2>&1; then
  # A locally installed image still receives idempotent system repairs.
  if [ -x "$APP_DIR/scripts/apply-system-config.sh" ]; then
    "$APP_DIR/scripts/apply-system-config.sh"
  fi
  echo "No Git origin configured; leaving installed payload unchanged"
  exit 0
fi

if ! git diff --quiet || ! git diff --cached --quiet; then
  echo "Local changes detected; update skipped"
  exit 0
fi

current=$(git rev-parse HEAD)
if [ "$BRANCH" = main ]; then
  if ! target=$(timeout 150 python3 -I "$APP_DIR/scripts/miami-release.py" "$current"); then
    # An interrupted installation can leave the reporting timer or local
    # Cloudflare proxy missing. Repair from the clean installed revision.
    echo "Release check failed; retaining $current and checking local services"
    if [ -x "$APP_DIR/scripts/apply-system-config.sh" ]; then
      "$APP_DIR/scripts/apply-system-config.sh"
    fi
    exit 1
  fi
else
  git fetch --quiet origin "$BRANCH"
  target=$(git rev-parse "origin/$BRANCH")
fi

repair_stamp=/run/pi-tv-kiosk-repair
recently_repaired() {
  # Only skip a redundant setup after a successful signed check. /run is
  # volatile, so each boot and revision still receives a complete pass.
  [ "$BRANCH" = main ] && [ -f "$repair_stamp" ] || return 1
  [ "$(cat "$repair_stamp")" = "$current" ] || return 1
  find "$repair_stamp" -mmin -60 -print | grep -q . || return 1
  find /run/tv-kiosk-reporting/last.json -mmin -3 -print 2>/dev/null | grep -q . || return 1
  for config in /etc/tv-kiosk/* /home/kiosk/.config/tv-kiosk/kiosk.json; do
    [ ! "$config" -nt "$repair_stamp" ] || return 1
  done
  if [ -s /etc/tv-kiosk/mom-cloudflare.env ] || [ -s /etc/tv-kiosk/baiamonte-cloudflare.env ]; then
    systemctl is-active --quiet nginx.service || return 1
  fi
  systemctl is-active tv-kiosk-web.service tv-kiosk-fleet.timer tv-kiosk-action.path tv-kiosk-network.path |
    awk '$0!="active" {failed=1} END {exit (failed || NR!=4)}'
}

if [ "$current" = "$target" ]; then
  if recently_repaired; then
    echo "Current release; recent system repair and reporting healthy"
    exit 0
  fi
  if [ -x "$APP_DIR/scripts/apply-system-config.sh" ]; then
    "$APP_DIR/scripts/apply-system-config.sh"
    printf '%s\n' "$current" > "$repair_stamp" || true
  fi
  exit 0
fi

git merge-base --is-ancestor "$current" "$target" || {
  echo "Remote is not a fast-forward update; update skipped"
  exit 1
}

# Install required dependencies from the verified target before changing HEAD.
# A failed apt operation leaves the current checkout and services in place.
packages=$(git show "$target:scripts/install-required-packages.sh")
if ! sh -eu -c "$packages"; then
  echo "Package preparation failed; retaining $current and retrying on next check" >&2
  exit 1
fi
git merge --ff-only "$target"
if [ -x "$APP_DIR/scripts/apply-system-config.sh" ]; then
  KIOSK_PACKAGES_READY=1 "$APP_DIR/scripts/apply-system-config.sh"
fi
systemctl restart tv-kiosk-web.service
KIOSK_UID=$(id -u kiosk)
if [ -S "/run/user/$KIOSK_UID/bus" ]; then
  runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --no-block --user try-restart tv-kiosk-browser.service || true
  runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --no-block --user try-restart tv-kiosk-remote.service || true
  if [ -f /home/kiosk/.config/systemd/user/tv-kiosk-miami-cec.service.d/95-pitv-port.conf ]; then
    runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --no-block --user try-restart tv-kiosk-miami-cec.service || true
  fi
  # Audible confirmation is reserved for a real installed update, not the
  # routine timer checks that find no new commit.
  runuser -u kiosk -- env XDG_RUNTIME_DIR="/run/user/$KIOSK_UID" systemctl --no-block --user restart tv-kiosk-chime.service || true
fi
