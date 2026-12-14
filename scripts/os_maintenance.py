"""Conservative package maintenance on the installed Raspberry Pi OS release."""
import fcntl
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path("/var/lib/pi-tv-os")
REPORT = ROOT / "status.json"
PLAN = ("--no-remove", "--with-new-pkgs", "upgrade")
KERNEL = "6.18.65+rpt-rpi-v8"
KVERSION = "1:6.18.65-1+rpt1"
ADVANCED = {
    "libcamera0.8": "0.8.0+rpt20261104-1",
    "libcamera-ipa": "0.8.0+rpt20261104-1",
    "librpicam-app1": "1.15.0-1",
    "rpicam-apps-core": "1.15.0-1",
    "linux-base-rpi-v8:arm64": KVERSION,
    "linux-image-rpi-v8:arm64": KVERSION,
    f"linux-base-{KERNEL}:arm64": KVERSION,
    f"linux-image-{KERNEL}:arm64": KVERSION,
}
TARGET = ("--no-install-recommends", "install", *(f"{k}={v}" for k,v in ADVANCED.items()))


def validate_transition(output):
    installs = re.findall(r"^Inst (\S+) (?:\[[^\]]+\] )?\((\S+) ", output, re.M)
    removed = re.findall(r"^(?:Remv|Purg) (\S+)", output, re.M)
    if (len(installs)!=len(ADVANCED) or dict(installs)!=ADVANCED or
            removed!=["libcamera0.7"] or
            not re.search(r"^Remv libcamera0\.7 \[(?:0\.7\.1\+rpt20260609-1|0\.7\.2\+rpt20260817-1)\]",output,re.M) or
            not re.search(r"^5 upgraded, 3 newly installed, 1 to remove and 0 not upgraded\.",output,re.M)):
        raise ValueError("Not the reviewed camera/kernel transition")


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


def check_plan(data):
    data.pop("preview",None)
    # Use the same solver for all three stages. A dist-upgrade can require
    # removing a library, blocking even unrelated updates under --no-remove.
    output = run("apt-get","-s",*PLAN)
    summary = re.search(r"(\d+) upgraded, (\d+) newly installed, (\d+) to remove and (\d+) not upgraded", output)
    packages = [line.split()[1] for line in output.splitlines() if line.startswith("Inst ")]
    if (not summary or int(summary[3]) or re.search(r"^Remv ",output,re.M)
            or len(packages) != int(summary[1])+int(summary[2])):
        raise ValueError("Unexpected APT plan")
    data.update(pending=len(packages), held=int(summary[4]), checked=int(time.time()))
    return packages


def preview():
    # Read-only solver output for review. Never used as installation input.
    output=run("apt-get","-s","--no-install-recommends","dist-upgrade")
    rows=[]
    for line in output.splitlines():
        m=re.match(r"^(Inst|Remv|Purg) (\S+)(?: \[([^\]]+)\])?(?: \((\S+) )?",line)
        if m:
            action,name,old,new=m.groups()
            rows.append(" ".join([action,name,old or "-",new or "-"]))
    return rows[:24]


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
    if mode=="initial" and data.get("checked") and data.get("state")!="failed":
        return
    stage = "preflight"
    data.pop("failure_stage",None)
    try:
        reason = guard()
        if reason:
            return save(data,reason)
        save(data,"checking")
        stage = "indexes"
        run("apt-get","-o","Acquire::Retries=2","--error-on=any","update")
        stage = "plan"
        packages = check_plan(data)
        if mode=="check" and data["held"]:
            data["preview"]=preview()
        plan = PLAN
        if mode=="advanced":
            if data["pending"] or data["held"]!=6:
                raise ValueError("Unexpected held packages")
            plan = TARGET
            validate_transition(run("apt-get","-s",*plan))
            packages = list(ADVANCED)
        if mode=="advanced" or (data["pending"] and mode in ("auto","install")):
            opts = ["apt-get","-y","-o","Dpkg::Options::=--force-confold"]
            stage = "download"
            save(data,"downloading")
            run(*opts,"--download-only",*plan)
            if mode=="advanced":
                stage = "plan"
                validate_transition(run("apt-get","-s",*plan))
            stage = "preflight"
            reason = guard()
            if reason:
                return save(data,reason)
            save(data,"installing")
            stage = "install"
            run(*opts,"--no-download",*plan)
            if any(pkg.startswith(("linux-image-","raspi-firmware","raspberrypi-kernel","raspberrypi-bootloader")) for pkg in packages):
                (ROOT/"kernel-boot").write_text(Path("/proc/sys/kernel/random/boot_id").read_text())
            data.update(installed=int(time.time()))
            stage = "verify"
            if mode=="advanced" and (run("dpkg","--audit").strip() or
                    not Path("/lib/modules",KERNEL).is_dir()):
                raise ValueError("Package verification failed")
            check_plan(data)
            if mode=="advanced" and (data["held"] or data["pending"]):
                raise ValueError("Transition incomplete")
        save(data,"pending" if data["pending"] or data["held"] else "current")
    except Exception:
        data["failure_stage"] = stage
        save(data,"failed")
        raise


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode not in ("auto","initial","check","install","pause","resume","advanced"):
        sys.exit(2)
    with (ROOT/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        maintain(mode)
