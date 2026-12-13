"""Opt-in Miami sharing: isolated wired client or Ethernet-backed Wi-Fi AP."""
from pathlib import Path
from contextlib import ExitStack
import ipaddress
import json
import os
import re
import runpy
import uuid
import signal
import stat
import subprocess
import time

MODE = Path("/home/kiosk/.config/tv-kiosk/ethernet-vpn-mode")
RUN = Path("/run/pi-tv-port")
CAPABILITY = Path("/run/pitv-exit/ap-v1")
VPN = "pitv-uplink"
NS = "pitv-exit"
PEER = "172.31.249.6"
TRANSIT = ipaddress.ip_network("172.31.249.4/30")
EXIT = "100.89.77.79"
CLIENT = "172.31.249.2"
PORT = "172.31.249.1"
LINK = ipaddress.ip_network("172.31.249.0/30")
AP = ipaddress.ip_network("172.31.250.0/24")
MIAMI = ipaddress.ip_network("192.168.86.0/24")
TABLE = "28419"
PRIVATE = ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")
BLOCK = ", ".join((*PRIVATE,"0.0.0.0/8","100.64.0.0/10","127.0.0.0/8",
                   "169.254.0.0/16","192.0.0.0/24","198.18.0.0/15","224.0.0.0/4","240.0.0.0/4"))


def run(*args, data=None, check=True):
    return subprocess.run(args,input=data,check=check,capture_output=True,text=True,timeout=10).stdout.strip()


def network(mode, address):
    lan = ipaddress.ip_interface(address).network
    if lan.version != 4 or lan.overlaps(LINK) or lan.overlaps(TRANSIT):
        raise ValueError("Client subnet conflicts with Wi-Fi")
    if mode == "full":
        if (lan != MIAMI and lan.overlaps(MIAMI)) or not any(lan.subnet_of(ipaddress.ip_network(n)) for n in PRIVATE):
            raise ValueError("Full access requires distinct private Wi-Fi and Miami networks")
    return lan


def rules(mode, lan):
    # A route disappearing must never turn ordinary Wi-Fi into the exit.
    if mode not in ("internet","full"):
        raise ValueError("Invalid mode")
    allowed = ""
    if mode == "full":
        allowed = f"""ip daddr {MIAMI} oifname "{VPN}" accept
      ip daddr {lan} oifname "wlan0" accept"""
    return f"""table inet pitv_port {{
  chain input {{
    type filter hook input priority -20; policy accept;
    iifname "eth0" meta nfproto ipv4 udp sport 68 udp dport 67 accept
    iifname "eth0" drop
  }}
  chain forward {{
    type filter hook forward priority -20; policy accept;
    iifname "eth0" jump wired
    oifname "eth0" ip daddr {CLIENT} ct state established,related accept
    oifname "eth0" drop
    oifname "{VPN}" ip daddr {PEER} ct state established,related accept
    iifname "{VPN}" ip saddr {PEER} oifname "wlan0" accept
    iifname "{VPN}" drop
    oifname "{VPN}" drop
    iifname "wlan0" meta nfproto ipv4 drop
  }}
  chain wired {{
    meta nfproto != ipv4 drop
    ip saddr != {CLIENT} drop
    {allowed}
    ip daddr {{ {BLOCK} }} drop
    oifname "{VPN}" accept
    drop
  }}
  chain nat {{
    type nat hook postrouting priority srcnat; policy accept;
    iifname "eth0" oifname "wlan0" ip saddr {CLIENT} masquerade
  }}
}}"""


