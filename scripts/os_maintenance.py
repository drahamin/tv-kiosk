"""Conservative package maintenance on the installed Raspberry Pi OS release."""
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path("/var/lib/pi-tv-os")
REPORT = ROOT / "status.json"


def run(*args):
    return subprocess.check_output(args, text=True, env=dict(
        os.environ, LC_ALL="C", DEBIAN_FRONTEND="noninteractive", NEEDRESTART_MODE="l"))


def guard():
    if int(run("vcgencmd","get_throttled").strip().split("=")[1],16) & 15:
        return "power"
    if int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) >= 78000:
        return "hot"
    if shutil.disk_usage("/").free < 3 * 1024**3 or shutil.disk_usage("/boot/firmware").free < 128 * 1024**2:
        return "space"
    if run("dpkg","--audit").strip():
        return "repair"


def save(data, state):
    data.update(state=state, at=int(time.time()))
    tmp = REPORT.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(REPORT)


def maintain(mode):
    data = json.loads(REPORT.read_text()) if REPORT.exists() else {}
    if mode in ("pause","resume"):
        if mode=="pause":
            (ROOT/"paused").touch()
        else:
            (ROOT/"paused").unlink(missing_ok=True)
        return
    if mode=="auto" and (ROOT/"paused").exists():
        return
    if mode=="initial" and data.get("checked"):
        return
    try:
        reason = guard()
        if reason:
            return save(data,reason)
        save(data,"checking")
        run("apt-get","-o","Acquire::Retries=2","--error-on=any","update")
        def pending():
            return [line.split()[1] for line in run("apt-get","-s","dist-upgrade").splitlines()
                    if line.startswith("Inst ")]
        packages = pending()
        data.update(pending=len(packages),checked=int(time.time()))
        if data["pending"] and mode in ("auto","install"):
            opts = ["apt-get","-y","--no-remove","-o","Dpkg::Options::=--force-confold"]
            save(data,"downloading")
            run(*opts,"--download-only","dist-upgrade")
            reason = guard()
            if reason:
                return save(data,reason)
            save(data,"installing")
            run(*opts,"--no-download","dist-upgrade")
            if any(pkg.startswith(("linux-image-","raspi-firmware","raspberrypi-kernel","raspberrypi-bootloader")) for pkg in packages):
                (ROOT/"kernel-boot").write_text(Path("/proc/sys/kernel/random/boot_id").read_text())
            data.update(installed=int(time.time()),pending=len(pending()))
        save(data,"pending" if data["pending"] else "current")
    except Exception:
        save(data,"failed")
        raise


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode not in ("auto","initial","check","install","pause","resume"):
        sys.exit(2)
    with (ROOT/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        maintain(mode)
