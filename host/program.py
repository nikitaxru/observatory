"""UTC observing windows and a durable, local, at-most-once execution record."""

import hashlib
import json
import os
import re
import signal
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import validate_plan
from .links import secured, unique_fields
from .session import ConditionsChanged, NoConditions


class Stop:
    """Deliver service stops at control boundaries, never halfway through shutdown."""

    requested = False

    def request(self, *_):
        self.requested = True

    def check(self):
        if self.requested:
            raise InterruptedError("scheduler stop requested")

    def sleep(self, seconds):
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            self.check()
            time.sleep(min(0.2, left))
        self.check()

    def install(self, stack):
        for sig in (signal.SIGINT, signal.SIGTERM):
            previous = signal.signal(sig, self.request)
            stack.callback(signal.signal, sig, previous)


@contextmanager
def owner(root):
    """The scheduler and an emergency stop must not compete, even without USB."""
    folder = Path(root)
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / ".owner").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("cannot take exclusive ownership of observatory") from exc
        yield


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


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
        result.append((name, start, end, fingerprint(task), task["targets"]))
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


class Interrupted(RuntimeError):
    def __init__(self, path, saved, start, end):
        super().__init__("inspect interrupted observation: " + str(path))
        self.path, self.saved, self.start, self.end = path, saved, start, end


def pending(program, root):
    ledger = Path(root) / "windows"
    rows = windows(program)
    finished = {}
    interrupted = None
    # Path.glob suppresses directory read failures on Python 3.13.
    try:
        records = sorted(ledger.iterdir())
    except FileNotFoundError:
        if ledger.is_symlink():
            raise
        records = []
    for record in records:
        if record.suffix != ".json":
            continue
        saved = json.loads(record.read_text(), object_pairs_hook=unique_fields)
        if saved.get("state") == "running" and saved.get("station"):
            if interrupted is not None or saved.get("id") != record.stem:
                raise RuntimeError("inspect interrupted records: " + str(record))
            interrupted = record, saved
            continue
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
    if interrupted:
        path, saved = interrupted
        for job, start, end, digest, _ in todo:
            if job == path and saved.get("sha256") == digest:
                raise Interrupted(path, saved, start, end)
        raise RuntimeError("inspect interrupted observation with unmatched plan: " + str(path))
    return todo


def startup(plan, root, site, clock, connect):
    """Under owner(), allow one stop-only pass for a known, recent crash."""
    try:
        return pending(plan, root)
    except Interrupted as incident:
        record, path = incident.saved, incident.path
        now = clock.utc()
        if (
            record["station"] != fingerprint(site)
            or set(record) != {"id", "sha256", "station", "state", "claimed", "started", "log"}
            or not re.fullmatch(r"[a-f0-9]{32}\.jsonl", record["log"])
            or utc(record["claimed"]) > utc(record["started"])
            or not incident.start <= utc(record["started"]) <= now
            or utc(record["started"]) >= incident.end
            or now > incident.end + timedelta(seconds=site["shutdown_s"])
        ):
            raise
        # Consume the one attempt before I/O. A second crash or a lost reply
        # must never turn a service restart loop into repeated device commands.
        record.update(state="interrupted", stop_started=now.isoformat(), shutdown_ok=False)
        write_record(path, record)
        try:
            s = connect()
            record["stop_log"] = s.logfile.name
            s.shutdown(interrupted=True)
            record["shutdown_ok"] = s.shutdown_ok
        except BaseException as exc:
            record["reason"] = str(exc)
            raise
        finally:
            record["finished"] = clock.utc().isoformat()
            write_record(path, record)
        raise RuntimeError(
            f"interrupted observation stopped, inspect before restart: {path}"
        ) from None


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
                    state="running",
                    started=s.clock.utc().isoformat(),
                    log=s.logfile.name,
                    station=fingerprint(s.cfg),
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