def settings():
    try:
        with os.fdopen(os.open(MODE,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW),"rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return ("off",)
            value = f.read(512).strip()
        if value.startswith(b"{"):
            cfg=json.loads(value)
            mode,radio,ssid,key=(cfg[k] for k in ("mode","radio","ssid","key"))
            if (mode in ("internet","full") and radio in ("usb","builtin","auto")
                    and re.fullmatch(r"[A-Za-z0-9_.-][A-Za-z0-9_. -]{0,31}",ssid)
                    and ssid==ssid.strip() and re.fullmatch("[a-f0-9]{64}",key)):
                return mode,radio,ssid,key
        return ({b"internet":"internet",b"full":"full"}.get(value,"off"),)
    except (OSError,KeyError,TypeError,ValueError):
        return ("off",)


def desired():
    return settings()[0]


def report(mode, ready, message):
    tmp = RUN/"next"
    cfg=settings()
    result=dict(mode=mode,ready=ready,message=message)
    if CAPABILITY.exists():
        result.update(radio=cfg[1] if len(cfg)>1 else "wired",ssid=cfg[2] if len(cfg)>1 else "Home")
    tmp.write_text(json.dumps(result))
    tmp.replace(RUN/"status.json")


def verify_exit(state, expected):
    exit_node = state.get("ExitNodeStatus") or {}
    if (state.get("BackendState") != "Running" or exit_node.get("Online") is not True
            or expected not in [str(ipaddress.ip_interface(ip).ip) for ip in exit_node.get("TailscaleIPs",[])]):
        raise ValueError("Miami exit node is not selected or offline")


def check(mode):
    if not Path("/sys/class/net/eth0").exists():
        raise ValueError("No Ethernet port")
    if run("nmcli","-g","GENERAL.CONNECTION","dev","show","eth0") not in ("","--"):
        raise ValueError("Ethernet in use; connect the kiosk by Wi-Fi first")
    if run("nmcli","-g","GENERAL.CONNECTION","dev","show","wlan0") in ("","--","Pi TV Setup"):
        raise ValueError("Waiting for Wi-Fi")
    if "dev wlan0" not in run("ip","-4","route","get","1.1.1.1").splitlines()[0].split(" src ")[0]:
        raise ValueError("Wi-Fi is not the default uplink")
    lan = network(mode,run("nmcli","-g","IP4.ADDRESS","dev","show","wlan0").splitlines()[0])
    verify_route(CLIENT)
    return lan


def verify_route(source):
    expected = EXIT
    state = json.loads(run("ip","netns","exec",NS,"/usr/local/lib/pi-tv-port/tailscale",
                           "--socket=/run/pitv-exit/tailscaled.sock","status","--json"))
    verify_exit(state,expected)
    route = run("ip","-n",NS,"-4","route","get","1.1.1.1","from",source,"iif","uplink")
    if "dev tailscale0 " not in route+" ":
        raise ValueError("Waiting for isolated Miami route")


def preflight():
    if Path("/sys/class/net/eth0/carrier").read_text().strip() != "0":
        raise ValueError("Unplug Ethernet before enabling")
    if run("ip","-4","addr","show","dev","eth0","scope","global"):
        raise ValueError("Ethernet has a configured address")
    if ("table inet pitv_port" in run("nft","list","tables")
            or TABLE in run("ip","-4","rule","show")
            or "table "+TABLE in run("ip","-4","route","show","table","all")):
        raise ValueError("Reserved routing resources in use")
    if Path("/proc/sys/net/ipv4/ip_forward").read_text().strip() != "0":
        raise ValueError("Existing router detected; cannot share Ethernet")


def change(stack, interface, option, value):
    path = Path("/proc/sys/net/ipv4/conf")/interface/option
    old = path.read_text()
    path.write_text(value)
    stack.callback(path.write_text,old)


def stop(child):
    child.terminate()
    try:
        child.wait(timeout=3)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def serve(mode, lan):
    config = rules(mode,lan)+"\n"
    run("nft","-c","-f","-",data=config)
    preflight()
    with ExitStack() as stack:
        def pair(start, undo):
            run(*start.split())
            stack.callback(run,*undo.split())
        run("nft","-f","-",data=config)
        stack.callback(run,"nft","delete","table","inet","pitv_port")
        pair("nmcli dev set eth0 managed no","nmcli dev set eth0 managed yes")
        run("ip","link","set","eth0","up")
        if CAPABILITY.exists():
            allow_interface(stack,"wired","eth0")
        pair(f"ip addr add {PORT}/30 dev eth0",f"ip addr del {PORT}/30 dev eth0")
        def route(dest):
            pair(f"ip -4 route add table {TABLE} {dest}",f"ip -4 route del table {TABLE} {dest}")
        route(f"default via {PEER} dev {VPN}")
        if mode == "full":
            route(f"{lan} dev wlan0 scope link")
        spec = f"pref {TABLE} iif eth0 lookup {TABLE}"
        pair("ip -4 rule add "+spec,"ip -4 rule del "+spec)
        change(stack,VPN,"rp_filter","2")
        change(stack,"eth0","forwarding","1")
        child = subprocess.Popen(["/usr/sbin/dnsmasq","--keep-in-foreground",
            "--conf-file=/dev/null","--interface=eth0","--bind-interfaces","--port=0",
            f"--dhcp-range={CLIENT},{CLIENT},255.255.255.252,5m",
            f"--dhcp-option=3,{PORT}","--dhcp-option=6,1.1.1.1,1.0.0.1",
            "--dhcp-leasefile=/run/pi-tv-port/leases","--no-hosts","--no-resolv"])
        stack.callback(stop,child)
        while settings()==(mode,):
            time.sleep(3)
            if child.poll() is not None or check(mode)!=lan:
                raise ValueError("Network changed or DHCP stopped; unplug Ethernet to retry")
            report(mode,True,"Sharing via Miami · one direct client only")


def allow_interface(stack,group,dev):
    args=("element","inet","pitv_transit",group,'{ "'+dev+'" }')
    run("nft","add",*args)
    stack.callback(run,"nft","delete",*args,check=False)


inventory=runpy.run_path(str(Path(__file__).with_name("wifi_radios.py")))["inventory"]
retry_after={}


def radios():
    rows=inventory()
    for dev in list(retry_after):
        if not any(r["name"]==dev for r in rows):
            retry_after.pop(dev,None)
    for row in sorted(rows,key=lambda r:r.get("busy",False)):
        if row["status"]=="capable" and time.monotonic()>=retry_after.get(row["name"],0):
            yield row["kind"],row["name"]


def choose(radio,available):
    for kind in (("usb","builtin") if radio=="auto" else (radio,)):
        for role,dev in available:
            if kind==role:
                return dev
    raise ValueError("No ready AP radio · check Wi-Fi adapters in Network")


def usb_upgrade():
    # Require a stable, idle radio before interrupting a working built-in AP.
    return next((r["name"] for r in inventory() if r["kind"]=="usb"
                 and r["status"]=="capable" and not r.get("busy") and r["name"] not in retry_after),None)


def ap_check(mode):
    if "dev eth0 " not in run("ip","-4","route","get","1.1.1.1")+" ":
        raise ValueError("Waiting for Ethernet internet · Wi-Fi left unchanged")
    lan=network(mode,run("nmcli","-g","IP4.ADDRESS","dev","show","eth0").splitlines()[0])
    if lan.overlaps(AP):
        raise ValueError("Hotspot subnet overlaps Ethernet")
    verify_route("172.31.250.10")
    return lan


def ap_rules(mode,lan,dev):
    if mode not in ("internet","full") or not re.fullmatch("[A-Za-z0-9_-]{1,15}",dev):
        raise ValueError("Invalid sharing mode or radio")
    allowed=f'ip daddr {MIAMI} oifname "{VPN}" accept\n  ip daddr {lan} oifname "eth0" accept' if mode=="full" else ""
    return f"""table inet pitv_port {{
 chain input {{
  type filter hook input priority -20; policy accept;
  iifname "{dev}" meta nfproto ipv4 udp sport 68 udp dport 67 accept
  iifname "{dev}" drop
 }}
 chain forward {{
  type filter hook forward priority -20; policy accept;
  iifname "{dev}" jump clients
  oifname "{dev}" ip daddr {AP} ct state established,related accept
  oifname "{dev}" drop
 }}
 chain clients {{
  meta nfproto != ipv4 drop
  ip saddr != {AP} drop
  {allowed}
  ip daddr {{ {BLOCK} }} drop
  oifname "{VPN}" accept
  drop
 }}
 chain nat {{
  type nat hook postrouting priority srcnat; policy accept;
  iifname "{dev}" oifname "eth0" ip saddr {AP} masquerade
 }}
}}"""


def activate(stack,dev,ssid,key):
    # Load a non-autoconnecting profile from RAM. Never pass secrets via argv.
    ident=str(uuid.uuid4())
    profile=Path("/run/NetworkManager/system-connections")/("pitv-"+ident+".nmconnection")
    profile.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with os.fdopen(os.open(profile,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as f:
        stack.callback(profile.unlink,missing_ok=True)
        f.write(f"""[connection]
id=Pi TV Miami AP
uuid={ident}
interface-name={dev}
type=wifi
autoconnect=false
[wifi]
mode=ap
band=bg
ssid={ssid}
ap-isolation=1
[wifi-security]
key-mgmt=wpa-psk
proto=rsn;
psk={key}
[ipv4]
method=manual
address1=172.31.250.1/24
never-default=true
[ipv6]
method=disabled
""")
    stack.callback(run,"nmcli","connection","delete","uuid",ident,check=False)
    run("nmcli","connection","load",str(profile))
    run("nmcli","-w","8","connection","up","uuid",ident,"ifname",dev)
    return ident


def hotspot(cfg):
    if not CAPABILITY.exists():
        raise ValueError("Restart kiosk to load hotspot support")
    if "dev eth0 " not in run("ip","-4","route","get","1.1.1.1")+" ":
        raise ValueError("Waiting for Ethernet internet · Wi-Fi left unchanged")
    # Ethernet may have been plugged in after the isolated exit started.
    # Restore the previous forwarding setting on cancellation or failure.
    with ExitStack() as uplink:
        change(uplink,"eth0","forwarding","1")
        serve_hotspot(cfg)


def serve_hotspot(cfg):
    mode,radio,ssid,key=cfg
    lan=ap_check(mode)
    available=list(radios())
    dev=choose(radio,available)
    builtin=("builtin",dev) in available
    previous=run("nmcli","-g","GENERAL.CON-UUID","dev","show",dev)
    if previous not in ("","--") and run("nmcli","-g","802-11-wireless.mode","con","show","uuid",previous)!="infrastructure":
        if radio=="auto":
            retry_after[dev]=time.monotonic()+300
        raise ValueError("Radio in use by another hotspot")
    if (Path("/proc/sys/net/ipv4/ip_forward").read_text().strip()!="0"
            or run("ip","-4","route","show","exact",str(AP)) or TABLE in run("ip","-4","rule","show")
            or "table inet pitv_port" in run("nft","list","tables")
            or "table "+TABLE in run("ip","-4","route","show","table","all")):
        raise ValueError("Hotspot routing resources in use")
    config=ap_rules(mode,lan,dev)+"\n"
    run("nft","-c","-f","-",data=config)
    with ExitStack() as stack:
        if previous not in ("","--"):
            stack.callback(run,"nmcli","-w","8","connection","up","uuid",previous,"ifname",dev,check=False)
        run("nft","-f","-",data=config)
        stack.callback(run,"nft","delete","table","inet","pitv_port")
        def add(item,*args):
            run("ip","-4",item,"add",*args)
            stack.callback(run,"ip","-4",item,"del",*args,check=False)
        add("route","table",TABLE,"default","via",PEER,"dev",VPN)
        if mode=="full":
            add("route","table",TABLE,str(lan),"dev","eth0","scope","link")
        add("rule","pref",TABLE,"iif",dev,"lookup",TABLE)
        change(stack,VPN,"rp_filter","2")
        try:
            ident=activate(stack,dev,ssid,key)
        except (OSError,subprocess.SubprocessError) as exc:
            if radio=="auto":
                retry_after[dev]=time.monotonic()+300
            raise ValueError("Hotspot start failed on "+dev+" · checking radio availability") from exc
        if ap_check(mode)!=lan:
            raise ValueError("Ethernet changed")
        allow_interface(stack,"radios",dev)
        change(stack,dev,"forwarding","1")
        child=subprocess.Popen(["/usr/sbin/dnsmasq","--keep-in-foreground","--conf-file=/dev/null",
            "--interface="+dev,"--bind-interfaces","--port=0","--dhcp-range=172.31.250.10,172.31.250.99,255.255.255.0,5m",
            "--dhcp-option=3,172.31.250.1","--dhcp-option=6,1.1.1.1,1.0.0.1",
            "--dhcp-leasefile=/run/pi-tv-port/ap-leases","--no-hosts","--no-resolv"])
        stack.callback(stop,child)
        candidate=None
        while settings()==cfg:
            if child.poll() is not None or run("nmcli","-g","GENERAL.CON-UUID","dev","show",dev)!=ident:
                raise ValueError("Hotspot stopped · rechecking radio")
            if ap_check(mode)!=lan:
                return
            # Never interrupt a working AP for a failed radio's cooldown alone.
            if radio=="auto" and builtin:
                for failed in list(retry_after):
                    if not (Path("/sys/class/net")/failed).exists():
                        retry_after.pop(failed,None)
                new=usb_upgrade()
                if new and new==candidate:
                    return
                candidate=new
            report(mode,True,"Ethernet → "+("built-in" if builtin else "USB")+" hotspot · Miami VPN")
            time.sleep(5)


def main():
    os.environ["LC_ALL"]="C"
    signal.signal(signal.SIGTERM,lambda *_: exit_service())
    while True:
        cfg=settings()
        mode=cfg[0]
        try:
            if len(cfg)>1:
                hotspot(cfg)
            elif mode=="off" and "dev eth0 " in run("ip","-4","route","get","1.1.1.1")+" ":
                available=sorted({kind for kind,_ in radios()})
                report(mode,False,"Ethernet uplink · AP radios: "+(", ".join(available) or "none detected"))
            else:
                lan = check(mode)
                preflight()
                if mode == "off":
                    report(mode,True,"Ready · unplug Ethernet before enabling")
                else:
                    serve(mode,lan)
        except (OSError,subprocess.SubprocessError,IndexError,TypeError,ValueError) as exc:
            report(mode,False,str(exc)[:120] if type(exc) is ValueError else "Waiting for isolated Tailscale service")
        time.sleep(5)


def exit_service():
    raise SystemExit


if __name__ == "__main__":
    main()
