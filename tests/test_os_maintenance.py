import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location("maintenance",Path(__file__).resolve().parents[1]/"scripts/os_maintenance.py")
osjob=importlib.util.module_from_spec(spec)
spec.loader.exec_module(osjob)
PLAN = "1 upgraded, 0 newly installed, 0 to remove and 6 not upgraded.\nInst package"
HELD = "0 upgraded, 0 newly installed, 0 to remove and 6 not upgraded."


class Maintenance(unittest.TestCase):
    def test_preview_does_not_install(self):
        output="Inst kernel [1:1] (1:2 stable)\nRemv libcamera0.7 [0.7]\nInst libcamera0.8 (0.8 stable)"
        with patch.object(osjob,"guard",return_value=None),patch.object(osjob,"run",side_effect=["",HELD,output]) as run:
            osjob.maintain("check")
            self.assertEqual(self.state()["preview"],["Inst kernel 1:1 1:2","Remv libcamera0.7 0.7 -","Inst libcamera0.8 - 0.8"])
            self.assertIn("-s",run.call_args.args)
            self.assertEqual(run.call_count,3)
    def test_only_reviewed_transition(self):
        plan = ("5 upgraded, 3 newly installed, 1 to remove and 0 not upgraded.\n"
                "Remv libcamera0.7 [0.7.1+rpt20260609-1]\n" +
                "".join(f"Inst {p} ({v} Raspberry Pi Foundation:stable)\n"
                        for p,v in osjob.ADVANCED.items()))
        osjob.validate_transition(plan)
        pi5=plan.replace("0.7.1+rpt20260609-1","0.7.2+rpt20260817-1")
        osjob.validate_transition(pi5)
        with self.assertRaises(ValueError):
            osjob.validate_transition(pi5.replace("20260817","20260818"))
        for bad in [plan+"Remv chromium\n",plan.replace("0.8.0","0.9.0"),
                    plan.replace("libcamera0.7","other"),plan+"Inst other (1 stable)"]:
            with self.assertRaises(ValueError):
                osjob.validate_transition(bad)
        with patch.object(osjob,"guard",return_value=None),patch.object(osjob,"run",
                side_effect=["",HELD,plan,"",plan+"Remv chromium\n"]) as run:
            with self.assertRaises(ValueError):
                osjob.maintain("advanced")
            self.assertFalse(any("--no-download" in c.args for c in run.call_args_list))
            self.assertEqual(self.state()["failure_stage"],"plan")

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
        with patch.object(osjob,"guard",return_value=None),patch.object(osjob,"run",return_value=PLAN) as run:
            osjob.maintain("initial")
            self.assertEqual(self.state()["pending"],1)
            osjob.maintain("pause")
            osjob.maintain("auto")
            self.assertEqual(run.call_count,2)
            osjob.maintain("resume")
            self.assertFalse((osjob.ROOT/"paused").exists())

    def test_safety_rechecked_before_install(self):
        with patch.object(osjob,"guard",side_effect=[None,"hot"]),patch.object(osjob,"run",return_value=PLAN) as run:
            osjob.maintain("install")
            self.assertEqual(self.state()["state"],"hot")
            self.assertIn("--download-only",run.call_args.args)

    def test_no_removals_or_reboot(self):
        with patch.object(osjob,"guard",return_value=None),patch.object(osjob,"run",side_effect=["",PLAN,"","",HELD]) as run:
            osjob.maintain("auto")
            self.assertEqual(self.state()["state"],"pending")
            self.assertEqual(self.state()["held"],6)
            self.assertEqual(self.state()["pending"],0)
            for call in run.call_args_list:
                self.assertEqual(call.args[0],"apt-get")
                if call.args[-1]!="update":
                    self.assertEqual(call.args[-3:],("--no-remove","--with-new-pkgs","upgrade"))

    def test_fail_closed_then_refresh_without_install(self):
        with patch.object(osjob,"guard",return_value=None),patch.object(osjob,"run",side_effect=[
                "",PLAN+"\nRemv libcamera0.7","",HELD]) as run:
            with self.assertRaises(ValueError):
                osjob.maintain("install")
            self.assertEqual(self.state()["failure_stage"],"plan")
            osjob.maintain("initial")
            self.assertNotIn("failure_stage",self.state())
            self.assertEqual(self.state()["held"],6)
            self.assertEqual(run.call_count,4)
