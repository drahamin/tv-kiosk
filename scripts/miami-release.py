"""Fetch signed main releases only from Miami HA. stdout is the verified commit."""
import base64
import hashlib
import io
import zipfile
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import tempfile
from urllib.request import Request, build_opener, ProxyHandler

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fleet

CLOUD = "https://kiosk-checkin.rhmproxy.com"
RECOVERY = "https://raw.githubusercontent.com/drahamin/tv-kiosk/miami-recovery"
REPO = "https://github.com/drahamin/tv-kiosk.git"
LIMIT = 24 * 1024**2


def mom_access(path):
    """Use the installed Mom edge identity only for the fixed HA origin."""
    if os.getuid() != 0 or os.environ.get("KIOSK_VARIANT") != "mom":
        return "", ""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            meta = os.fstat(stream.fileno())
            if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != 0 or
                    meta.st_mode & 0o077 or meta.st_size > 8192):
                return "", ""
            fields = {}
            for line in stream.read(8193).decode("ascii").splitlines():
                name, _, value = line.partition("=")
                if name in ("CLOUDFLARE_ACCESS_CLIENT_ID","CLOUDFLARE_ACCESS_CLIENT_SECRET"):
                    token, = shlex.split(value)
                    if name in fields or not re.fullmatch(r"[A-Za-z0-9._-]{8,256}", token):
                        return "", ""
                    fields[name] = token
            return fields["CLOUDFLARE_ACCESS_CLIENT_ID"], fields["CLOUDFLARE_ACCESS_CLIENT_SECRET"]
    except (OSError, ValueError, KeyError):
        return "", ""


def access():
    if os.getuid() != 0:
        return fleet.ACCESS_ID, fleet.ACCESS_SECRET
    pair = fleet.installed_access(Path("/etc/tv-kiosk/fleet-reporting.env"))
    if all(pair):
        return pair
    pair = mom_access(Path("/etc/tv-kiosk/mom-cloudflare.env"))
    if all(pair):
        return pair
    try:
        raw = subprocess.check_output(
            ["runuser", "-u", "kiosk", "--", "head", "-c", "601",
             "/home/kiosk/.config/tv-kiosk/fleet-reporting.env"],
            timeout=4, stderr=subprocess.DEVNULL)
        fields = dict(line.split("=",1) for line in raw.decode("ascii").splitlines())
        values = tuple(fields.get("KIOSK_FLEET_ACCESS_"+k,"") for k in ("ID","SECRET"))
        if all(re.fullmatch(r"[A-Za-z0-9._-]{8,256}",v) for v in values):
            return values
        return "", ""
    except (OSError, ValueError, subprocess.SubprocessError):
        return "", ""


def get(origin, path, limit):
    headers = {"User-Agent": "Pi-TV-Kiosk/1.0"}
    if origin == CLOUD:
        client, secret = access()
        if not client or not secret:
            raise ValueError("Access unavailable")
        headers.update({"CF-Access-Client-Id":client, "CF-Access-Client-Secret":secret})
    opener = build_opener(ProxyHandler({}), fleet.Direct())
    with opener.open(Request(origin + path, headers=headers), timeout=4 if limit == 4096 else 30) as response:
        body = response.read(limit+1)
        if response.status != 200 or len(body) > limit:
            raise ValueError("Invalid response")
        return body


def verified_release(origin, folder):
    return verify_manifest(get(origin, "/release", 4096), folder)


