#!/bin/bash
set -eu
cd "$(dirname "$0")"
python3 - <<'PY'
import getpass, os, re, sys
if not sys.stdout.isatty():
    sys.exit("Open this helper in Terminal.")
path = "fleet-reporting.local.env"
if os.path.lexists(path):
    sys.exit("Reporting credentials already saved. No changes made.")
fields = []
for name in ("ID", "SECRET"):
    value = getpass.getpass("Paste Cloudflare reporting Client " + name + " (hidden), then press Return: ").strip()
    if not re.fullmatch(r"[a-zA-Z0-9._-]{8,256}", value):
        sys.exit("Unexpected format. Nothing saved.")
    fields.append("KIOSK_FLEET_ACCESS_" + name + "=" + value)
with os.fdopen(os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600),"w") as out:
    out.write("\n".join(fields) + "\n")
print("Reporting settings saved privately for future kiosk images.")
PY
