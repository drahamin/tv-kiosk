import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("wifi",Path(__file__).resolve().parents[1]/"scripts/setup-wifi.py")
wifi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wifi)


class Recovery(unittest.TestCase):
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
