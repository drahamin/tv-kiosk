from pathlib import Path
import importlib.util
import json
import tempfile
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
def module(path):
    spec = importlib.util.spec_from_file_location(path.stem,path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result

fleet = module(ROOT/"scripts/fleet.py")
browser = module(ROOT/"scripts/browser-controller.py")
server = module(ROOT/"app/server.py")

class Setup(unittest.TestCase):
    def test_pair_and_return_to_config(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(fleet,"cmd",return_value=b"\x89PNG\r\n\x1a\ntest") as make:
            folder = Path(tmp)
            cfg = folder/"kiosk.json"
            cfg.write_text(json.dumps(dict(pages=[dict(name="Miami",url="http://example.test/")])))
            page = folder/"pair.html"
            device = "0123456789ab"
            response = dict(registered=False,registration_url="https://ha.example/local_pi_tv_kiosk?register="+device)
            with patch.object(browser,"PAIRING",page), patch.object(browser,"CONFIG_PATH",cfg):
                fleet.registration_screen({},device,folder)
                self.assertFalse(page.exists())
                fleet.registration_screen(response,device,folder)
                self.assertIn("data:image/png",page.read_text())
                self.assertEqual(make.call_args.args[-1],response["registration_url"])
                self.assertEqual(browser.load_config()["pages"][0]["url"],page.as_uri())
                fleet.registration_screen(dict(registered=True),device,folder)
                self.assertEqual(browser.load_config()["pages"][0]["name"],"Miami")

    def test_samsung_local_and_fleet_settings(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(fleet,"STATE",Path(tmp)),patch.object(server,"STATE_DIR",Path(tmp)):
            path = Path(tmp)/"remote-controls"
            server.save_remote({"restore":"yes"})
            self.assertEqual(path.read_text().strip(),fleet.REMOTE_DEFAULT)
            job = "samsung:on:600:status_pi:disabled:kiosk_home:close_panel:"+"a"*32
            fleet.apply(job)
            with self.assertRaises(ValueError):
                fleet.apply(job.replace("disabled","reboot"))
            funcs=(ROOT/"scripts/rahamin-kiosk-remote").read_text().split('echo "Rahamin Kiosk Samsung remote listener starting"')[0]
            script = funcs+'\naction=kiosk_home\nremote_settings\necho "$action $repeat_ms"'
            self.assertEqual(subprocess.check_output(["sh","-c",script],env={"KIOSK_STATE_DIR":tmp},text=True).strip(),"status_pi 600")
            self.assertIn("selected>Pi information",server.remote_panel({"csrf":"demo"}))
