"""Optional, operator-provisioned single-client Ethernet gateway. Never runs at image install."""
from pathlib import Path
from contextlib import ExitStack
import ipaddress
import json
import os
import signal
import stat
import subprocess
import time

MODE = Path("/home/kiosk/.config/tv-kiosk/ethernet-vpn-mode")
RUN = Path("/run/pi-tv-port")
VPN = "pitv-uplink"
NS = "pitv-exit"
PEER = "172.31.249.6"
TRANSIT = ipaddress.ip_network("172.31.249.4/30")
EXIT = "100.89.77.79"
CLIENT = "172.31.249.2"
PORT = "172.31.249.1"
LINK = ipaddress.ip_network("172.31.249.0/30")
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


def desired():
    try:
        with os.fdopen(os.open(MODE,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW),"rb") as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return "off"
            value = f.read(16).strip()
        return {b"internet":"internet",b"full":"full"}.get(value,"off")
    except OSError:
        return "off"


def report(mode, ready, message):
    tmp = RUN/"next"
    tmp.write_text(json.dumps(dict(mode=mode,ready=ready,message=message)))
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
    expected = EXIT
    state = json.loads(run("ip","netns","exec",NS,"/usr/local/lib/pi-tv-port/tailscale",
                           "--socket=/run/pitv-exit/tailscaled.sock","status","--json"))
    verify_exit(state,expected)
    route = run("ip","-n",NS,"-4","route","get","1.1.1.1","from",CLIENT,"iif","uplink")
    if "dev tailscale0 " not in route+" ":
        raise ValueError("Waiting for isolated Miami route")
    return lan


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
        while desired()==mode:
            time.sleep(3)
            if child.poll() is not None or check(mode)!=lan:
                raise ValueError("Network changed or DHCP stopped; unplug Ethernet to retry")
            report(mode,True,"Sharing via Miami · one direct client only")


def main():
    signal.signal(signal.SIGTERM,lambda *_: exit_service())
    while True:
        mode = desired()
        try:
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
