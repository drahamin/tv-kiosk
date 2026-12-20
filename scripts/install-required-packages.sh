#!/bin/sh
# Run from either the verified target tree (before merge) or local setup.
set -eu
if [ -r /etc/tv-kiosk/kiosk.env ]; then
  . /etc/tv-kiosk/kiosk.env
fi
BROWSER_PACKAGE=
MOM_PACKAGE=
if [ "${KIOSK_HARDWARE_PROFILE:-multi}" = zero ] && ! command -v cog >/dev/null 2>&1; then
  BROWSER_PACKAGE=cog
elif [ "${KIOSK_HARDWARE_PROFILE:-multi}" != zero ] && ! command -v chromium >/dev/null 2>&1; then
  BROWSER_PACKAGE=chromium
fi
BAIAMONTE_EDGE_STAGE="/home/${KIOSK_USER:-kiosk}/.config/tv-kiosk/baiamonte-cloudflare.env"
BAIAMONTE_EDGE_ENV=/etc/tv-kiosk/baiamonte-cloudflare.env
if { [ "${KIOSK_VARIANT:-auto}" = mom ] || { [ "${KIOSK_VARIANT:-auto}" = baiamonte ] && { [ -s "$BAIAMONTE_EDGE_ENV" ] || [ -s "$BAIAMONTE_EDGE_STAGE" ]; }; }; } && ! command -v nginx >/dev/null 2>&1; then
  MOM_PACKAGE=nginx-light
fi
VPN_PACKAGES=
if [ "${KIOSK_VARIANT:-auto}" != mom ] && { ! command -v openvpn >/dev/null 2>&1 || ! dpkg-query -W -f='${Status}' network-manager-openvpn 2>/dev/null | grep -q 'install ok installed'; }; then
  VPN_PACKAGES="network-manager-openvpn openvpn"
fi
if ! command -v cec-ctl >/dev/null 2>&1 || ! command -v cec-client >/dev/null 2>&1 || ! command -v wtype >/dev/null 2>&1 || ! command -v labwc >/dev/null 2>&1 || ! command -v wlr-randr >/dev/null 2>&1 || ! command -v xdotool >/dev/null 2>&1 || [ -n "$VPN_PACKAGES$BROWSER_PACKAGE$MOM_PACKAGE" ]; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends cec-utils v4l-utils labwc wlr-randr wtype xdotool $VPN_PACKAGES $BROWSER_PACKAGE $MOM_PACKAGE
fi
