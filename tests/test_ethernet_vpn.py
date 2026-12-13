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
