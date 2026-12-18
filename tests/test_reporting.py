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
    def test_motion_job_preserves_other_settings(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)):
            path=Path(tmp)/"kiosk.json"
            agent.sites.store(path,{"resolution1":"2160p"})
            for mode in ("full","reduced","auto"):
                agent.apply("motion:"+mode+":"+"1"*32)
                self.assertEqual(agent.json.loads(path.read_text()),dict(motion=mode,resolution1="2160p"))
            with self.assertRaises(ValueError):
                agent.apply("motion:bad:"+"1"*32)

    def test_performance_without_kernel_pressure_support(self):
        data={"/proc/stat":"cpu  20 0 10 65 5 0 0 0 4 0", "/proc/uptime":"124.12 12.0"}
        mem="MemTotal: 921600 kB\nMemAvailable: 307200 kB\nSwapTotal: 4096 kB\nSwapFree: 2048 kB"
        with patch.object(agent,"read",side_effect=lambda k:data.get(k,"")):
            self.assertEqual(agent.performance(mem),dict(ticks=100,busy=30,up=124,ram=300,total=900,swap=2))
            data["/proc/pressure/memory"]="some avg10=1.24 avg60=0.45"
            self.assertEqual(agent.performance(mem)["stall"],124)
            self.assertEqual(agent.performance(""),{})

    def test_power_flags(self):
        with patch.object(agent.subprocess,"check_output",return_value="throttled=0x50005\n"):
            self.assertEqual(agent.device_health()["power_flags"],0x50005)
        with patch.object(agent.subprocess,"check_output",side_effect=OSError):
            self.assertNotIn("power_flags",agent.device_health())

    def test_mom_combined_save_during_outage_preserves_other_port(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)), \
                patch.dict(os.environ,KIOSK_FLEET_VARIANT="mom"), patch.object(agent,"mom_route",return_value=None):
            path = Path(tmp)/"kiosk.json"
            sites = agent.sites
            for port in (1,2):
                cfg = sites.normalize(dict(outputs=[dict(sites.LOCAL, primary=s) for s in ("miami","baiamonte")],
                                           secondary_display_enabled=True, mom_single_sites=True))
                cfg["pages"][0]["url"] = sites.EDGE["miami"]
                cfg["secondary_display_url"] = sites.MTLS["baiamonte"]
                agent.sites.store(path,cfg)
                self.assertIn("Baiamonte/Miami",agent.apply(f"display:{port}:baiamonte_miami:100:"+"a"*32))
                agent.migrate_mom()
                saved = agent.json.loads(path.read_text())
                self.assertEqual(saved["outputs"][port-1]["primary"],sites.COMBINED)
                self.assertEqual(saved["outputs"][2-port],cfg["outputs"][2-port])
                self.assertEqual(saved["secondary_display_url"] if port==1 else saved["pages"][0]["url"],
                                 sites.MTLS["baiamonte"] if port==1 else sites.EDGE["miami"])

    def test_migration_from_two_site_build_does_not_invalidate_own_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)), \
                patch.object(agent,"mom_route",side_effect=agent.sites.EDGE.get):
            path = Path(tmp)/"kiosk.json"
            old = {key:agent.sites.LOCAL[key] for key in ("miami","baiamonte")}
            agent.sites.store(path, dict(outputs=[dict(old,primary=key) for key in old],
                pages=[dict(url=agent.sites.EDGE["miami"])],secondary_display_enabled=False,
                resolution1="1080p",resolution2="1080p"))
            agent.migrate_mom()
            saved = agent.json.loads(path.read_text())
            self.assertTrue(saved.get("mom_single_sites"))
            self.assertTrue(saved["secondary_display_enabled"])
            self.assertEqual([o["primary"] for o in saved["outputs"]],list(old))

    def test_preserve_known_single_route_on_initial_probe_timeout(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)), \
                patch.object(agent,"mom_route",return_value=None):
            path = Path(tmp)/"kiosk.json"
            agent.sites.store(path,dict(pages=[dict(url=agent.sites.EDGE["miami"])],
                                        secondary_display_enabled=False))
            agent.migrate_mom()
            cfg = agent.json.loads(path.read_text())
            self.assertTrue(cfg["secondary_display_enabled"])
            self.assertEqual(cfg["pages"][0]["url"],agent.sites.EDGE["miami"])
            self.assertEqual(cfg["secondary_display_url"],agent.sites.LOCAL["baiamonte"])

    def test_first_migration_can_enable_secondary_while_it_retries(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)), \
             patch.object(agent,"mom_route",side_effect={"miami":agent.sites.EDGE["miami"]}.get):
            path = Path(tmp)/"kiosk.json"
            agent.sites.store(path,dict(pages=[dict(url=agent.sites.EDGE["miami"])],
                secondary_display_enabled=False, resolution1="1080p", resolution2="1080p"))
            agent.migrate_mom()
            saved = agent.json.loads(path.read_text())
            self.assertTrue(saved["mom_single_sites"])
            self.assertTrue(saved["secondary_display_enabled"])
            self.assertEqual(saved["secondary_display_url"],agent.sites.LOCAL["baiamonte"])
            self.assertEqual(saved["resolution2"],"1080p")

    def test_extra_sites_are_opt_in_and_preserve_other_output(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)):
            path = Path(tmp)/"kiosk.json"
            initial = dict(pages=[dict(url=agent.sites.LOCAL["miami"])],
                           secondary_display_enabled=True, resolution1="1080p")
            agent.sites.store(path, initial)
            self.assertEqual([o["primary"] for o in agent.sites.normalize(initial)["outputs"]],
                             ["miami","baiamonte"])
            for port in (1,2):
                for site in ("airport","baiamonte_ais","adsb","ais"):
                    agent.sites.store(path,initial)
                    agent.apply(f"display:{port}:{site}:100:"+"1"*32)
                    cfg = agent.json.loads(path.read_text())
                    self.assertEqual(cfg["resolution1"],"1080p")
                    self.assertEqual(cfg["outputs"][2-port]["primary"], "miami" if port==2 else "baiamonte")
                    self.assertEqual(cfg["pages"][0]["url"] if port==1 else cfg["secondary_display_url"],
                                     agent.sites.EXTRA[site][1])
            self.assertEqual(len(agent.sites.routes("baiamonte_ais")),1)
            self.assertIn("area=miami",agent.sites.routes("ais")[1])

    def test_resolution_is_independent_from_migration(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent,"STATE",Path(tmp)):
            path = Path(tmp)/"kiosk.json"
            agent.sites.store(path,{"pages":[],"secondary_display_enabled":False})
            for mode in ("auto","720p","1080p","1440p","2160p"):
                agent.apply(f"resolution:{mode}:1080p:"+"1"*32)
                data = agent.json.loads(path.read_text())
                self.assertEqual((data["resolution1"],data["resolution2"]),(mode,"1080p"))
                self.assertFalse(data["secondary_display_enabled"])
            with self.assertRaises(ValueError):
                agent.apply("resolution:bogus:1080p:"+"1"*32)

    def test_service_timeout_is_not_fatal(self):
        with patch.object(agent.subprocess, "run", side_effect=agent.subprocess.TimeoutExpired("systemctl",4)):
            self.assertEqual(agent.status("is-active","tv-kiosk-maintenance.service"),"unknown")

    def test_private_existing_unit_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"fleet-reporting.env"
            path.write_text("KIOSK_FLEET_ACCESS_ID=fixture.id\nKIOSK_FLEET_ACCESS_SECRET=fixture-secret\n")
            path.chmod(0o600)
            self.assertEqual(agent.installed_access(path),("fixture.id","fixture-secret"))
            path.chmod(0o644)
            self.assertEqual(agent.installed_access(path),("",""))
            path.chmod(0o600)
            with path.open("a") as f:
                f.write("KIOSK_FLEET_ORIGIN=https://example.com\n")
            self.assertEqual(agent.installed_access(path),("",""))

    def test_dual_routes_independent_and_return_to_lan(self):
        spec = importlib.util.spec_from_file_location("browser_routes", Path(__file__).resolve().parents[1]/"scripts/browser-controller.py")
        browser = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(browser)
        local, edge = agent.sites.LOCAL, agent.sites.EDGE
        config = dict(pages=[dict(url=local["miami"])], secondary_display_enabled=True,
                      secondary_display_url=local["baiamonte"])
        with patch.object(browser.time,"monotonic",side_effect=[1,1,21,21,41,41]), \
             patch.object(browser.baiamonte_lan_route,"available",side_effect=[True,False,True]), \
             patch.object(browser,"tv_available",side_effect=[False,True,True,True,True]):
            for primary, secondary in [(edge,local),(local,edge),(local,local)]:
                result = browser.resolved_config(config)
                self.assertEqual(result["pages"][0]["url"],primary["miami"])
                self.assertEqual(result["secondary_display_url"],secondary["baiamonte"])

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
