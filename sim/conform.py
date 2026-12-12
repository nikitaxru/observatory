"""Run ASCOM ConformU against a new local, simulated dome for each suite."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from host.alpaca_http import BASE, server
from host.api import Dome
from sim.demo import SITE, Lab

OUT = Path("build/conform")


def evaluate(suite, log, result):
    if suite == "alpacaprotocol":
        # ConformU 4.5.3 provides only a text summary for this command.
        match = re.search(
            r"Found (\d+) errors?, (\d+) issues? and (\d+) information messages?", log
        )
        if "Device exposes interface version 3" not in log:
            raise ValueError("missing IDomeV3 protocol tests")
        if match:
            return dict(
                zip(("errors", "issues", "information"), map(int, match.groups()), strict=True)
            )
        if log.rstrip().endswith(
            "Your device passes ASCOM Alpaca protocol validation!!"
        ) and not re.search(r"\s(?:ERROR|ISSUE)\s", log):
            return dict(errors=0, issues=0, information=0)
        raise ValueError("missing Alpaca protocol summary")
    report = json.loads(result.read_text())
    if not report["TimingCount"] or "DeviceState" not in log:
        raise ValueError("missing Dome test results")
    return dict(
        errors=report["ErrorCount"],
        issues=report["IssueCount"],
        alerts=report["ConfigurationAlertCount"],
        timing=report["TimingIssuesCount"],
    )


def invoke(binary, suite, target, lab, dome, directory):
    raw = directory / (suite + ".json")
    cmd = [binary, suite, target, "-n", str(directory / (suite + ".log")), "-r", str(raw)]
    console = OUT / (suite + ".txt")
    env = dict(os.environ, HOME=str(directory), DOTNET_CLI_TELEMETRY_OPTOUT="1")
    (directory / "Documents").mkdir()
    with (
        console.open("w") as file,
        subprocess.Popen(
            cmd, cwd=directory, env=env, stdout=file, stderr=subprocess.STDOUT
        ) as proc,
    ):
        try:
            deadline = time.monotonic() + 480
            while proc.poll() is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError(suite)
                with dome.lock:
                    lab.wait()
                    dome.refresh()
                time.sleep(0.009)
        finally:
            if proc.poll() is None:
                proc.kill()
    if raw.exists():
        shutil.copyfile(raw, OUT / raw.name)
    log = console.read_text()
    counts = evaluate(suite, log, raw)
    passed = (
        not proc.returncode
        and not dome.fault
        and all(value == 0 for key, value in counts.items() if key != "information")
    )
    return dict(passed=passed, exit_code=proc.returncode, counts=counts, fault=dome.fault)


def run(binary, suite):
    lab = Lab()
    lab.values["atpark"] = False
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp).resolve()
        session = lab.session(directory)
        session.cfg = dict(SITE, client_timeout=180, max_session_s=80000)
        lab.plant.advance(1500, False)
        dome = Dome(session)
        dome.refresh()
        with server(dome, 0) as http:
            target = f"http://127.0.0.1:{http.server_port}{BASE.rstrip('/')}"
            worker = threading.Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                result = invoke(binary, suite, target, lab, dome, directory)
            finally:
                dome.retire()
                http.shutdown()
                worker.join()
                try:
                    session.shutdown()
                finally:
                    if session.logfile.exists():
                        shutil.copyfile(session.logfile, OUT / (suite + ".jsonl"))
        return result


def main():
    binary = shutil.which(os.environ.get("CONFORMU", "conformu"))
    if not binary:
        raise SystemExit("Set CONFORMU to the ConformU CLI executable")
    OUT.mkdir(parents=True, exist_ok=True)
    summary = OUT / "summary.json"
    data = dict(mode="SIMULATION", result="INCOMPLETE", suites={})
    summary.write_text(json.dumps(data, indent=2) + "\n")
    for suite in ("conformance", "alpacaprotocol"):
        print("SIMULATION", suite, flush=True)
        result = run(str(Path(binary).resolve()), suite)
        data["suites"][suite] = result
        print(suite, result, flush=True)
        summary.write_text(json.dumps(data, indent=2) + "\n")
    passed = all(item["passed"] for item in data["suites"].values())
    data["result"] = "PASS" if passed else "FAIL"
    summary.write_text(json.dumps(data, indent=2) + "\n")
    if not passed:
        raise SystemExit("ConformU findings, see build/conform/")


if __name__ == "__main__":
    main()
