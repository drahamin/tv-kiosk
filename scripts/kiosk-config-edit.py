#!/usr/bin/env python3
"""Root-side edits of the kiosk user's kiosk.json without following links.

apply-system-config.sh runs as root, but kiosk.json lives in a folder the
kiosk account controls. Opening it by path would follow a symlink (or a hard
link) planted there and let root rewrite, or chown, an arbitrary file. This
helper opens the file with O_NOFOLLOW, checks the open descriptor itself, and
rewrites the same descriptor, so there is no window to swap the file.

Usage: kiosk-config-edit.py dual-hdmi|baiamonte-edge PATH KIOSK_UID KIOSK_GID
Exit status 0 only after a successful edit. Refused edits return 1.
"""
import json
import os
import stat
import sys

BAIAMONTE_LOCAL = ("http://192.168.0.10:8101", "http://192.168.0.10:8123")
BAIAMONTE_EDGE = "http://127.0.0.1:18101"


def dual_hdmi(config):
    config["secondary_display_enabled"] = True
    config.setdefault("secondary_display_url", "http://192.168.0.10:8123")
    config.setdefault("secondary_zoom_percent", 100)
    return config


def baiamonte_edge(config):
    for page in config.get("pages", []):
        if page.get("enabled") and str(page.get("url", "")).startswith(BAIAMONTE_LOCAL):
            page["url"] = BAIAMONTE_EDGE
    return config


EDITS = {"dual-hdmi": dual_hdmi, "baiamonte-edge": baiamonte_edge}


def edit(mode, path, owner_uid, owner_gid):
    change = EDITS[mode]
    try:
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        print(f"kiosk.json not edited: {exc.strerror}", file=sys.stderr)
        return False
    with os.fdopen(fd, "r+", encoding="utf-8") as handle:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1
                or meta.st_uid != owner_uid or meta.st_size > 1024 * 1024):
            print("kiosk.json not edited: not a regular file owned by the kiosk user", file=sys.stderr)
            return False
        config = json.load(handle)
        if not isinstance(config, dict):
            print("kiosk.json not edited: unexpected contents", file=sys.stderr)
            return False
        updated = change(config)
        handle.seek(0)
        handle.truncate()
        json.dump(updated, handle, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(fd)
        if (meta.st_uid, meta.st_gid) != (owner_uid, owner_gid):
            # Same descriptor, so this cannot be redirected to another file.
            os.fchown(fd, owner_uid, owner_gid)
    return True


if __name__ == "__main__":
    mode, target, uid, gid = sys.argv[1:]
    sys.exit(0 if edit(mode, target, int(uid), int(gid)) else 1)
