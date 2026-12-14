#!/bin/sh
set -eu

APP_DIR=${KIOSK_APP_DIR:-/opt/tv-kiosk}
BRANCH=${KIOSK_UPDATE_BRANCH:-main}
UPDATE_LOG=/home/kiosk/.config/tv-kiosk/update.log

# Keep the latest unattended update transcript readable through maintenance
# SSH. The systemd journal is intentionally not available to the kiosk user.
if id kiosk >/dev/null 2>&1 && [ -d /home/kiosk/.config/tv-kiosk ]; then
  install -m 0644 -o kiosk -g kiosk /dev/null "$UPDATE_LOG"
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

if [ "$current" = "$target" ]; then
  # Run once even without new source so older images receive system repairs.
  if [ -x "$APP_DIR/scripts/apply-system-config.sh" ]; then
    "$APP_DIR/scripts/apply-system-config.sh"
  fi
  exit 0
fi

git merge-base --is-ancestor "$current" "$target" || {
  echo "Remote is not a fast-forward update; update skipped"
  exit 1
}

git merge --ff-only "$target"
if [ -x "$APP_DIR/scripts/apply-system-config.sh" ]; then
  "$APP_DIR/scripts/apply-system-config.sh"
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
