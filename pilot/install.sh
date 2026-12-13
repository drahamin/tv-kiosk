#!/bin/sh
set -eu
app=$1
dest=/usr/local/lib/pi-tv-port
install -d -m 0755 "$dest"
for name in wifi_radios.py pitv-manager.py miami-exit.py ethernet-vpn.py; do
  if ! cmp -s "$app/scripts/$name" "$dest/$name"; then
    install -m 0755 "$app/scripts/$name" "$dest/$name"
  fi
done
changed=no
for name in pitv-manager.timer pitv-manager.service pitv-exit.service pi-tv-port.service; do
  if ! cmp -s "$app/pilot/$name" "/etc/systemd/system/$name"; then
    install -m 0644 "$app/pilot/$name" "/etc/systemd/system/$name"
    changed=yes
  fi
done
if [ "$changed" = yes ]; then systemctl daemon-reload; fi
if ! systemctl is-active --quiet pitv-manager.timer; then
  systemctl enable --now pitv-manager.timer
fi
