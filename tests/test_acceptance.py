"""Run the operator CLI on small, independent assembly records. Never open USB."""

import io
import json
import sys
import unittest
from contextlib import chdir, nullcontext, redirect_stdout
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from factory import __main__ as cli
from factory.service import REVISION
from sim.assembly import Bench

XML = f"""<export>
<design><sheet><title_block><rev>{REVISION}</rev></title_block></sheet></design>
<components>
<comp ref="J1"><value>Power</value><sheetpath names="/"/></comp>
<comp ref="U1"><value>Pico</value><sheetpath names="/"/></comp>
</components>
<nets>
<net name="V5"><node ref="J1" pin="1"/></net>
<net name="GND"><node ref="J1" pin="2"/><node ref="U1" pin="38"/></net>
<net name="V33"><node ref="U1" pin="36"/></net>
<net name="VSYS"><node ref="U1" pin="39"/></net>
<net name="unconnected-(U1-VBUS-Pad40)"><node ref="U1" pin="40"/></net>
</nets></export>"""
LAYOUT = """P  UNITS CUST 0
P  NNAMEM000X unconnected-(U1-VBUS-Pad40)
317/V5              J1    -1    D0413PA00X+049122Y-023654X0689Y0689R000 S0
317/GND             J1    -2    D0413PA00X+049122Y-024654X0689Y0000R000 S0
317/V33             U1    -36   D0394PA00X+045022Y-026254X0669Y0000R000 S0
317/GND             U1    -38   D0394PA00X+045022Y-024254X0669Y0000R000 S0
317/VSYS            U1    -39   D0394PA00X+045022Y-023254X0669Y0000R000 S0
317M000X            U1    -40   D0394PA00X+045022Y-022254X0669Y0000R000 S0
999
"""
VBUS = "unconnected-(U1-VBUS-Pad40)"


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
            "J1,Power,,,,N1,Power,,OK\n"
            "U1,Pico,,,,N1,Pico,,OK\n"
        )
        pads = {"GND": "J1.2", "V33": "U1.36", "V5": "J1.1", "VSYS": "U1.39", VBUS: "U1.40"}
        Path("one-copper.csv").write_text(
            "PadA,PadB,NetA,NetB,Serial,Ohm\nJ1.2,U1.38,GND,GND,N1,0.1\n"
            + "".join(f"{pads[a]},{pads[b]},{a},{b},N1,1e8\n" for a, b in combinations(pads, 2))
        )
        Path("one-joints.csv").write_text(
            "LeadA,LeadB,NetA,NetB,Serial,Ohm\nJ1.2,U1.38,GND,GND,N1,0.2\n"
        )
        Path("one-bridges.csv").write_text(
            "NeighborA,NeighborB,NetA,NetB,Serial,Ohm\n"
            "J1.1,J1.2,V5,GND,N1,>100\n"
            "U1.38,U1.39,GND,VSYS,N1,>100\n"
            f"U1.39,U1.40,VSYS,{VBUS},N1,>100\n"
            "U1.39,J1.1,VSYS,V5,N1,>100\n"
            "U1.39,U1.36,VSYS,V33,N1,>100\n"
            "J1.1,U1.36,V5,V33,N1,>100\n"
            f"J1.1,U1.40,V5,{VBUS},N1,>100\n"
            f"U1.36,U1.40,V33,{VBUS},N1,>100\n"
            "U1.36,J1.2,V33,GND,N1,>100\n"
            f"U1.40,J1.2,{VBUS},GND,N1,>100\n"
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
        self.assertEqual(records["copper"]["expected_pairs"], 11)
        self.assertEqual(records["bridges"]["expected_pairs"], 10)
        self.assertEqual(records["copper"]["isolation_min_ohm"], 1e6)
        self.assertEqual(records["joints"]["continuity_max_ohm"], 2)
        self.assertEqual(records["bridges"]["bridge_min_ohm"], 3)
        self.assertEqual(len({part["netlist_sha256"] for part in records.values()}), 1)

    def test_offline_success_cannot_mask_usb_failure(self):
        report = self.execute("INCOMPLETE")
        self.usb.assert_called_once()
        self.assertEqual(report["errors"], ["USB"])
        self.assertEqual(report["measurements"]["bridges"]["result"], "PASS")

    def test_dut_port_opens_only_after_j1_discharge_and_usb_confirmation(self):
        lab = Bench(logic=SimpleNamespace(outputs=lambda *_: 0))
        lab.usb = False
        jig = lab.links()[1].port
        jig.reset_input_buffer = lambda: None

        def connect(port, *args, **kwargs):
            if port == "J":
                return nullcontext(jig)
            raise OSError("DUT not connected")

        self.usb.side_effect = connect
        with patch("builtins.input", side_effect=EOFError):
            result = self.execute("INCOMPLETE")
        self.assertEqual(result["errors"], ["DUT connection not confirmed"])
        self.assertEqual([r["powered"] for r in result["cold_power"]], [0, 1, 0])
        self.assertFalse(lab.powered())
        self.usb.assert_called_once()
        Path("run.json").unlink()
        with patch("builtins.input", return_value=""):
            result = self.execute("INCOMPLETE")
        self.assertEqual(result["errors"], ["DUT not connected"])
        self.assertEqual(self.usb.call_args.args[0], "U")

    def test_defective_or_mixed_records_cannot_start_bench(self):
        for file, before, after, verdict in [
            ("one.csv", "Pico,,OK", "Pico,,", "INCOMPLETE"),
            ("one-copper.csv", "1e8", "0.4", "FAIL"),
            ("one-joints.csv", "0.2", "5", "FAIL"),
            ("one-bridges.csv", ">100", "0.2", "FAIL"),
            ("one-bridges.csv", "V5,V33,N1,>100", "V5,V33,N1,0.2", "FAIL"),
            ("one-bridges.csv", "U1.39,J1.1,VSYS,V5,N1,>100\n", "", "INCOMPLETE"),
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
