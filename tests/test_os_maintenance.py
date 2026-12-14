import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location("maintenance",Path(__file__).resolve().parents[1]/"scripts/os_maintenance.py")
osjob=importlib.util.module_from_spec(spec)
spec.loader.exec_module(osjob)


class Maintenance(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        osjob.ROOT=Path(tmp.name)
        osjob.REPORT=osjob.ROOT/"status.json"

    def state(self):
        return json.loads(osjob.REPORT.read_text())

    def test_low_power_defers_all_writes_to_packages(self):
        with patch.object(osjob,"run",return_value="throttled=0x50005") as run:
            osjob.maintain("auto")
            run.assert_called_once_with("vcgencmd","get_throttled")
            self.assertEqual(self.state()["state"],"power")

    def test_check_and_pause(self):
        with patch.object(osjob,"guard",return_value=None),patch.object(osjob,"run",return_value="Inst package") as run:
            osjob.maintain("initial")
            self.assertEqual(self.state()["pending"],1)
            osjob.maintain("pause")
            osjob.maintain("auto")
            self.assertEqual(run.call_count,2)
            osjob.maintain("resume")
            self.assertFalse((osjob.ROOT/"paused").exists())

    def test_safety_rechecked_before_install(self):
        with patch.object(osjob,"guard",side_effect=[None,"hot"]),patch.object(osjob,"run",return_value="Inst package") as run:
            osjob.maintain("install")
            self.assertEqual(self.state()["state"],"hot")
            self.assertIn("--download-only",run.call_args.args)

    def test_no_removals_or_reboot(self):
        with patch.object(osjob,"guard",return_value=None),patch.object(osjob,"run",side_effect=["","Inst package","","",""]) as run:
            osjob.maintain("auto")
            self.assertEqual(self.state()["state"],"current")
            for call in run.call_args_list:
                self.assertEqual(call.args[0],"apt-get")
                if "-y" in call.args:
                    self.assertIn("--no-remove",call.args)
