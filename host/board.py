"""One command to the board, without a telescope, a camera or weather.

Standard library only, so that it also runs on the Python 3.8 of a Windows 7 server.
"""

import argparse
import signal
from contextlib import ExitStack
from pathlib import Path

from . import lan
from .links import read_json
from .standby import Clock, DomeStop

COMMANDS = dict(status="", open="OPEN", close="CLOSE", stop="STOP", restart="RESTART", az="AZ")
SHOWN = "mode", "az", "home", "shutter", "shutter_confirmed", "permit", "fault"
PERMIT_S = 10  # the board grants a permit a few seconds after the first good frame
RETRY_S = 10  # the board listens again within seconds of a dropped connection
CLOSE_S = 600  # a search of a whole turn and a full stroke of the shutter, with a margin


class Keys:
    """Count Ctrl+C. Raised as an exception it would cut an exchange with the board in half."""

    def __init__(self):
        self.pressed = self.taken = 0

    def __enter__(self):
        self.before = signal.signal(signal.SIGINT, self.press)
        return self

    def __exit__(self, *_):
        signal.signal(signal.SIGINT, self.before)

    def press(self, *_):
        self.pressed += 1

    def take(self):
        """One press at a time. The handler may run between any two steps, so only it counts."""
        if self.taken == self.pressed:
            return False
        self.taken += 1
        return True


class Screen:
    """Print the state only when it changes."""

    def __init__(self):
        self.line = None

    def show(self, state):
        values = dict(state, az=None if state["az"] is None else round(state["az"]) % 360)
        line = "  ".join(f"{name}={values[name]}" for name in SHOWN)
        if line != self.line:
            print(line, flush=True)
            self.line = line


def held(command):
    """The board keeps an open or turned dome only while the server permits it."""
    return command.startswith(("OPEN", "AZ"))


def start(board, command, clock, keys):
    """Send the command once. A refusal starts nothing and leaves the dome as it was."""
    # A STOP may be repeated, so it is left to follow().
    sent = "" if command == "STOP" else command
    state = board.request(held(command))
    deadline = clock.seconds() + PERMIT_S
    while command not in ("", "RESTART"):
        if state["fault"]:
            raise SystemExit(f"controller: {state['fault']}. Nothing was moved, run close")
        if keys.take():
            raise SystemExit("Cancelled, nothing was moved")
        if not held(command) or state["permit"]:
            break
        if clock.seconds() > deadline:
            raise SystemExit("No permit to move: time is up")
        clock.wait()
        state = board.request(True)
    state = board.request(held(command), sent)
    if sent and state["reply"] != "ok":
        raise SystemExit(command + " rejected: " + state["reply"])
    return state


def ask(board, good, command, clock):
    """A poll or a STOP, which are safe to repeat. Outlive a lost reply."""
    deadline = clock.seconds() + RETRY_S
    while True:
        try:
            if not board.live:
                board.reconnect()
            return board.request(good, command)
        except (OSError, ValueError):
            if clock.seconds() > deadline:
                raise
            clock.wait()


def ended(command, state):
    """Why the dome is no longer held as asked: a fault, or a move that ended elsewhere."""
    if state["fault"]:
        return "controller: " + state["fault"]
    if state["busy"]:
        return ""
    if command.startswith("AZ") and not state["arrived"]:
        return "turn ended away from the requested azimuth"
    if command == "OPEN" and state["shutter"] != "open":
        return "shutter is not open"
    return ""


def follow(board, command, state, clock, keys, screen):
    """Hold the dome as asked until Ctrl+C. Return why it must be closed, nothing for Ctrl+C."""
    due = command == "STOP"
    while True:
        error = ended(command, state)
        if error:
            return error
        if not due:
            clock.wait()
            if keys.take():
                if command == "STOP" or not state["busy"]:
                    return ""
                # From here the dome is held as a STOP holds it.
                command, due = "STOP", True
        if due:
            state = ask(board, False, "STOP", clock)
            due = False
            print("Stopped. Ctrl+C sends the dome home and closes it", flush=True)
        else:
            state = ask(board, held(command), "", clock)
        screen.show(state)


def close(board, clock, screen):
    """CLOSE until confirmed. Return whether a latched fault had to be restarted for it."""
    closing = DomeStop(board)
    deadline = clock.seconds() + CLOSE_S
    while not closing.closed and clock.seconds() < deadline:
        closing.poll()
        if not closing.error:
            screen.show(closing.status)
        clock.wait()
    if not closing.closed:
        raise SystemExit(f"Dome not confirmed closed: {closing.error or 'time is up'}")
    print("Dome closed")
    return closing.restarted


def run(board, command, clock, keys):
    """Once a move is asked for, every way out ends with the dome confirmed closed."""
    screen = Screen()
    error = ""
    if command != "CLOSE":
        try:
            state = start(board, command, clock, keys)
            screen.show(state)
            if command in ("", "RESTART"):
                return
            error = follow(board, command, state, clock, keys, screen)
        except (OSError, ValueError) as exc:
            if command in ("", "RESTART"):
                raise
            error = f"no answer from the board: {exc!r}"
        if error:
            print(error, flush=True)
    print("Closing. Ctrl+C waits until the dome is closed", flush=True)
    if close(board, clock, screen) and command != "CLOSE":
        error = error or "controller fault, cleared by a restart"
    if error:
        raise SystemExit(error)


def main():
    parser = argparse.ArgumentParser(description="Send one command to the dome board")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("azimuth", nargs="?", type=float, help="degrees, only for az")
    parser.add_argument("--site", type=Path, default=Path("site.json"))
    args = parser.parse_args()
    if (args.command == "az") != (args.azimuth is not None):
        parser.error("give an azimuth to az and to nothing else, for example: az 120")
    command = COMMANDS[args.command]
    if args.command == "az":
        command += " " + str(args.azimuth)
    site = read_json(args.site)
    with ExitStack() as stack:
        try:
            run(lan.connect(stack, site), command, Clock(), stack.enter_context(Keys()))
        except (OSError, ValueError, KeyError) as exc:
            # Without the server the board goes home and closes by itself, unless a fault is latched.
            raise SystemExit(f"No link to the board: {exc!r}") from exc


if __name__ == "__main__":
    main()