def verify_manifest(raw, folder):
    release = json.loads(raw)
    (folder/"public").write_bytes(base64.b64decode(fleet.MANAGER))
    (folder/"message").write_text(release["message"])
    (folder/"sig").write_bytes(base64.b64decode(release["signature"], validate=True))
    subprocess.run(["openssl","pkeyutl","-verify","-pubin","-keyform","DER","-inkey",folder/"public",
                    "-rawin","-in",folder/"message","-sigfile",folder/"sig"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    data = json.loads(release["message"])
    commit, digest = data["commit"], data["sha256"]
    if (data["type"] != "pi-tv-release-v1" or not re.fullmatch("[0-9a-f]{40}", commit)
            or not re.fullmatch("[0-9a-f]{64}", digest)):
        raise ValueError("Invalid release")
    return commit, digest


def unpack_offline(payload, folder):
    """Only the unprivileged admin reads ZIPs. Never extract paths."""
    if len(payload) > LIMIT + 65536:
        raise ValueError("Package too large")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        if sorted(archive.namelist()) != ["main.bundle", "release"]:
            raise ValueError("Unexpected package contents")
        for item in archive.infolist():
            if item.compress_type != zipfile.ZIP_STORED or item.flag_bits & 1 or item.file_size > (
                    4096 if item.filename == "release" else LIMIT):
                raise ValueError("Invalid package format")
        manifest = archive.read("release")
        commit, digest = verify_manifest(manifest, folder)
        bundle = archive.read("main.bundle")
        if hashlib.sha256(bundle).hexdigest() != digest:
            raise ValueError("Bundle checksum mismatch")
        return commit, len(manifest).to_bytes(4,"big") + manifest + bundle


def offline_target(path, folder, current):
    # Reverify the exact bytes used by Git, even if staging changed after upload.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Invalid staging file")
        path.unlink()
        length = int.from_bytes(stream.read(4),"big")
        if not 0 < length <= 4096:
            raise ValueError("Invalid manifest size")
        commit, digest = verify_manifest(stream.read(length), folder)
        bundle = stream.read(LIMIT+1)
        if len(bundle)>LIMIT or hashlib.sha256(bundle).hexdigest()!=digest:
            raise ValueError("Invalid offline bundle")
    if commit == current:
        raise ValueError("Already installed")
    (folder/"main.bundle").write_bytes(bundle)
    return commit


def fetch(origin, folder, current):
    commit, digest = verified_release(origin, folder)
    if current != commit:
        bundle = get(origin, "/releases/"+digest, LIMIT)
        if hashlib.sha256(bundle).hexdigest() != digest:
            raise ValueError("Invalid digest")
        (folder/"main.bundle").write_bytes(bundle)
    return commit


def recover(folder, current):
    # This mirror carries only the HA-signed manifest. Never trust GitHub
    # branch heads as release authorization, or send it Cloudflare headers.
    commit, _ = verified_release(RECOVERY, folder)
    if commit == current:
        raise ValueError("No newer recovery release")
    subprocess.run(["git","fetch","--quiet","--no-tags","--no-recurse-submodules",REPO,commit],
                   env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),check=True,timeout=45)
    if subprocess.check_output(["git","rev-parse","FETCH_HEAD"],timeout=5).decode().strip() != commit:
        raise ValueError("Unexpected recovery revision")
    subprocess.run(["git","merge-base","--is-ancestor",current,commit],check=True,timeout=5)
    return commit


def main(current, pending=Path("/home/kiosk/.config/tv-kiosk/offline-update.pending")):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        try:
            staged = stat.S_ISREG(pending.lstat().st_mode)
        except OSError:
            staged = False
        for origin in (("offline",) if staged else (fleet.LOCAL, CLOUD, fleet.EDGE)):
            if origin == "offline":
                try:
                    commit = offline_target(pending, folder, current)
                except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
                    raise SystemExit("Offline package rejected") from None
                break
            try:
                commit = fetch(origin, folder, current)
                break
            except (OSError, ValueError, KeyError, TypeError, HTTPException, subprocess.SubprocessError):
                continue
        else:
            try:
                commit = recover(folder, current)
            except (OSError,ValueError,KeyError,TypeError,HTTPException,subprocess.SubprocessError):
                raise SystemExit("Miami HA unavailable; no verified forward recovery available") from None
            print("Miami HA signed recovery", commit[:7], "via GitHub", file=sys.stderr)
            print(commit)
            return
        print("Miami HA release", commit[:7], "via", origin, file=sys.stderr)
        if current != commit:
            subprocess.run(["git","fetch","--quiet","--no-tags",folder/"main.bundle","refs/heads/main"],
                           check=True, timeout=90)
            if subprocess.check_output(["git","rev-parse","FETCH_HEAD"]).decode().strip() != commit:
                raise SystemExit("Unexpected release commit")
            if origin == "offline":
                subprocess.run(["git","merge-base","--is-ancestor",current,commit],check=True,timeout=10)
        print(commit)


if __name__ == "__main__":
    main(sys.argv[1])
