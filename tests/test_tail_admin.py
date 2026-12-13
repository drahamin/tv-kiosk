import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from app import tail_admin

spec = importlib.util.spec_from_file_location("broker",Path(__file__).resolve().parents[1]/"scripts/pitv-manager.py")
broker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(broker)


class TailTests(unittest.TestCase):
    def test_default_no_install(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(broker,"STATE",Path(temp)), patch.object(broker,"USER",Path(temp)), patch.object(broker,"cmd") as cmd:
            broker.reconcile({})
            cmd.assert_not_called()

    def test_request_once_and_no_injection(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(broker,"STATE",Path(temp)), patch.object(broker,"USER",Path(temp)):
            path=Path(temp)
            with self.assertRaises(ValueError):
                tail_admin.request(path,"other")
            tail_admin.request(path,"disable")
            self.assertEqual(broker.request(),"disable")
            self.assertEqual(broker.request(),"")
            self.assertEqual((path/"ethernet-vpn-mode").read_text().strip(),"off")

    def test_login_never_in_report(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)
            link=path/"login"
            link.write_text("https://login.tailscale.com/a/example")
            self.assertEqual(tail_admin.login(path),link.read_text())
            self.assertNotIn(link.read_text(),str(tail_admin.status(path)))
            os.utime(link,(1,1))
            self.assertFalse(tail_admin.login(path))
            link.write_text("https://login.tailscale.com.example.com/a/example")
            self.assertFalse(tail_admin.login(path))

    def test_single_use(self):
        with tempfile.TemporaryDirectory() as d, patch.object(broker.pwd,"getpwnam") as account:
            account.return_value.pw_uid=os.getuid()
            path=Path(d)/"one"
            sample=b"tskey-auth-"+b"a"*30
            path.write_bytes(sample)
            path.chmod(0o600)
            self.assertEqual(broker.consume(path),sample)
            self.assertIsNone(broker.consume(path))
            path.write_bytes(sample)
            path.chmod(0o644)
            self.assertIsNone(broker.consume(path))
