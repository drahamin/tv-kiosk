"""Read-only radio inventory. No scans, MAC addresses, SSIDs or driver changes."""
import os
from pathlib import Path
import re
import subprocess

USB_IDS={"0bda:8812":"AC1200 v1","0bda:b812":"AC1200 v2","0bda:c811":"AC650",
         "0bda:b832":"AX1800","0bda:c832":"AXE5400","368b:88df":"AX300",
         "368b:8d83":"AX900","368b:8d8c":"AX900"}
FIELDS="GENERAL.STATE,WIFI-PROPERTIES.AP,WIFI-PROPERTIES.2GHZ,WIFI-PROPERTIES.5GHZ,WIFI-PROPERTIES.WPA2"
STORAGE_IDS={"0bda:1a2b","a69c:5721","a69c:5723","a69c:5725"}


def probe(name):
    return subprocess.check_output(["nmcli","-g",FIELDS,"device","show",name],
        env={**os.environ,"LC_ALL":"C"},stderr=subprocess.DEVNULL,text=True,timeout=2).splitlines()


def usb_id(path):
    try:
        return (path/"idVendor").read_text().strip().lower()+":"+(path/"idProduct").read_text().strip().lower()
    except OSError:
        return ""


def inventory(root=Path("/sys"),query=probe):
    rows=[]
    attached=set()
    for path in sorted((root/"class/net").glob("*")):
        if not (path/"phy80211").exists() or not re.fullmatch("[A-Za-z0-9_-]{1,15}",path.name):
            continue
        try:
            device=(path/"device").resolve()
            bus=next((p for p in (device,*device.parents) if (p/"idVendor").exists()),None)
            ident=usb_id(bus) if bus else ""
            if bus:
                attached.add(bus)
            driver=(device/"driver").resolve().name if (device/"driver").exists() else "unknown"
            row=dict(kind="usb" if bus else "builtin",name=path.name,driver=driver,
                     usb=ident,bands="",status="unknown")
            rows.append(row)
            state,ap,low,high,wpa=query(path.name)
            row["bands"]=" / ".join(label for label,flag in (("2.4",low),("5",high)) if flag=="yes")
            row["busy"]=state.split(" ",1)[0]=="100"
            if state.split(" ",1)[0] not in ("30","100"):
                row["status"]="unavailable"
            elif ap!="yes":
                row["status"]="no-ap"
            elif low!="yes" or wpa!="yes":
                row["status"]="incompatible"
            else:
                row["status"]="capable"
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            continue
    for bus in (root/"bus/usb/devices").glob("*"):
        ident=usb_id(bus)
        if (ident in USB_IDS or ident in STORAGE_IDS) and bus.resolve() not in attached:
            rows.append(dict(kind="usb",name="",driver="",usb=ident,bands="",
                             status="storage" if ident in STORAGE_IDS else "no-interface"))
    return rows[:6]


def public_inventory():
    rows=inventory()
    for row in rows:
        # Predictable wlx names can contain the full hardware address.
        if re.fullmatch(r"wlx[0-9a-fA-F]{12}",row["name"]):
            row["name"]="USB Wi-Fi"
    return rows
