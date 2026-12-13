import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from app import ethernet_vpn as admin

spec = importlib.util.spec_from_file_location("port",Path(__file__).resolve().parents[1]/"scripts/ethernet-vpn.py")
port = importlib.util.module_from_spec(spec)
spec.loader.exec_module(port)


class PortTests(unittest.TestCase):
    def test_radio_inventory(self):
        import runpy
        inventory=runpy.run_path(str(Path(port.__file__).with_name("wifi_radios.py")))["inventory"]
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            for name,product in (("wlan2",None),("wlx123456789012","b812"),("wlan1","8812"),("wlan3","abcd")):
                net=root/"class/net"/name
                (net/"phy80211").mkdir(parents=True)
                device=root/"devices"/name
                device.mkdir(parents=True)
                (net/"device").symlink_to(device)
                if product:
                    (device/"idVendor").write_text("0bda")
                    (device/"idProduct").write_text(product)
            def query(dev):
                return ["30 (disconnected)","no" if dev=="wlan3" else "yes","yes","yes","yes"]
            rows=inventory(root,query)
            self.assertEqual({r["usb"] for r in rows if r["kind"]=="usb"},{"0bda:b812","0bda:8812","0bda:abcd"})
            with patch.object(port,"inventory",return_value=rows):
                self.assertEqual(port.choose("builtin",list(port.radios())),"wlan2")
                self.assertNotIn(("usb","wlan3"),list(port.radios()))
                with patch.dict(port.retry_after,{"wlx123456789012":float("inf"),"wlan1":float("inf")}):
                    self.assertEqual(port.choose("auto",list(port.radios())),"wlan2")
                    with self.assertRaises(ValueError):
                        port.choose("usb",list(port.radios()))
    def test_ap_selection_and_unplug(self):
        available=[("builtin","wlan0"),("usb","wlx00112233")]
        self.assertEqual(port.choose("auto",available),"wlx00112233")
        self.assertEqual(port.choose("builtin",available),"wlan0")
        self.assertEqual(port.choose("auto",available[:1]),"wlan0")
        with self.assertRaises(ValueError):
            port.choose("usb",available[:1])
        with self.assertRaises(ValueError):
            port.choose("auto",[])

    def test_hotplug_only_switches_to_idle_capable_adapter(self):
        adapter=dict(name="wlan1",kind="usb",status="capable")
        with patch.object(port,"inventory",return_value=[adapter]):
            self.assertEqual(port.usb_upgrade(),"wlan1")
            with patch.dict(port.retry_after,{"wlan1":0}):
                self.assertIsNone(port.usb_upgrade())
            adapter["busy"]=True
            self.assertIsNone(port.usb_upgrade())
            adapter.update(busy=False,status="no-ap")
            self.assertIsNone(port.usb_upgrade())

    def test_unbound_usb_and_no_hardware_address_in_report(self):
        import runpy
        funcs=runpy.run_path(str(Path(port.__file__).with_name("wifi_radios.py")))
        with tempfile.TemporaryDirectory() as d:
            dev=Path(d)/"bus/usb/devices/1-2"
            dev.mkdir(parents=True)
            (dev/"idVendor").write_text("0bda")
            (dev/"idProduct").write_text("b812")
            self.assertEqual(funcs["inventory"](Path(d))[0]["status"],"no-interface")
            (dev/"idProduct").write_text("1a2b")
            self.assertEqual(funcs["inventory"](Path(d))[0]["status"],"storage")
        public=funcs["public_inventory"]
        with patch.dict(public.__globals__,inventory=lambda:[dict(name="wlxabcdef012345")]):
            self.assertEqual(public()[0]["name"],"USB Wi-Fi")

    def test_fail_closed_when_miami_route_lost(self):
        import json
        state=json.dumps(dict(BackendState="Running",ExitNodeStatus=dict(Online=True,TailscaleIPs=[port.EXIT])))
        with patch.object(port,"run",side_effect=[state,"1.1.1.1 dev uplink"]):
            with self.assertRaisesRegex(ValueError,"isolated Miami route"):
                port.verify_route("172.31.250.10")

    def test_ap_never_uses_wifi_as_uplink(self):
        with patch.object(port,"run",return_value="1.1.1.1 dev wlan0 src 192.168.4.2"), patch.object(port,"verify_route") as verify:
            with self.assertRaisesRegex(ValueError,"Waiting for Ethernet"):
                port.ap_check("internet")
            verify.assert_not_called()
        with patch.object(port,"run",side_effect=["1.1.1.1 dev eth0","172.31.250.16/24"]):
            with self.assertRaisesRegex(ValueError,"overlaps"):
                port.ap_check("internet")
        with patch.object(port,"run",side_effect=["1.1.1.1 dev eth0","192.168.4.2/24"]), patch.object(port,"verify_route") as verify:
            self.assertEqual(str(port.ap_check("internet")),"192.168.4.0/24")
            verify.assert_called_once_with("172.31.250.10")

    def test_ap_isolation(self):
        lan=port.network("full","192.168.4.2/24")
        for mode in ("internet","full"):
            rules=port.ap_rules(mode,lan,"wlan1")
            self.assertIn('iifname "wlan1" drop',rules)
            self.assertIn('meta nfproto != ipv4 drop',rules)
            self.assertIn('ip saddr != 172.31.250.0/24 drop',rules)
            self.assertIn('oifname "pitv-uplink" accept\n  drop',rules)
            self.assertEqual('ip daddr 192.168.4.0/24 oifname "eth0" accept' in rules,mode=="full")
        with self.assertRaises(ValueError):
            port.ap_rules("internet",lan,'wlan0" accept')

    def test_ap_config_roundtrip_and_secret_handling(self):
        read_status=admin.status
        with tempfile.TemporaryDirectory() as d,patch.object(admin,"status",return_value={"sharing_v":"1"}):
            path=Path(d)/"ethernet-vpn-mode"
            with patch.object(port,"MODE",path),patch.object(port,"RUN",Path(d)):
                for name,pw in [("x\ny","fixture123"),("Home","short")]:
                    with self.assertRaises(ValueError):
                        admin.hotspot(Path(d),"internet","auto",name,pw)
                admin.hotspot(Path(d),"internet","auto","Home","fixture123")
                self.assertEqual(path.stat().st_mode&0o777,0o600)
                self.assertNotIn("fixture123",path.read_text())
                self.assertEqual(port.settings()[:3],("internet","auto","Home"))
                report=Path(d)/"status.json"
                with patch.object(port,"CAPABILITY",Path(d)/"marker"):
                    port.report("internet",True,"ok")
                    self.assertEqual(read_status(report)["sharing_v"],"pending")
                    port.CAPABILITY.touch()
                    port.report("internet",True,"ok")
                self.assertNotIn(port.settings()[3],report.read_text())
                self.assertEqual(read_status(report)["sharing_radio"],"auto")
                admin.request(Path(d),"off",False)
                self.assertEqual(port.settings(),("off",))

    def test_wired_sharing_must_be_stopped_explicitly(self):
        active=dict(sharing_v="1",sharing_radio="wired",ethernet_vpn="internet")
        with patch.object(admin,"status",return_value=active),patch.object(admin,"save") as save:
            with self.assertRaisesRegex(ValueError,"Turn off wired"):
                admin.hotspot(Path("."),"internet","auto","Home","fixture123")
            save.assert_not_called()

    def test_selected_exit_only(self):
        ip = "100.101.102.103"
        node = dict(Online=True,TailscaleIPs=[ip+"/32"])
        state = dict(BackendState="Running",ExitNodeStatus=node)
        port.verify_exit(state,ip)
        for bad in [{},dict(state,BackendState="NeedsLogin"),
                    dict(state,ExitNodeStatus=dict(node,Online=False)),
                    dict(state,ExitNodeStatus=dict(node,TailscaleIPs=["100.64.0.1/32"]))]:
            with self.assertRaises(ValueError):
                port.verify_exit(bad,ip)

    def test_namespace_guard(self):
        import runpy
        ns = runpy.run_path(str(Path(port.__file__).with_name("miami-exit.py")))
        fwd = ns["GUARD"].split("chain input")[0]
        self.assertIn("policy drop",fwd)
        self.assertIn('ip saddr 172.31.250.0/24 oifname "tailscale0" accept',fwd)
        self.assertIn('iifname "uplink" ip saddr 172.31.249.2 oifname "tailscale0" accept',fwd)
        self.assertNotIn('iifname "uplink" oifname "uplink" accept',fwd)

    def test_miami_pilot(self):
        lan = port.network("full","192.168.86.60/24")
        self.assertEqual(lan,port.MIAMI)

    def test_stale_is_not_ready(self):
        import os
        with tempfile.TemporaryDirectory() as d, patch.object(port,"RUN",Path(d)):
            port.report("full",True,"Ready")
            path = Path(d)/"status.json"
            self.assertTrue(admin.status(path)["ethernet_vpn_ready"])
            os.utime(path,(1,1))
            self.assertFalse(admin.status(path)["ethernet_vpn_ready"])

    def test_confirmation_and_ready(self):
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            with patch.object(port,"MODE",state/"ethernet-vpn-mode"):
                self.assertEqual(port.desired(),"off")
                for ready,confirmed in [(False,True),(True,False),(False,False)]:
                    with patch.object(admin,"status",return_value=dict(ethernet_vpn_ready=ready)):
                        with self.assertRaises(ValueError):
                            admin.request(state,"full",confirmed)
                with patch.object(admin,"status",return_value=dict(ethernet_vpn_ready=True)):
                    admin.request(state,"internet",True)
                    self.assertEqual(port.desired(),"internet")
                admin.request(state,"off",False)
                self.assertEqual(port.desired(),"off")

    def test_overlap(self):
        for subnet in ("192.168.86.60/25","172.31.249.1/30","192.168.1.2/16"):
            with self.assertRaises(ValueError):
                port.network("full",subnet)

    def test_restrict_routes(self):
        lan = port.network("full","192.168.4.29/24")
        for mode in ("internet","full"):
            config = port.rules(mode,lan)
            self.assertIn('meta nfproto != ipv4 drop',config)
            self.assertIn('oifname "pitv-uplink" accept\n    drop',config)
            self.assertEqual('ip daddr 192.168.4.0/24 oifname "wlan0" accept' in config,mode=="full")
            self.assertEqual('ip daddr 192.168.86.0/24 oifname "pitv-uplink" accept' in config,mode=="full")
