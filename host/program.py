"""UTC observing windows and a durable, local, at-most-once execution record."""

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import validate_plan
from .links import secured, unique_fields
from .session import ConditionsChanged, NoConditions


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
    finished = {}
    for record in ledger.glob("*.json"):
        saved = json.loads(record.read_text(), object_pairs_hook=unique_fields)
        # An already expired window can be recorded without touching any device.
        if saved["state"] != "expired" and (
            saved["state"]
            not in {"complete", "partial", "unavailable", "skipped", "conditions_lost"}
            or saved.get("shutdown_ok") is not True
        ):
            raise RuntimeError("inspect interrupted or failed observation: " + str(record))
        if saved.get("id") != record.stem:
            raise ValueError("mismatched window record: " + str(record))
        finished[record] = saved["sha256"]
    todo = []
    for name, start, end, digest, targets in rows:
        path = ledger / (name + ".json")
        if path in finished:
            if finished[path] != digest:
                raise ValueError("changed contents of recorded window " + name)
            continue
        todo.append((path, start, end, digest, targets))
    return todo


def wait_for_window(s, start, sleep):
    s.shutdown(require_resume=True)
    try:
        # Recheck after the final sleep, including the hand-off into a window.
        while True:
            board = s.board.exchange(False)
            if not secured(board) or board.get("position", {}).get("review"):
                raise RuntimeError("dome not secure before observing window")
            if not s.at_rest():
                raise RuntimeError("no verified mount standby or driver restarted")
            delay = (start - s.clock.utc()).total_seconds()
            if delay <= 0:
                return
            sleep(min(delay, 60.0))
    except BaseException as exc:
        # Another client could have set tracking again. Re-secure both devices,
        # then fail this window even if recovery succeeded.
        try:
            s.shutdown(require_resume=True)
        except Exception as cleanup:
            if isinstance(exc, Exception):
                raise RuntimeError(f"{exc}, standby recovery failed: {cleanup}") from exc
        raise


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
            wait_for_window(s, start, sleep)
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
                    if not s.written:
                        record["state"] = "skipped"
                    elif len(s.written) == sum(t["frames"] for t in targets):
                        record["state"] = "complete"
                    else:
                        record["state"] = "partial"
                except NoConditions:
                    if not s.shutdown_ok:
                        raise
                    record["state"] = "unavailable"
                except ConditionsChanged as exc:
                    # A normal weather stop can skip to the next *distinct* window.
                    # Never turn a camera or standby failure into a weather skip.
                    if not s.shutdown_ok or not s.at_rest():
                        raise RuntimeError(
                            "standby not verified after change of conditions"
                        ) from exc
                    s.camera_state(require_idle=True)
                    record.update(state="conditions_lost", reason=str(exc))
                if not s.shutdown_ok:
                    raise RuntimeError("closure or mount standby not verified")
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
