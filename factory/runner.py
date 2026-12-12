"""One acceptance sequence for the physical fixture and fault injection."""

import json
import secrets
from dataclasses import asdict

from firmware.wire import decode, frame

from .spec import OUTPUTS, diagnose, differences, expected_mask, supply_errors, vectors


class Link:
    def __init__(self, port, role):
        self.port = port
        self.role = role
        self.token = secrets.token_hex(8)
        self.seq = 0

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


def check(dut, jig, report):
    """Stop at the first failed measurement. Always attempt to neutralize both ends."""
    report.update(result="INCOMPLETE", rows=[], errors=[])
    try:
        for label, link in (("dut", dut), ("fixture", jig)):
            uid = link.call("hello")
            if (
                not isinstance(uid, str)
                or len(uid) != 16
                or not all(c in "0123456789abcdef" for c in uid)
            ):
                raise ValueError("invalid " + label + " identity")
            report[label] = uid
        if report["dut"] == report["fixture"]:
            raise ValueError("duplicate Pico identity")
        for v in vectors():
            row = dict(vector=asdict(v), expected_mask=expected_mask(v))
            report["rows"].append(row)
            rails = readings(
                jig.call("set", [v.inputs, v.currents, v.contact]), (6600, 6600, 6600, 31)
            )
            row["rails_mv"], row["idle"] = rails[:3], rails[3]
            errors = supply_errors(row["rails_mv"])
            errors.extend("idle " + e for e in differences(OUTPUTS, row["idle"], 0))
            if not errors:
                row["dut"] = readings(dut.call("pulse", v.drive), (4095, 3300, 3300, 3300))
                row["fixture"] = readings(jig.call("read"), (31, 31, 100000))
                errors = diagnose(v, row["dut"], row["fixture"])
            if errors:
                report["errors"].extend(errors)
                break
        report["result"] = "FAIL" if report["errors"] else "PASS"
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report["errors"].append(str(exc))
    finally:
        for link in (dut, jig):
            try:
                if link.call("release") != []:
                    raise ValueError("release not acknowledged")
            except (OSError, ValueError, TypeError, KeyError) as exc:
                report["errors"].append("release: " + str(exc))
                report["result"] = "INCOMPLETE"
    return report
