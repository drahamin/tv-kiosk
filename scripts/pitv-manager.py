"""Small fixed-action broker. Network credentials and binaries stay root-owned."""
import hashlib
import json
import os
import pwd
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time

STATE = Path("/var/lib/pitv-manager")
RUN = Path("/run/pitv-manager")
BASE = Path("/usr/local/lib/pi-tv-port")
USER = Path("/home/kiosk/.config/tv-kiosk")
VERSION = "1.106.5"
HASHES = {"arm":"2514d7551d3d0af18f300933447f216b648a4467b33863311785bccf458353d2",
          "arm64":"1b73d75f98f3cbc86783b6a8354e1c1935946b025703311cf3dee2ba473b0c14"}
EXIT = "100.89.77.79"
LOGIN = re.compile(r"https://login\.tailscale\.com/a/[a-zA-Z0-9_-]{6,100}")
CLI = [str(BASE/"tailscale"),"--socket=/run/pitv-exit/tailscaled.sock"]
ENROLL = Path("/run/tv-kiosk-reporting/enrollment")


def cmd(*args,timeout=12,check=True):
    return subprocess.run(args,capture_output=True,text=True,timeout=timeout,check=check).stdout.strip()


def write(path,value,mode=0o600):
    tmp = path.with_suffix(".new")
    tmp.write_text(value)
    tmp.chmod(mode)
    tmp.replace(path)


def install():
    arch = {"armhf":"arm","arm64":"arm64"}.get(cmd("dpkg","--print-architecture"))
    if not arch:
        raise ValueError("Unsupported CPU")
    if not all(shutil.which(name) for name in ("nft","ip","dnsmasq","nmcli","curl")):
        raise ValueError("Missing system networking tools")
    if (BASE/VERSION).exists() and all((BASE/name).exists() for name in ("tailscale","tailscaled")):
        return
    root = f"tailscale_{VERSION}_{arch}"
    with tempfile.TemporaryDirectory(dir=BASE) as temp:
        archive = Path(temp)/"client.tgz"
        cmd("curl","--proto","=https","--proto-redir","=https","-fsSL","--max-time","90",
            "-o",str(archive),"https://pkgs.tailscale.com/stable/"+root+".tgz",timeout=95)
        with archive.open("rb") as src:
            digest = hashlib.file_digest(src,"sha256").hexdigest()
        if digest != HASHES[arch]:
            raise ValueError("Package checksum failed")
        with tarfile.open(archive) as tar:
            for name in ("tailscale","tailscaled"):
                target = Path(temp)/name
                with tar.extractfile(root+"/"+name) as src,target.open("wb") as dst:
                    shutil.copyfileobj(src,dst)
                target.chmod(0o755)
                target.replace(BASE/name)
        write(BASE/VERSION,digest)


def request():
    try:
        fd = os.open(USER/"tailscale-request",os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as src:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ""
            value = src.read(96).decode("ascii")
        if not re.fullmatch("(enable|disable|reconnect|test|logout):[0-9a-f]{32}",value):
            return ""
        last = STATE/"last"
        if last.exists() and last.read_text()==value:
            return ""
        write(last,value)
        return value.split(":")[0]
    except (OSError,UnicodeError):
        return ""


def status():
    return json.loads(cmd(*CLI,"status","--json",check=False))


def consume(path):
    try:
        fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"rb") as src:
        meta=os.fstat(fd)
        path.unlink(missing_ok=True)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_mode & 0o077
                or not 0 <= time.time()-meta.st_mtime < 300
                or meta.st_uid!=pwd.getpwnam("kiosk").pw_uid):
            return None
        value=src.read(256)
        return value if re.fullmatch(rb"tskey-auth-[A-Za-z0-9_-]{20,200}",value) else None


