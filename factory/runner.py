"""One acceptance sequence for the physical fixture and fault injection."""

import json
import secrets
from dataclasses import asdict

from firmware.wire import decode, frame

from .service import RELEASE_PROBE
from .spec import OUTPUTS, diagnose, differences, expected_mask, supply_errors, vectors


class Link:
    def __init__(self, port, role):
        self.port = port
        self.role = role
        self.token = secrets.token_hex(8)
        self.seq = 0

    def identify(self):
        uid = self.call("hello")
        if (
            not isinstance(uid, str)
            or len(uid) != 16
            or not all(c in "0123456789abcdef" for c in uid)
        ):
            raise ValueError("invalid " + self.role + " identity")
        return uid

    def call(self, command, args=None):
        header = [self.token, self.seq, self.role, command]
        self.port.write(frame(json.dumps(header + [args])))
        raw = self.port.readline(512)
        if not raw.endswith(b"\n"):
            raise TimeoutError(self.role + " " + command)
        payload = decode(raw)
        if payload == "ERROR":
            raise ValueError(self.role + " rejected frame or sequence")
        response = json.loads(payload)
        if not isinstance(response, list) or len(response) != 5 or response[:4] != header:
            raise ValueError("unexpected " + self.role + " response")
        self.seq += 1
        data = response[-1]
        if isinstance(data, dict) and "error" in data:
            raise ValueError(str(data["error"]))
        return data


def readings(data, limits):
    if (
        not isinstance(data, list)
        or len(data) != len(limits)
        or any(type(x) is not int or x < 0 or x > limit for x, limit in zip(data, limits))
    ):
        raise ValueError("invalid fixture data")
    return data


def check_idle(jig, row, command, args, powered=True, *, usb=True):
    rails = readings(jig.call(command, args), (6600, 6600, 6600, 31))
    row["rails_mv"], row["idle"] = rails[:3], rails[3]
    errors = supply_errors(row["rails_mv"], powered, usb=usb)
    errors.extend("idle " + e for e in differences(OUTPUTS, row["idle"], 0))
    return errors


def release(link, report):
    try:
        if link.call("release") != []:
            raise ValueError("release not acknowledged")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report["errors"].append("release: " + str(exc))
        report["result"] = "INCOMPLETE"


def check_cold(jig, report):
    """Only the jig has USB. No stimulus except the current-limited J1 supply."""
    rows = []
    report.update(result="INCOMPLETE", errors=[], cold_power=rows)
    try:
        report["cold_fixture"] = jig.identify()
        for powered in (False, True, False):
            # Allow bulk capacitors to discharge. Never retry a loaded
            # measurement, an asserted output or a protocol error.
            for _ in range(1 if powered else 30):
                row = dict(powered=powered)
                rows.append(row)
                errors = check_idle(jig, row, "supply", int(powered), powered, usb=False)
                if not errors or row["idle"]:
                    break
            if errors:
                report["errors"].extend(errors)
                report["result"] = "FAIL"
                break
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report["errors"].append(str(exc))
    finally:
        release(jig, report)
    # A successful supply test alone cannot produce a passing assembly record.
    return not report["errors"]


def check_supply(dut, jig, report, powered):
    """Compare the IR voltage with Q1 before any stimulus and after the last one."""
    row = dict(powered=powered)
    report["power"].append(row)
    errors = check_idle(jig, row, "supply", int(powered), powered)
    if not errors:
        (row["j1_lost"],) = readings(dut.call("power"), (1,))
        if row["j1_lost"] != int(not powered):
            errors.append("U1.20/J1_LOST disagrees with J2.1/IR")
    if errors:
        report.update(result="FAIL", errors=errors)
        return False
    return True


def check(dut, jig, report):
    """Stop at the first failed measurement. Always attempt to neutralize both ends."""
    report.update(result="INCOMPLETE", rows=[], errors=[], power=[])
    try:
        report["dut"] = dut.identify()
        report["fixture"] = jig.identify()
        if "cold_fixture" in report and report["fixture"] != report["cold_fixture"]:
            raise ValueError("fixture changed after J1 test")
        if report["dut"] == report["fixture"]:
            raise ValueError("duplicate Pico identity")
        for powered in (False, True):
            if not check_supply(dut, jig, report, powered):
                return report
        for v in vectors():
            row = dict(vector=asdict(v), expected_mask=expected_mask(v))
            report["rows"].append(row)
            errors = check_idle(jig, row, "set", [v.inputs, v.currents, v.contact])
            if not errors:
                if v.contact == RELEASE_PROBE:
                    row["dut"] = readings(dut.call("probe_step"), (3300, 50000, 50000, 50000, 3300))
                else:
                    row["dut"] = readings(dut.call("pulse", v.drive), (4095, 3300, 3300, 3300))
                row["fixture"] = readings(jig.call("read"), (31, 31, 100000))
                errors = diagnose(v, row["dut"], row["fixture"])
            if errors:
                report["errors"].extend(errors)
                break
        if report["errors"]:
            report["result"] = "FAIL"
        elif check_supply(dut, jig, report, False):
            report["result"] = "PASS"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report["errors"].append(str(exc))
    finally:
        for link in (dut, jig):
            release(link, report)
    return report
