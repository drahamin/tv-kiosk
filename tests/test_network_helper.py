import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "rahamin-kiosk-network"
loader = importlib.machinery.SourceFileLoader("network_helper", str(MODULE_PATH))
spec = importlib.util.spec_from_loader(loader.name, loader)
helper = importlib.util.module_from_spec(spec)
loader.exec_module(helper)


class NetworkHelperTests(unittest.TestCase):
    def test_approved_wifi_profiles_support_hidden_ssids(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn('(\"Home\", \"Baiamonte\")', source)
        self.assertIn('"802-11-wireless.hidden", wifi_hidden', source)

    def test_wifi_band_is_selected_by_hardware(self):
        source = MODULE_PATH.read_text(encoding="utf-8")
        self.assertIn("def preferred_wifi_band", source)
        self.assertIn('"Raspberry Pi Zero"', source)
        self.assertIn('"Raspberry Pi 5"', source)
        self.assertIn('"802-11-wireless.band", preferred_wifi_band()', source)

    def test_hostname_validation(self):
        self.assertTrue(helper.valid_hostname("rahamin-kiosk"))
        self.assertFalse(helper.valid_hostname("bad hostname"))

    def test_manual_address_validation(self):
        data = {
            "wifi_ipv4_mode": "manual",
            "wifi_ipv4_address": "192.168.86.118/24",
            "wifi_ipv4_gateway": "192.168.86.1",
            "wifi_ipv4_dns": "1.1.1.1,8.8.8.8",
        }
        helper.validate_ip_settings("wifi_ipv4", data, 4)
        data["wifi_ipv4_address"] = "not-an-address"
        with self.assertRaises(ValueError):
            helper.validate_ip_settings("wifi_ipv4", data, 4)


if __name__ == "__main__":
    unittest.main()


class SavePskTests(unittest.TestCase):
    KEYFILE = "[connection]\nid=Home\nuuid=u-1\ntype=wifi\n\n[wifi-security]\nkey-mgmt=wpa-psk\npsk=oldpassword\n\n[ipv4]\nmethod=auto\n"

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.path = self.folder / "Home.nmconnection"
        self.path.write_text(self.KEYFILE)
        self.original_dir = helper.NM_CONNECTIONS
        helper.NM_CONNECTIONS = self.folder

    def tearDown(self):
        helper.NM_CONNECTIONS = self.original_dir
        self.tmp.cleanup()

    def fake_run(self, fail_load=False):
        import subprocess
        from types import SimpleNamespace

        def run(*args, check=True):
            if args[:3] == ("nmcli", "-g", "connection.uuid") and args[-1] == "Home":
                return SimpleNamespace(stdout="u-1\n")
            if "UUID,FILENAME" in args:
                return SimpleNamespace(stdout=f"u-1:{self.path}\n")
            if args[:3] == ("nmcli", "connection", "load") and fail_load and check:
                raise subprocess.CalledProcessError(1, args)
            return SimpleNamespace(stdout="u-1\n")
        return run

    def test_rejects_passwords_networkmanager_cannot_store(self):
        from unittest.mock import patch
        with patch.object(helper, "run", side_effect=AssertionError("no nmcli calls")):
            for bad in ("short", "é" * 10, "x" * 64, "tab\tinside1"):
                with self.assertRaises(ValueError, msg=bad):
                    helper.save_psk("Home", bad)
        self.assertEqual(self.path.read_text(), self.KEYFILE)

    def test_wifi_transaction(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        import subprocess
        for failure in ("modify", "activate", None):
            with self.subTest(failure=failure):
                self.path.write_text(self.KEYFILE)
                activations = []
                def modify(uuid, data):
                    self.path.write_text("ssid=new\npsk=new-secret\n")
                    if failure == "modify":
                        raise ValueError("edit failed")
                def run(*args):
                    if "up" in args:
                        activations.append(self.path.read_text())
                        if failure == "activate" and len(activations)==1:
                            raise subprocess.TimeoutExpired(args, 30)
                    return SimpleNamespace(stdout="enabled" if "WIFI" in args else "u-1")
                with patch.object(helper, "profile_file", return_value=("u-1", self.path)), \
                     patch.object(helper, "modify_wifi", side_effect=modify), \
                     patch.object(helper, "run", side_effect=run):
                    if failure:
                        with self.assertRaises((ValueError, subprocess.TimeoutExpired)):
                            helper.configure_wifi("Home","wlan0",dict(wifi_enabled=True))
                        self.assertEqual(self.path.read_text(),self.KEYFILE)
                        self.assertEqual(activations[-1],self.KEYFILE)
                        self.assertEqual(self.path.stat().st_mode & 0o777,0o600)
                    else:
                        helper.configure_wifi("Home","wlan0",dict(wifi_enabled=True))
                        self.assertEqual(activations,["ssid=new\npsk=new-secret\n"])

    def test_writes_escaped_psk(self):
        from unittest.mock import patch
        with patch.object(helper, "profile_file", return_value=("u-1", self.path)), \
             patch.object(helper, "run", side_effect=self.fake_run()):
            helper.save_psk("Home", "new pass\\word")
        text = self.path.read_text()
        self.assertIn("psk=new\\spass\\\\word", text)
        self.assertNotIn("oldpassword", text)
        self.assertIn("[ipv4]\nmethod=auto", text)

    def test_restores_previous_profile_when_load_fails(self):
        from unittest.mock import patch
        with patch.object(helper, "profile_file", return_value=("u-1", self.path)), \
             patch.object(helper, "run", side_effect=self.fake_run(fail_load=True)):
            with self.assertRaises(ValueError):
                helper.save_psk("Home", "a-valid-password")
        self.assertEqual(self.path.read_text(), self.KEYFILE)
        self.assertEqual(oct(self.path.stat().st_mode & 0o777), "0o600")