def test_exit():
    # Verify the selected peer, namespace route and actual HTTPS traffic.
    def counts():
        peer = next((p for p in (status().get("Peer") or {}).values()
                     if EXIT in p.get("TailscaleIPs",[]) and p.get("ExitNode") and p.get("Online")),None)
        if not peer:
            raise ValueError("Miami not selected")
        return peer["RxBytes"],peer["TxBytes"]
    before = counts()
    route = cmd("ip","-n","pitv-exit","-4","route","get","1.1.1.1")
    if "dev tailscale0 " not in route+" ":
        raise ValueError("Test blocked: not through Miami")
    cmd("ip","netns","exec","pitv-exit","curl","-4fsS","--max-time","8","--interface","tailscale0",
        "--resolve","one.one.one.one:443:1.1.1.1","https://one.one.one.one/cdn-cgi/trace","-o","/dev/null")
    if not all(b>a for a,b in zip(before,counts())):
        raise ValueError("No Miami traffic confirmed")


def reconcile(row):
    enabled = STATE/"enabled"
    action = request()
    link = RUN/"login"
    if action in ("logout","disable","reconnect"):
        ENROLL.unlink(missing_ok=True)
        cmd("systemctl","stop","pi-tv-port.service",timeout=50)
        if action=="logout" and Path("/run/pitv-exit/tailscaled.sock").exists():
            cmd(*CLI,"logout")
        enabled.unlink(missing_ok=True)
        link.unlink(missing_ok=True)
        cmd("systemctl","stop","pitv-exit.service",timeout=50)
        (STATE/"test").unlink(missing_ok=True)
    if action in ("enable","reconnect"):
        write(enabled,"yes")
    if not enabled.exists():
        return
    row.update(enabled=True,state="Starting")
    install()
    row["version"]=VERSION
    if cmd("systemctl","is-active","pitv-exit.service",check=False)!="active":
        route = cmd("ip","-4","route","get","1.1.1.1")+" "
        if not any("dev "+dev+" " in route for dev in ("wlan0","eth0")):
            row["state"]="Waiting for Ethernet or Wi-Fi"
            return
        cmd("systemctl","start","pitv-exit.service")
        time.sleep(2)
    data = status()
    state = data.get("BackendState","Unknown")
    row["state"]=state
    if state in ("NeedsLogin","Stopped","NoState"):
        name = "pitv-"+hashlib.sha256(Path("/etc/machine-id").read_bytes()).hexdigest()[:10]
        args = ["up","--hostname="+name,"--accept-dns=false","--accept-routes=false",
                "--shields-up","--netfilter-mode=off","--timeout=5s"]
        key = consume(ENROLL)
        if key:
            with tempfile.TemporaryDirectory(dir=RUN) as temp:
                keyfile=Path(temp)/"once"
                keyfile.write_bytes(key)
                cmd(*CLI,*args,"--auth-key=file:"+str(keyfile),check=False)
        else:
            cmd(*CLI,*args,check=False)
        data = status()
        url = data.get("AuthURL","")
        if LOGIN.fullmatch(url or ""):
            if not link.exists() or link.read_text()!=url:
                write(link,url,0o640)
            row["state"]="Sign in required"
        return
    link.unlink(missing_ok=True)
    ENROLL.unlink(missing_ok=True)
    if state!="Running":
        return
    row.update(ip=next((ip for ip in data.get("TailscaleIPs",[]) if ":" not in ip),""),
               name=data["Self"]["HostName"],exit="Waiting for Miami")
    peer = next((p for p in (data.get("Peer") or {}).values()
                 if EXIT in p.get("TailscaleIPs",[]) and p.get("ExitNodeOption") and p.get("Online")),None)
    if not peer:
        return
    if not peer.get("ExitNode"):
        cmd(*CLI,"set","--exit-node="+EXIT)
        return
    row["exit"]="Miami · "+EXIT
    cmd("systemctl","start","pi-tv-port.service")
    result=STATE/"test"
    if action=="test":
        write(result,"Not verified")
        test_exit()
        write(result,"Passed · "+time.strftime("%H:%M UTC",time.gmtime()))
    if result.exists():
        row["test"]=result.read_text()


def main():
    row=dict(enabled=False,state="Off")
    try:
        reconcile(row)
    except (ValueError,KeyError,OSError,subprocess.SubprocessError) as exc:
        row["state"]="Check service or connectivity"
        row["enabled"]=(STATE/"enabled").exists()
        print("Tailscale service check:",type(exc).__name__)
    write(RUN/"status.json",json.dumps(row),0o640)


if __name__=="__main__":
    main()
