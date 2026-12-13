import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("wifi",Path(__file__).resolve().parents[1]/"scripts/setup-wifi.py")
wifi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wifi)


class Recovery(unittest.TestCase):
    def test_first_boot_with_no_network_retries_and_accepts_manual_entry(self):
        attempts = []
        def activate(*args, **kwargs):
            if kwargs.get("ap"):
                return "setup"
            attempts.append(args)
            return "saved" if len(attempts)==2 else None
        def nm(*args):
            if "list" in args:
                raise wifi.subprocess.TimeoutExpired("nmcli",32)
            return ""
        with patch.object(wifi,"FIRST",True), patch.object(wifi,"activate",side_effect=activate), \
             patch.object(wifi,"nm",side_effect=nm), patch.object(wifi.os,"umask"), \
             patch.object(wifi.Path,"exists",return_value=True),patch.object(wifi.Path,"read_text",return_value="abcdef"), \
             patch("builtins.open",unittest.mock.mock_open()),patch.dict(wifi.os.environ), \
             patch.object(wifi,"portal",side_effect=[("Test","bad-pass",False),("Hidden","test-pass",True)]) as portal:
            wifi.main()
            self.assertEqual(portal.call_count,2)
            self.assertEqual(portal.call_args.args[2],[])
            self.assertIn("Could not join",portal.call_args.args[3])
            self.assertEqual(attempts[-1],("Hidden","test-pass",True))

    def test_selected_or_hidden_network(self):
        fields = dict(nearby="Test",password="12345678")
        self.assertEqual(wifi.validate(fields)[0],"Test")
        fields.update(ssid="Hidden",hidden="yes")
        self.assertEqual(wifi.validate(fields),("Hidden","12345678",True))

    def test_working_connections_are_left_alone(self):
        for row in ("wifi:connected:Home","ethernet:connected:Ethernet"):
            with patch.object(wifi,"nm",return_value=row),patch.object(wifi,"activate") as activate:
                wifi.main()
                activate.assert_not_called()
        with patch.object(wifi,"nm",return_value="wifi:connected:Pi TV Setup"):
            self.assertFalse(wifi.online())

    def test_reject_bad_input(self):
        for ssid,psk in (("", "abcdefgh"),("bad\nssid", "abcdefgh"),("ok", "short"),("a"*33,"abcdefgh")):
            with self.assertRaises(ValueError):
                wifi.validate(dict(ssid=ssid,password=psk))

    def test_hidden_profile_is_saved_only_after_success(self):
        for success in (False,True):
            with tempfile.TemporaryDirectory() as td,patch.object(wifi,"RUN",Path(td)):
                seen=[]
                def nm(*args):
                    seen.append(args)
                    if "load" in args:
                        data=Path(args[-1]).read_text()
                        self.assertIn("hidden=true",data)
                        self.assertIn("autoconnect=false",data)
                        self.assertEqual(Path(args[-1]).stat().st_mode & 0o777,0o600)
                    return None if "up" in args and not success else ""
                with patch.object(wifi,"nm",nm):
                    self.assertEqual(bool(wifi.activate("My Home","pass word",True)),success)
                self.assertNotIn("pass word",str(seen))
                self.assertEqual(any("clone" in a for a in seen),success)
                if not success:
                    self.assertFalse(list(Path(td).iterdir()))

    def test_setup_screen(self):
        page=wifi.string.Template((wifi.HERE/"setup-wifi.html").read_text()).substitute(
            network="Pi-TV-TEST",message="Retry",model="Pi 4",version="Setup",options="",token="test")
        self.assertIn('name="hidden"',page)
        self.assertIn('type="password"',page)
        self.assertNotIn("https://",page)
