"""Run the operator CLI on small, independent assembly records. Never open USB."""

import io
import json
import sys
import unittest
from contextlib import chdir, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from factory import __main__ as cli
from factory.service import REVISION

XML = f"""<export>
<design><sheet><title_block><rev>{REVISION}</rev></title_block></sheet></design>
<components>
<comp ref="U1"><value>Pico</value><sheetpath names="/"/></comp>
</components>
<nets>
<net name="A"><node ref="U1" pin="1"/></net>
<net name="B"><node ref="U1" pin="2"/><node ref="U1" pin="3"/></net>
</nets></export>"""
LAYOUT = """P  UNITS CUST 0
317/A               U1    -1    D0394PA00X+038022Y-022254X0669Y0669R000 S0
317/B               U1    -2    D0394PA00X+038022Y-023254X0669Y0000R000 S0
317/B               U1    -3    D0394PA00X+038022Y-024254X0669Y0000R000 S0
999
"""


class Acceptance(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.enterContext(chdir(directory))
        self.usb = self.enterContext(patch.object(cli.serial, "Serial", side_effect=OSError("USB")))
        Path("build").mkdir()
        Path("build/station.xml").write_text(XML)
        Path("build/station.d356").write_text(LAYOUT)
        Path("one.csv").write_text(
            "Reference,Expected,Unit,Min,Max,Serial,Observed,Measured,Visual\n"
            "U1,Pico,,,,N1,Pico,,OK\n"
        )
        Path("one-copper.csv").write_text(
            "PadA,PadB,NetA,NetB,Serial,Ohm\nU1.2,U1.3,B,B,N1,0.1\nU1.1,U1.2,A,B,N1,1e8\n"
        )
        Path("one-joints.csv").write_text(
            "LeadA,LeadB,NetA,NetB,Serial,Ohm\nU1.2,U1.3,B,B,N1,0.2\n"
        )
        Path("one-bridges.csv").write_text(
            "NeighborA,NeighborB,NetA,NetB,Serial,Ohm\nU1.1,U1.2,A,B,N1,>100\n"
        )

    def execute(self, verdict, offline=False):
        mode = ["--offline"] if offline else "--dut U --fixture J --isolated-confirmed".split()
        argv = [
            "factory",
            *mode,
            *(
                "--assembly one.csv --serial N1 --continuity-max 1 --isolation-min 1e6 "
                "--joint-max 2 --bridge-min 3 --report run.json"
            ).split(),
        ]
        with patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
            if verdict == "PASS":
                cli.main()
            else:
                with self.assertRaises(SystemExit):
                    cli.main()
        result = json.loads(Path("run.json").read_text())
        self.assertEqual(result["result"], verdict)
        self.assertEqual(result["rows"], [])
        return result

    def test_offline_report_records_all_limits_without_usb(self):
        report = self.execute("PASS", offline=True)
        self.usb.assert_not_called()
        self.assertEqual(report["mode"], "OFFLINE")
        records = report["measurements"]
        self.assertEqual(records["copper"]["expected_pairs"], 2)
        self.assertEqual(records["copper"]["isolation_min_ohm"], 1e6)
        self.assertEqual(records["joints"]["continuity_max_ohm"], 2)
        self.assertEqual(records["bridges"]["bridge_min_ohm"], 3)
        self.assertEqual(len({part["netlist_sha256"] for part in records.values()}), 1)

    def test_offline_success_cannot_mask_usb_failure(self):
        report = self.execute("INCOMPLETE")
        self.usb.assert_called_once()
        self.assertEqual(report["errors"], ["USB"])
        self.assertEqual(report["measurements"]["bridges"]["result"], "PASS")

    def test_defective_or_mixed_records_cannot_start_bench(self):
        for file, before, after, verdict in [
            ("one.csv", "Pico,,OK", "Pico,,", "INCOMPLETE"),
            ("one-copper.csv", "1e8", "0.4", "FAIL"),
            ("one-joints.csv", "0.2", "5", "FAIL"),
            ("one-bridges.csv", ">100", "0.2", "FAIL"),
            ("one-bridges.csv", "N1", "N2", "INCOMPLETE"),
            ("build/station.xml", f"<rev>{REVISION}", "<rev>C", "INCOMPLETE"),
        ]:
            with self.subTest(file=file, after=after):
                path = Path(file)
                original = path.read_text()
                path.write_text(original.replace(before, after))
                report = self.execute(verdict)
                self.assertTrue(report["errors"])
                self.usb.assert_not_called()
                path.write_text(original)
                Path("run.json").unlink()

    def test_missing_records_are_incomplete(self):
        Path("one-joints.csv").unlink()
        self.execute("INCOMPLETE")
        self.usb.assert_not_called()
