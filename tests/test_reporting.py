import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("report", Path(__file__).resolve().parents[1]/"scripts/fleet.py")
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


class Routes(unittest.TestCase):
    def test_switch_and_return(self):
        url = "https://fixture.rhmproxy.com"
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)), \
                patch.dict(os.environ,KIOSK_FLEET_ORIGIN=url), patch.object(agent,"ACCESS_ID","mock"), \
                patch.object(agent,"ACCESS_SECRET","mock"), patch.object(agent,"exchange",side_effect=[OSError(),"",""]) as call:
            key = agent.identity()
            initial = key.read_bytes()
            agent.check_in({}, key)
            agent.check_in({}, agent.identity())
            self.assertEqual([c.args[0] for c in call.call_args_list],[agent.LOCAL,url,agent.LOCAL])
            self.assertEqual(key.read_bytes(),initial)
            self.assertTrue(all(c.args[2] == key for c in call.call_args_list))

    def test_unapproved_routes_ignored(self):
        for url in ("http://fixture.rhmproxy.com","https://other.example","https://fixture.rhmproxy.com/login"):
            with patch.dict(os.environ,KIOSK_FLEET_ORIGIN=url), patch.object(agent,"ACCESS_ID","mock"), \
                    patch.object(agent,"ACCESS_SECRET","mock"):
                self.assertEqual(list(agent.reporting_routes()),[agent.LOCAL,agent.EDGE])
