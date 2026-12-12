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

    def execute(self, verdict, offline=False, extra=()):
        mode = ["--offline"] if offline else "--dut U --fixture J --isolated-confirmed".split()
        argv = [
            "factory",
            *mode,
            *extra,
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

    def add_remote_pad(self):
        # A sixth net far outside the geometric search and off all power rails.
        arm = '<net name="ARM"><node ref="U1" pin="12"/></net>'
        Path("build/station.xml").write_text(XML.replace("</nets>", arm + "</nets>"))
        pad = "317/ARM             U1    -12   D0394PA00X+065022Y-026254X0669Y0000R000 S0\n"
        Path("build/station.d356").write_text(LAYOUT.replace("999\n", pad + "999\n"))
        rails = {"GND": "J1.2", "V33": "U1.36", "V5": "J1.1", "VSYS": "U1.39", VBUS: "U1.40"}
        with Path("one-copper.csv").open("a") as bare:
            for net, ref in rails.items():
                bare.write(f"U1.12,{ref},ARM,{net},N1,1e8\n")
        return "".join(f"U1.12,{ref},ARM,{net},N1,>100\n" for net, ref in rails.items())

    def test_all_nets_needs_new_readings_even_if_short_form_passes(self):
        self.add_remote_pad()
        report = self.execute("PASS", offline=True)
        self.assertEqual(report["measurements"]["bridges"]["expected_net_pairs"], 10)
        self.assertEqual(report["measurements"]["bridges"]["total_net_pairs"], 15)
        Path("run.json").unlink()
        report = self.execute("INCOMPLETE", extra=["--all-nets"])
        self.assertIn("5 missing pairs", report["errors"][0])
        self.usb.assert_not_called()

    def test_all_nets_checks_remote_short_before_usb(self):
        extra = self.add_remote_pad()
        path = Path("one-bridges.csv")
        complete = path.read_text() + extra
        path.write_text(complete)
        report = self.execute("PASS", offline=True, extra=["--all-nets"])
        record = report["measurements"]["bridges"]
        self.assertEqual(record["expected_pairs"], 15)
        self.assertEqual(record["expected_net_pairs"], record["total_net_pairs"])
        self.assertIn("every pair", record["scope"])
        Path("run.json").unlink()
        path.write_text(complete.replace("ARM,V5,N1,>100", "ARM,V5,N1,0.1"))
        bad = self.execute("FAIL", extra=["--all-nets"])
        self.assertIn("ARM / V5", bad["errors"][0])
        self.usb.assert_not_called()

    def guard_records(self, powered):
        """Miniature netlist with a known cross-domain pair. No layout needed."""
        Path("build/guard").mkdir(exist_ok=True)
        Path("build/guard/guard.xml").write_text(
            """<export><design><sheet><title_block><rev>C</rev></title_block></sheet></design>
            <components>
            <comp ref="J1"><value>CTRL</value><sheetpath names="/"/></comp>
            <comp ref="J2"><value>PLATES</value><sheetpath names="/"/></comp>
            </components><nets>
            <net name="V33"><node ref="J1" pin="1"/><node ref="J1" pin="2"/></net>
            <net name="PLATE_A"><node ref="J2" pin="1"/><node ref="J2" pin="2"/></net>
            </nets></export>"""
        )
        forms = [
            "Reference,Expected,Unit,Min,Max,Serial,Observed,Measured,Visual",
            "J1,CTRL,,,,N1,CTRL,,OK",
            "J2,PLATES,,,,N1,PLATES,,OK",
        ]
        for state in ("off", "00", "01", "10", "11"):
            for a, b in combinations(("J2.1", "J3.1", "J2.2", "J3.2"), 2):
                if state == "01" and a[-1] == b[-1]:
                    band, reading = "conduct,mV,12,23", "N1,conduct,16,OK"
                else:
                    band, reading = "isolate,mV,980,1020", "N1,isolate,999,OK"
                forms.append(f"{state}/{a}/{b},{band}," + (reading if powered else ",,,"))
        for package in ("U1", "U2"):
            for a, b in ((8, 7), (6, 5)):
                reading = "N1,isolate,999,OK" if powered else ",,,"
                forms.append(f"off/{package}.{a}/{package}.{b},isolate,mV,980,1020,{reading}")
        for pin, low, high, level in (("J2.1", 410, 495, 447), ("J2.2", 34, 51, 42)):
            reading = f"N1,bias,{level},OK" if powered else ",,,"
            forms.append(f"bias/{pin},bias,mV,{low},{high},{reading}")
        for sign, low, high, level in (
            ("positive", 1050, 1600, 1310),
            ("negative", -420, -40, -228),
            ("common_high", 155, 540, 345),
            ("common_low", -500, -115, -308),
        ):
            reading = f"N1,inhibit,{level},OK" if powered else ",,,"
            forms.append(f"trip/{sign},inhibit,mV,{low},{high},{reading}")
        for cause in ("positive", "negative", "common_high", "common_low", "command"):
            reading = "N1,release,212,OK" if powered else ",,,"
            forms.append(f"delay/{cause},release,ms,140,280,{reading}")
        for stimulus in ("zero", "positive", "negative", "common_high", "common_low"):
            for ref in ("R3", "R4", "R5", "R6"):
                band, reading = (
                    ("on,mV,1370,2450", "N1,on,2050,OK")
                    if stimulus == "zero"
                    else ("off,mV,-10,90", "N1,off,0,OK")
                )
                forms.append(f"led/{stimulus}/{ref},{band}," + (reading if powered else ",,,"))
        Path("one.csv").write_text("\n".join(forms) + "\n")
        joints = "J1.1,J1.2,V33,V33,N1,0.1\nJ2.1,J2.2,PLATE_A,PLATE_A,N1,0.1\n"
        bridge = "J2.1,J1.1,PLATE_A,V33,N1,"
        fields = ",NetA,NetB,Serial,Ohm\n"
        Path("one-copper.csv").write_text("PadA,PadB" + fields + joints + bridge + "1e8\n")
        Path("one-joints.csv").write_text("LeadA,LeadB" + fields + joints)
        Path("one-bridges.csv").write_text("NeighborA,NeighborB" + fields + bridge + ">100\n")

    def test_guard_pre_power_report_cannot_be_reused_for_final_inspection(self):
        self.guard_records(False)
        result = self.execute("PASS", True, ["--guard", "--unpowered"])
        self.assertEqual(result["procedure"], "guard-c1")
        self.assertIn("unpowered only", result["scope"])
        self.assertEqual(result["measurements"]["copper"]["revision"], "C")
        self.assertEqual(result["measurements"]["bridges"]["expected_pairs"], 1)
        Path("run.json").unlink()
        self.execute("INCOMPLETE", True, ["--guard"])
        self.usb.assert_not_called()

    def test_guard_rejects_control_to_plate_bridge_and_incorrect_switch(self):
        self.guard_records(True)
        result = self.execute("PASS", True, ["--guard"])
        self.assertIn("switch measurements", result["scope"])
        Path("run.json").unlink()
        self.execute("INCOMPLETE", True, ["--guard", "--unpowered"])
        for filename, before, after, diagnostic in (
            ("one-bridges.csv", ">100", "0.1", "PLATE_A / V33"),
            ("one.csv", "conduct,16", "conduct,999", "01/J2.1/J3.1"),
            ("one.csv", "bias,447", "bias,1520", "bias/J2.1"),
            ("one.csv", "bias,42,", "bias,21,", "bias/J2.2"),
            ("one.csv", "inhibit,345", "no_edge,", "trip/common_high"),
            ("one.csv", "release,212", "no_edge,", "delay/positive"),
            ("one.csv", "inhibit,345", "inhibit,740", "trip/common_high"),
            ("one.csv", "inhibit,-308", "inhibit,308", "trip/common_low"),
            ("one.csv", "inhibit,-228", "inhibit,228", "trip/negative"),
            ("one.csv", "inhibit,1310", "inhibit,1970", "trip/positive"),
            ("one.csv", "release,212", "release,12", "delay/positive"),
            ("one.csv", "off,0,OK", "off,2050,OK", "led/positive/R3"),
            ("one.csv", "CTRL,,OK", "CTRL,,FAIL", "visual inspection"),
        ):
            Path("run.json").unlink()
            self.guard_records(True)
            path = Path(filename)
            path.write_text(path.read_text().replace(before, after, 1))
            report = self.execute("FAIL", True, ["--guard"])
            self.assertIn(diagnostic, report["errors"][0])
        self.usb.assert_not_called()

    def test_guard_missing_edge_requires_explicit_observation_and_no_number(self):
        for replacement in ("inhibit,", "no_edge,345", ","):
            self.guard_records(True)
            path = Path("one.csv")
            path.write_text(path.read_text().replace("inhibit,345", replacement))
            self.execute("INCOMPLETE", True, ["--guard"])
            Path("run.json").unlink()

    def test_guard_cannot_open_station_ports_or_use_simulated_mode(self):
        for mode in (["--simulate"], ["--dut", "U", "--fixture", "J", "--isolated-confirmed"]):
            args = ["factory", *mode, "--guard", "--report", "run.json"]
            with patch.object(sys, "argv", args), patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit):
                    cli.main()
            self.assertFalse(Path("run.json").exists())
        self.usb.assert_not_called()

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
            ("one.csv", "Pico,,OK", "Pico,,FAIL", "FAIL"),
            ("one.csv", "Pico,,OK", "WrongPart,,OK", "FAIL"),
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
