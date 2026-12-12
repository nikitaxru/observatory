"""UTC observing windows and a durable, local, at-most-once execution record."""

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import validate_plan
from .links import secured
from .session import NoConditions


def utc(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("timestamps require an explicit UTC offset")
    return dt.astimezone(timezone.utc)


def windows(program):
    if not isinstance(program, list) or not program:
        raise ValueError("empty program")
    previous = None
    result = []
    names = set()
    for task in program:
        name = task["id"]
        if not re.fullmatch("[a-z0-9][a-z0-9_-]{0,79}", name) or name in names:
            raise ValueError("invalid or duplicate observing window id")
        names.add(name)
        start, end = utc(task["start"]), utc(task["end"])
        if start >= end or previous and start < previous:
            raise ValueError("invalid, overlapping or unordered windows")
        previous = end
        validate_plan(task["targets"])
        digest = hashlib.sha256(
            json.dumps(task, sort_keys=True, allow_nan=False).encode()
        ).hexdigest()
        result.append((name, start, end, digest, task["targets"]))
    return result


def write_record(path, record, creating=False):
    target = path if creating else path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    with target.open("x") as f:
        json.dump(record, f, allow_nan=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    if not creating:
        os.replace(target, path)
    if os.name == "posix":
        fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def pending(program, root):
    ledger = Path(root) / "windows"
    rows = windows(program)
    for record in ledger.glob("*.json"):
        if json.loads(record.read_text())["state"] not in {
            "complete",
            "expired",
            "unavailable",
            "skipped",
        }:
            raise RuntimeError("inspect interrupted or failed observation: " + str(record))
    todo = []
    for name, start, end, digest, targets in rows:
        path = ledger / (name + ".json")
        if path.exists():
            if json.loads(path.read_text())["sha256"] != digest:
                raise ValueError("changed contents of recorded window " + name)
            continue
        todo.append((path, start, end, digest, targets))
    return todo


def run(program, root, factory, sleep):
    todo = pending(program, root)
    if not todo:
        return []
    (Path(root) / "windows").mkdir(parents=True, exist_ok=True)
    records = []
    for path, start, end, digest, targets in todo:
        s = factory()
        clock = s.clock
        record = dict(id=path.stem, sha256=digest, state="claimed", claimed=clock.utc().isoformat())
        if clock.utc() >= end:
            record["state"] = "expired"
            write_record(path, record, creating=True)
            records.append(record)
            continue
        write_record(path, record, creating=True)
        try:
            # Close and confirm both devices before the first long wait. Subsequent
            # windows check both again; they never carry the previous night's lease.
            s.shutdown()
            # Recheck after the final sleep, including the hand-off into a window.
            while True:
                board = s.board.exchange(False)
                if not secured(board) or board.get("position", {}).get("review"):
                    raise RuntimeError("dome not secure before observing window")
                if s.telescope.get("slewing") is not False or s.telescope.get("atpark") is not True:
                    raise RuntimeError("mount left park during standby")
                delay = (start - clock.utc()).total_seconds()
                if delay <= 0:
                    break
                sleep(min(delay, 60.0))
            if clock.utc() >= end:
                record["state"] = "expired"
            else:
                s = factory()
                record.update(
                    state="running", started=s.clock.utc().isoformat(), log=s.logfile.name
                )
                write_record(path, record)
                try:
                    s.observe(targets, end=end)
                    record["state"] = "complete" if s.written else "skipped"
                except NoConditions:
                    if not s.shutdown_ok:
                        raise
                    record["state"] = "unavailable"
                if not s.shutdown_ok:
                    raise RuntimeError("closure or park not verified")
                final = s.board.exchange(False)
                if not secured(final):
                    s.shutdown_ok = False
                    raise RuntimeError("lost shutter confirmation after shutdown")
                if final.get("position", {}).get("review"):
                    raise RuntimeError("position inspection required")
        except BaseException as exc:
            record.update(state="failed", reason=str(exc))
            raise
        finally:
            record.update(
                finished=clock.utc().isoformat(),
                files=[p.name for p in s.written],
                shutdown_ok=s.shutdown_ok,
            )
            write_record(path, record)
        records.append(record)
    return records
