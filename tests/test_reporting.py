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
    def test_mom_migration_retries_and_preserves_manual_switch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)), \
                patch.dict(os.environ,KIOSK_FLEET_VARIANT="mom"), patch.object(agent,"mom_route") as route:
            path = Path(tmp)/"kiosk.json"
            old = dict(pages=[dict(url="http://127.0.0.1:18998/tv")]*4,
                       secondary_display_url=agent.sites.EDGE["baiamonte"], zoom_percent=90)
            agent.sites.store(path,old)
            route.return_value = None
            with self.assertRaises(ValueError):
                agent.migrate_mom()
            self.assertEqual(agent.json.loads(path.read_text()),old)
            route.side_effect = agent.sites.EDGE.get
            agent.migrate_mom()
            new = agent.json.loads(path.read_text())
            self.assertEqual(len(new["pages"]),1)
            self.assertEqual(new["pages"][0]["url"],agent.sites.EDGE["miami"])
            self.assertEqual(new["secondary_display_url"],agent.sites.EDGE["baiamonte"])
            self.assertEqual(new["zoom_percent"],90)
            agent.apply("display:1:baiamonte:125:"+"a"*32)
            agent.migrate_mom()
            self.assertEqual(agent.json.loads(path.read_text())["pages"][0]["url"],agent.sites.EDGE["baiamonte"])
            self.assertEqual(agent.json.loads(path.with_suffix(".before-sites.json").read_text()),old)

    def test_default_for_provisioned_images(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(agent,"ACCESS_ID","mock"), \
                patch.object(agent,"ACCESS_SECRET","mock"):
            self.assertEqual(list(agent.reporting_routes()),
                             [agent.LOCAL,"https://kiosk-checkin.rhmproxy.com",agent.EDGE])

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
