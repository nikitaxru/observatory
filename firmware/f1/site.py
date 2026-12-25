"""F1 operation with plate HOME, the hand panel, current-sensed shutter travel and a boot close."""

from firmware.f1.motion import ROT, SHUT, Azimuth, Drive, Guard, Heartbeat, Plates, celsius
from firmware.f1.service import DIRECTIONS
from firmware.sensors import Dwell, delta, tick_delta

KEYS = tuple(DIRECTIONS.values())
OPENING = ("open", "home_open")
# Above the six inputs MCP23017.read() carries BTS_FAULT, its captured edge and ROT_CONNECTED.
DRIVER_FLAG, DRIVER_CAPTURED, ROT_LINK = 0x40, 0x80, 0x100


class Site:
    def __init__(self, cfg, memory, problem=""):
        self.cfg, self.memory, self.problem = cfg, memory, problem
        self.drive, self.wdi, self.plates = Drive(cfg), Heartbeat(cfg), Plates(cfg)
        self.az, self.guard = Azimuth(cfg), Guard(cfg)
        if problem:
            self.fault = "config"
        else:
            self.fault = "" if cfg["bench_verified"] is True else "bench_unverified"
        self.protect = self.permit = self.docked = False
        self.last = self.server_at = None
        self.good = self.server_seen = self.lost = self.close_owed = False
        self.valid = self.inputs_ok = False
        self.cycle_on_time = self.clock_on = False
        self.vm = self.off_level = 0
        self.dry = Dwell(cfg["permit_dwell_ms"])
        # Without VIN_LOG the pendant reads B5 as held, so B5 counts only after VM settles.
        self.steady = Dwell(cfg["b5_toggle_ms"])
        self.orphan_at = self.blocked_ms = 0
        # A missing open mark may be one the flash lost: take the shutter as possibly open.
        self.left_open = memory.get("open") != 0
        self.by_hand = bool(memory.get("hand"))
        self.last_fault, self.restart = memory.text("fault"), False
        self.still, self.settled = False, None
        self.hold = self.moving = False
        self.az_check = None
        self.rot_link = Dwell(cfg["rot_ready_ms"])
        self.rot_ready = False
        self.rot_unsure, self.rot_gone = False, Dwell(cfg["debounce_ms"])
        self.shut_lost = self.home_edges = None
        self.vm_cut = False
        self.shut_tries = self.shut_rest_at = 0
        self.ntc, self.sampled, self.seeded = [None, None], [False, False], [False, False]
        self.flag_at = self.driver_flag = None
        self.pace = self.rot_pace = None
        self.slow = False
        self.inhibited = self.inhibit_seen = False
        self.key_change = 0
        self.key_candidate = self.buttons = 0
        self.b5_start = None
        self.goal = self.manual = None
        self.goal_at = self.goal_origin = self.target = 0
        self.arrived = False
        self.step_origin = self.leg_limit = self.rest_at = None
        self.searching = False
        self.warn_axis, self.warn_until = None, 0
        self.shutter = "unknown"
        self.last_plate = "invalid"
        self.plate_count = 0
        self.probe_stale = False
        self.loaded, self.low = Dwell(cfg["shutter_loaded_ms"]), Dwell(cfg["shutter_low_ms"])
        self.saw_load = self.full_stroke = False
        self.travel_ms = None
        self.furthest = self.progress_at = 0
        self.progress_edges = (0, 0)
        self.dead_current = Dwell(cfg["current_check_ms"])
        self.idle_current = Dwell(cfg["current_check_ms"])
        self.no_inputs = Dwell(cfg["inputs_lost_ms"])
        self.glitch, self.glitch_at = "", None
        self.loop_ms = 0

    def invalidate_probe(self):
        self.plates.cancel()
        self.last_plate, self.plate_count = "invalid", 0
        self.docked = False

    def reprobe(self):
        # Decisions wait for two fresh readings. Commands are still taken on the last plates.
        self.plates.cancel()
        self.plate_count = 0

    def confirmed(self):
        """Two plate readings agree since the last motion, pause or lost input."""
        return self.plate_count >= 2

    def stop(self, hard=False):
        if self.drive.axis == SHUT:
            self.shutter = "unknown"
        self.goal = self.manual = None
        self.warn_axis, self.warn_until = None, 0
        self.protect = False
        if hard:
            self.drive.cut(self.last)
        else:
            self.drive.stop()

    def drop(self):
        # A hand on the selector takes the axis over, so it also drops the close the server asked for.
        # An I²C error drops the goal only: one NACK must not leave the dome open.
        self.close_owed = False
        self.stop()

    def put_off(self, hard=False):
        # A close begun after a restart waits like one the server asked for.
        self.close_owed |= self.protect
        self.stop(hard)

    def lose_plates(self):
        # The signature left without the dome moving. A hand turns the SHUT selector with ALL STOP
        # open. With VM on all along the plates lost contact: the close waits for them.
        if self.vm_cut:
            self.drop()
            self.shut_lost = "hand"
        elif self.shut_lost in (None, "current"):
            if not self.shut_lost:
                self.put_off()
            self.shut_lost = "away"
        self.shutter = "unknown"

    def regain_plates(self, now):
        # Chattering plates come and go: after the last try only the time or ALL STOP, opened as to
        # clean them, ends the rest.
        if self.shut_lost not in ("current", "tries"):
            self.shut_lost = None
        elif self.vm_cut or now - self.shut_rest_at >= self.cfg["shutter_retry_ms"]:
            self.shut_lost, self.shut_tries = None, 0

    def rest_shutter(self, now, reason, hard=False):
        # The plates answer the probe but do not carry the motor.
        self.shut_lost, self.shut_rest_at = reason, now
        self.put_off(hard)

    def closed(self):
        return self.confirmed() and self.last_plate == "closed"

    def fail(self, error, hard=False):
        if not self.fault:
            # Kept over a restart, so the server sees why the controller stopped.
            self.memory.set_text("fault", error)
        self.stop(hard)
        self.fault = error
        self.permit = False
        self.dry.update(self.last, False)
        self.invalidate_probe()
        self.shutter = "unknown"
        self.az.zero = None

    def transient(self, now, reason, hard=False):
        if not self.moving and reason in ("loop_delay", "invalid_inputs"):
            # At rest nothing was at stake, and a latched fault would refuse the close.
            self.glitch = reason
            return self.stop()
        if self.protect and reason in ("shutter_early_current_loss", "close_unconfirmed"):
            # Chattering plates end a stroke early and often. A latched fault would leave the dome
            # open, so start_axis only counts the tries.
            self.glitch = reason
            return self.put_off()
        if self.glitch_at is not None and now - self.glitch_at < self.cfg["glitch_window_ms"]:
            return self.fail(reason, hard)
        self.glitch, self.glitch_at = reason, now
        self.stop(hard)

    def new_goal(self, goal, protect=False):
        if goal in OPENING:
            # Each open writes its mark again, so a flash that failed before is tried anew.
            self.mark(True)
            self.probe_stale = True
        self.goal, self.protect = goal, protect
        self.goal_at, self.goal_origin = self.last, self.az.count
        self.step_origin = self.leg_limit = self.rest_at = None
        self.searching = False
        self.warn_axis, self.warn_until = None, 0

    def request_close(self):
        if self.fault:
            return "fault"
        if self.protect and self.goal in ("close", "verify_close"):
            return "ok"
        # An axis off the board comes first: B5 or the supply must not keep a close it drops.
        if self.shut_lost:
            return "shut_disconnected"
        if not self.docked and not self.rot_ready:
            return "rot_disconnected"
        if self.buttons & 0x10:
            return "local_stop"
        if not self.vm_ok():
            return "vm_range"
        if self.drive.axis == SHUT:
            self.shutter = "unknown"
        self.drive.stop()
        self.manual = None
        self.new_goal("close", protect=True)
        return "ok"

    def link_lost(self):
        if self.server_seen:
            self.server_seen = self.good = self.permit = False
            self.lost = True
            self.dry.update(self.last, False)

    def queue_close(self):
        answer = self.request_close()
        # B5, the supply, plates without contact or motor current and ROT_CONNECTED settling after a
        # lost expander only put the close off. An axis off the board drops it, as a selector change
        # drops a queued one.
        settling = answer == "rot_disconnected" and (
            self.rot_link.since is not None or self.rot_unsure
        )
        plates_lost = answer == "shut_disconnected" and self.shut_lost != "hand"
        self.close_owed = settling or plates_lost or answer in ("ok", "local_stop", "vm_range")
        return answer

    def secure(self):
        if not self.goal and not self.confirmed():
            # The plates are not known yet: an owed close neither clears nor starts. A running
            # goal still turns into the close.
            return
        if self.closed() and not self.goal:
            self.lost = self.close_owed = False
        if (self.lost or self.close_owed or self.buttons & 0x20) and (
            self.goal or not self.closed()
        ):
            self.request_close()

    def orphan(self, now):
        # Counted from the reboot, the last permitting frame, the last motion or B5. Only a shutter
        # this controller opened is closed, after a minute of warning. A refused close counts again.
        if self.goal or self.drive.axis is not None:
            self.orphan_at = now
        elif self.warning(now, self.cfg["boot_warn_ms"]) and self.request_close() != "ok":
            self.orphan_at = now

    def warning(self, now, extra=0):
        return (
            self.left_open
            and not self.fault
            and now - self.orphan_at >= self.cfg["boot_close_ms"] + extra
        )

    def receive(self, cmd, good):
        if self.restart:
            return "busy"
        if self.server_seen and self.last - self.server_at >= self.cfg["lease_ms"]:
            self.link_lost()
        if good:
            # Only a server that permits observing keeps a shutter this controller opened, and only
            # it takes back the close owed to a lost link. A handshake or a status read does not.
            self.orphan_at = self.last
            self.lost = False
        if self.good and not good:
            self.queue_close()
            self.permit = False
            self.dry.update(self.last, False)
        self.server_seen, self.server_at, self.good = True, self.last, good
        if cmd != "RESTART":
            return self.command(cmd)
        # A dome still coasting through the start would read as turned by hand, and a close put off
        # lives only in RAM.
        if (
            self.goal
            or self.drive.axis is not None
            or self.last < self.drive.coast_until
            or ((self.close_owed or self.lost) and not self.fault)
        ):
            return "busy"
        # Only a full start clears a latched fault, after both watchdog channels pass again.
        self.restart = True
        return "ok"

    def command(self, cmd):
        if not cmd:
            return ""
        if cmd == "STOP":
            self.lost = self.close_owed = False
            self.hold = True
            self.stop()
            return "ok"
        if self.fault:
            return "fault"
        if cmd == "CLOSE":
            return self.queue_close()
        if self.goal or self.drive.axis is not None or self.manual is not None:
            return "busy"
        if self.buttons & 0x10:
            return "local_stop"
        if cmd.startswith("AZ "):
            try:
                target = float(cmd[3:])
            except ValueError:
                return "invalid"
            if not 0 <= target < 360:
                return "invalid"
        elif cmd not in ("ACK", "HOME", "CAL", "DRIFT", "OPEN"):
            return "invalid"
        self.hold = False
        if self.by_hand:
            return "recheck"
        if cmd == "ACK":
            return "ok"
        if not self.vm_ok():
            return "vm_range"
        axis = SHUT if cmd == "OPEN" else ROT
        if self.offline(axis):
            return ("rot", "shut")[axis] + "_disconnected"
        if self.drive.hot[axis]:
            return "thermal"
        if cmd in ("HOME", "CAL", "DRIFT"):
            self.new_goal("home")
            return "ok"
        if not self.permit or self.buttons & 0x20:
            return "unsafe"
        if cmd == "OPEN":
            if self.shutter == "open":
                return "ok"
            if not self.docked or self.shutter != "closed":
                return "dock_first"
            self.new_goal("open")
        else:
            if self.az.angle() is None:
                return "unreferenced"
            if self.shutter not in ("closed", "open"):
                return "unknown_shutter"
            self.target, self.arrived = target, False
            self.new_goal("rotate")
        return "ok"

    def panel(self, now, raw, steady):
        if not steady:
            self.b5_start = None
        raw &= 0x3F
        if raw != self.key_candidate:
            self.key_candidate, self.key_change = raw, now
        if self.buttons == raw or now - self.key_change < self.cfg["debounce_ms"]:
            return
        changed = self.buttons ^ raw
        self.buttons = raw
        if changed & 0x10:
            active = bool(self.goal or self.manual is not None or self.drive.axis is not None)
            if raw & 0x10:
                # B5 is the local stop. It also cancels a pending boot close and counts anew.
                self.orphan_at = now
                self.hold = True
                self.b5_start = None if active else now
                if active:
                    self.stop()
            elif self.b5_start is not None:
                held = now - self.b5_start
                self.b5_start = None
                if held >= self.cfg["b5_toggle_ms"]:
                    if self.shutter == "closed" and self.permit and not raw & 0x20:
                        if not active:
                            self.new_goal("open" if self.docked else "home_open")
                    elif self.shutter != "closed":
                        self.queue_close()
                elif held >= self.cfg["b5_home_ms"]:
                    self.command("HOME")
        if changed & 15:
            if self.manual is not None:
                self.stop()
            elif raw & 15 and self.protect:
                return
            elif raw & 15 and (self.goal or self.drive.axis is not None):
                self.stop()
            elif raw & 15 in (1, 2, 4, 8) and not self.fault:
                key = (1, 2, 4, 8).index(raw & 15)
                axis, direction = KEYS[key]
                if axis == ROT and self.shutter != "unknown" and not raw & 0x30:
                    self.manual = (axis, direction)
                    self.new_goal("jog")
                elif axis == SHUT and self.docked and not raw & 0x10:
                    if direction < 0 and self.shutter != "closed":
                        self.new_goal("close")
                        self.manual = (axis, direction)
                    elif direction > 0 and self.command("OPEN") == "ok" and self.goal:
                        self.manual = (axis, direction)

    def vm_ok(self):
        return self.cfg["vm_min_mv"] <= self.vm <= self.cfg["vm_max_mv"]

    def sample_home(self, now, sample):
        if not self.plates.update(now, sample):
            return
        state = self.plates.state
        self.plate_count = min(2, self.plate_count + 1) if state == self.last_plate else 1
        self.last_plate = state
        if state in ("away", "invalid"):
            self.docked = False
        if not self.confirmed():
            return
        edges = (self.az.edges_a, self.az.edges_b)
        if state == "away" and (self.shut_lost or edges == self.home_edges):
            self.lose_plates()
        if state in ("home", "closed"):
            self.regain_plates(now)
            self.home_edges = edges
            if not self.docked:
                self.recheck()
                self.az.anchor()
            self.docked = True
        if state == "closed":
            self.shutter, self.shut_tries = "closed", 0
            # An open waiting for its mark must not see the mark taken back under it.
            if self.left_open and self.goal not in OPENING:
                self.mark(False)
        elif state == "home" and self.shutter == "closed":
            self.shutter = "unknown"
        self.vm_cut = False

    def mark(self, opened):
        self.left_open = opened
        self.memory.set("open", int(opened))

    def recheck(self):
        if self.by_hand:
            angle = self.az.angle()
            self.az_check = None if angle is None else round(delta(angle - self.cfg["home_az"]), 1)
            self.by_hand, self.settled = False, None
            self.memory.set("hand", 0)

    def advance_travel(self, now, currents, peak):
        axis = self.drive.axis
        elapsed = now - self.drive.started
        if self.drive.hot[axis]:
            return self.rest(now)
        if axis == ROT:
            travel = self.az.count - self.step_origin
            # A dead phase dithers the count. Progress needs fresh edges on every used phase.
            edges, seen = (self.az.edges_a, self.az.edges_b), self.progress_edges
            fresh = edges[0] != seen[0] and (edges[1] != seen[1] or self.cfg["az_mode"] == "single")
            if abs(travel) > self.furthest and fresh:
                self.furthest, self.progress_at, self.progress_edges = abs(travel), now, edges
            if self.cfg["az_mode"] == "quad" and travel * self.drive.direction < -1:
                return self.fail("az_reverse")
            if now - self.progress_at >= self.cfg["stall_ms"]:
                alive = [edge != old for edge, old in zip(edges, seen)]
                if self.cfg["az_mode"] == "quad" and alive.count(True) == 1:
                    return self.fail("az_b_silent" if alive[0] else "az_a_silent")
                return self.fail("az_no_pulses")
            drawing = currents[ROT] * self.drive.direction >= self.cfg["current_floor_ma"]
            # Hold the check duty until the sensor shows current: a stuck one never ramps blind.
            check = self.cfg["current_check_duty"]
            self.drive.target = 100 if drawing else max(check, self.drive.duty)
            if self.dead_current.update(now, self.drive.duty >= check and not drawing):
                return self.fail("current_sensor", hard=True)
            self.watch_pace(now, currents[ROT])
            if self.leg_limit is not None and abs(travel) >= self.leg_limit:
                self.drive.stop()
            return
        if elapsed >= self.cfg["shutter_timeout_ms"]:
            return self.fail("shutter_timeout")
        self.saw_load |= self.loaded.update(now, peak[SHUT] >= self.cfg["shutter_loaded_ma"])
        ended = self.low.update(now, peak[SHUT] <= self.cfg["shutter_low_ma"] and self.saw_load)
        if self.low.since is not None:
            # Plates back at full duty would put the stall current through the stopped motor.
            self.drive.duty = min(self.drive.duty, self.cfg["current_check_duty"])
        if ended:
            # The stroke ended at the first low sample, not where the dwell confirmed it.
            self.travel_ms = self.low.since - self.drive.started
            # Only a stroke from an end is timed. From part way the plates show where it ended.
            if self.full_stroke and self.travel_ms < self.cfg["shutter_min_ms"]:
                # The shutter stopped short: unknown, open is refused and a close may still run.
                # A repeat within the glitch window latches, except in a protected close.
                return self.transient(now, "shutter_early_current_loss")
            direction = self.drive.direction
            self.drive.stop()
            self.goal = "verify_open" if direction > 0 else "verify_close"
            self.manual = None
        elif not self.saw_load and elapsed > max(1500, self.cfg["shutter_min_ms"]):
            # A trial start without current: the path breaks past the plate signature. Plates that
            # lose and regain it end this rest too.
            self.rest_shutter(now, "current", hard=True)

    def watch_pace(self, now, current):
        # Two motors share the dome. With one gone the other draws about the same current but
        # turns slower. Only steady full duty is judged: the first window lets the dome speed up.
        if self.drive.duty < 100:
            self.pace = None
            return
        if self.pace is None:
            self.pace = [now, self.az.count, 0, 0, None]
        start, count, amps, volts, cycles = self.pace
        if cycles is not None:
            amps, volts, cycles = amps + abs(current), volts + self.vm, cycles + 1
        self.pace = [start, count, amps, volts, cycles]
        if now - start < self.cfg["rot_pace_ms"]:
            return
        if cycles:
            amps, volts = amps // cycles, volts // cycles
            speed = abs(self.az.count - count) * 360000 / self.cfg["ticks_per_turn"] / (now - start)
            drop = amps * self.cfg["rot_pair_mohm"] // 1000
            self.slow = (
                speed
                < self.cfg["rot_pace_share"] * self.cfg["rot_deg_s_per_v"] * (volts - drop) / 1000
            )
            self.rot_pace = dict(deg_s=round(speed, 1), current_ma=amps, vm_mv=volts)
        self.pace = [now, self.az.count, 0, 0, 0]

    def rest(self, now):
        # A close waits for its bridge to cool, off the goal timer and with a fresh warning before
        # it moves again. Other goals end: the server repeats them if needed.
        if not self.protect:
            return self.stop()
        if self.rest_at is not None:
            self.goal_at += now - self.rest_at
        self.rest_at = now
        self.drive.stop()
        self.warn_axis, self.warn_until = None, 0

    def offline(self, axis):
        return bool(self.shut_lost) if axis == SHUT else not self.rot_ready

    def start_axis(self, now, axis, direction):
        if self.offline(axis):
            return self.stop()
        if self.drive.hot[axis]:
            return self.rest(now)
        self.rest_at = None
        if axis == SHUT and direction > 0 and not self.await_mark():
            return
        if axis == SHUT and self.protect and self.shut_tries >= self.cfg["shutter_tries"]:
            self.shut_tries = 0
            return self.rest_shutter(now, "tries")
        if self.warn_axis != axis:
            self.warn_axis, self.warn_until = axis, now + self.cfg["pre_move_ms"]
        if now < self.warn_until:
            return
        # Full duty once ramped: PWM switching loss belongs to the ramps only.
        if self.drive.start(now, axis, direction, 100):
            # From the first run the heat model, not a late NTC reading, holds the bridge state.
            self.seeded[axis] = True
            self.invalidate_probe()
            self.idle_current.update(now, False)
            if axis == ROT:
                self.az.direction(direction)
                self.step_origin, self.furthest, self.progress_at = self.az.count, 0, now
                self.progress_edges = (self.az.edges_a, self.az.edges_b)
            else:
                self.shut_tries += self.protect
                self.full_stroke = self.shutter in ("open", "closed")
                self.shutter = "opening" if direction > 0 else "closing"
                self.saw_load = False
                self.loaded.update(now, False)
                self.low.update(now, False)

    def await_mark(self):
        """True once SHUT may open: its mark is in flash and the plates were read after it."""
        if not (self.left_open and self.memory.saved("open")):
            if self.memory.stalled:
                # A shutter opened without its mark would not be closed after a restart.
                self.glitch = "nvs_error"
                self.stop()
            # The mark goes to flash with both bridges off. The next cycles check the goal again.
            return False
        if self.probe_stale:
            # Plates read before or during the write may predate a selector moved meanwhile.
            self.probe_stale = False
            self.reprobe()
            return False
        return True

    def buzzer(self, now):
        elapsed = -1 if self.b5_start is None else now - self.b5_start
        return not self.fault and (
            now < self.warn_until
            or self.warning(now)
            or 0 <= elapsed < 250
            or self.cfg["b5_toggle_ms"] <= elapsed < self.cfg["b5_toggle_ms"] + 250
        )

    def plan(self, now):
        if not self.goal or not self.confirmed():
            return
        goal = self.goal
        if self.last_plate == "invalid":
            return self.fail("plate_reading")
        if goal == "verify_open":
            if not self.docked or self.last_plate != "home":
                return self.fail("open_unconfirmed")
            self.shutter = "open"
            self.stop()
        elif goal == "verify_close":
            if not self.closed():
                self.shutter = "unknown"
                return self.transient(now, "close_unconfirmed")
            self.stop()
        elif goal == "jog":
            self.start_axis(now, *self.manual)
        elif goal == "rotate":
            angle = self.az.angle()
            if angle is None:
                return self.fail("az_unreferenced")
            error = delta(self.target - angle)
            if abs(error) <= self.cfg["az_tolerance"]:
                self.arrived = True
                self.stop()
            else:
                # Full duty coasts far. Stop lead_deg short, then close in by search steps.
                leg = (abs(error) - self.cfg["lead_deg"]) * self.cfg["ticks_per_turn"] / 360
                self.leg_limit = max(round(leg), self.cfg["seek_step_ticks"])
                self.start_axis(now, ROT, 1 if error > 0 else -1)
        elif self.docked:
            if goal == "home" or goal == "close" and self.closed():
                self.stop()
            elif goal == "close":
                self.start_axis(now, SHUT, -1)
            elif self.permit and not self.buttons & 0x20 and self.closed():
                # An open needs two readings of HOME with the shutter closed, up to its start.
                self.start_axis(now, SHUT, 1)
            else:
                self.stop()
        elif goal == "open":
            self.fail("dock_lost")
        else:
            if abs(self.az.count - self.goal_origin) >= self.cfg["ticks_per_turn"]:
                return self.fail("home_not_found")
            lead = 0 if self.searching else self.approach()
            if lead:
                self.leg_limit = abs(lead)
                self.start_axis(now, ROT, 1 if lead > 0 else -1)
            else:
                # Once stepping, keep on: a count off by more than a step would turn it back.
                if not self.searching:
                    self.searching, self.goal_origin = True, self.az.count
                self.leg_limit = self.cfg["seek_step_ticks"]
                self.start_axis(now, ROT, self.cfg["seek_direction"])

    def azimuth(self):
        # After a turn by hand the count is kept for the check at HOME, but not trusted.
        return None if self.by_hand else self.az.angle()

    def approach(self):
        """Ticks to a point short of HOME in the search direction, when the azimuth is known."""
        angle = self.azimuth()
        if angle is None:
            return 0
        seek, lead = self.cfg["seek_direction"], self.cfg["lead_deg"]
        error = delta(self.cfg["home_az"] - angle)
        if 0 <= error * seek <= lead:
            return 0
        return round(delta(error - seek * lead) * self.cfg["ticks_per_turn"] / 360)

    def step(self, now, readings, raw, encoder, plate_mv, inhibited, diagnostic):
        previous = self.last
        self.last = now
        self.moving = self.drive.axis is not None
        self.vm, currents, peak, _, self.valid = readings
        self.vm_cut |= self.vm < self.cfg["vm_min_mv"]
        self.inhibited = inhibited
        if not inhibited:
            self.inhibit_seen = False
        self.az.update(now, *encoder)
        self.watch_hand(now)
        if diagnostic is not None:
            self.diagnose(now, *diagnostic)
        pause = 0 if previous is None else now - previous
        # A flash write runs with both bridges off and holds back no duty.
        self.loop_ms = max(self.loop_ms, pause - self.blocked_ms)
        self.cycle_on_time = pause - self.blocked_ms <= self.cfg["loop_limit_ms"]
        if not self.cycle_on_time:
            # The pause may have tripped the hardware watchdog. WDI must not resume a stale duty.
            self.stop(hard=True)
        if pause > self.cfg["loop_limit_ms"]:
            # WDI stood still and the watchdog may have cut: a cut seen before a new prime is no
            # fault. Nobody watched the plates either: they are read anew before any decision.
            self.wdi.step(now, False)
            self.reprobe()
        if self.guard.phase is not None and not (
            pause <= self.cfg["loop_limit_ms"] and raw is not None and self.vm_ok()
        ):
            # A pause, a lost expander or a missing supply spoils the WD levels: start over.
            self.guard.begin(now, 0)
        if raw is not None:
            self.watch_driver(now, raw, currents)
            self.watch_rotation(now, raw)
        self.guard.step(now, inhibited)
        if self.guard.fault and not self.fault:
            self.fail(self.guard.fault)
        if not self.fault:
            self.supervise(now, raw)
        if raw is None:
            # BTS_FAULT, ROT_CONNECTED, the pendant and the SHUT selector are unknown: EN drops,
            # also in the soft stop after a fault. HOME and ROT_CONNECTED wait for fresh readings.
            self.invalidate_probe()
            self.rot_link.update(now, False)
            self.rot_gone.update(now, False)
            if self.drive.axis is not None:
                self.stop(hard=True)
        self.inputs_ok = raw is not None
        if self.server_seen and now - self.server_at >= self.cfg["lease_ms"]:
            self.link_lost()
        steady = self.steady.update(now, self.vm_ok())
        if raw is not None:
            self.panel(now, raw, steady)
        self.permit = self.dry.update(
            now,
            not self.fault
            and self.good
            and self.server_seen
            and not self.protect
            and not self.buttons & 0x20,
        )
        if not self.fault:
            self.secure()
            self.orphan(now)
            self.revisit(now)
            self.expire_goal(now)
        self.drive.warm(now, currents)
        axis = self.drive.axis
        if axis is not None:
            if not self.fault and not self.drive.stopping:
                self.advance_travel(now, currents, peak)
            allowed = self.valid and self.wdi.ready(now) and not self.inhibited
            self.drive.step(now, currents, peak, self.vm, allowed)
            closing = axis == SHUT and self.drive.direction < 0 and self.protect
            if self.drive.error == "overcurrent" and closing and not self.saw_load:
                # Plates back before the motor drew any current put the stall current through it. A
                # short does the same, so a repeat latches.
                self.drive.error = ""
                self.put_off(hard=True)
                self.transient(now, "overcurrent", hard=True)
            elif self.drive.error and not self.fault:
                self.fail(self.drive.error)
        elif not self.fault and self.inputs_ok:
            self.idle(now, currents, peak, plate_mv)
        level = self.guard.level()
        self.clock_on, self.off_level = self.cycle_on_time and level is None, level or 0
        return self.drive.outputs()

    def watch_hand(self, now):
        # Judged by the shift from where the drive left the dome: a last slow tick of the coast,
        # a gust or a phase on its threshold is not a hand.
        if self.drive.axis is not None or now < self.drive.coast_until:
            self.still, self.settled = False, None
            return
        self.still = now - self.az.last_edge >= self.cfg["coast_ms"]
        if self.settled is None:
            self.settled = self.az.previous if self.still else None
        elif not self.by_hand and abs(tick_delta(self.az.previous, self.settled)) * 360 > (
            self.cfg["az_tolerance"] * self.cfg["ticks_per_turn"]
        ):
            self.by_hand = True
            self.memory.set("hand", 1)

    def diagnose(self, now, channel, mv):
        if channel >= 2:
            return self.guard.sample(now, channel - 2, mv)
        self.ntc[channel] = celsius(mv, self.cfg)
        self.sampled[channel] = True
        if not self.seeded[channel] and self.ntc[channel] is not None:
            # The first valid reading replaces the restart guess. Until then the bridge stays hot.
            self.seeded[channel] = True
            self.drive.seed(channel, self.ntc[channel])

    def watch_driver(self, now, raw, currents):
        if raw & DRIVER_CAPTURED:
            # The capture marks the rise, so each event keeps the current and VM it began with.
            self.driver_flag = dict(at_ms=now, current_ma=currents, vm_mv=self.vm)
        if not raw & DRIVER_FLAG:
            self.flag_at = None
        elif self.flag_at is None:
            self.flag_at = now
        elif now - self.flag_at >= self.cfg["driver_confirm_ms"]:
            axis = self.drive.axis
            # IS also follows the load, so the flag means a self-shutdown only once ACS712 agrees.
            if (
                axis is not None
                and abs(currents[axis]) < self.cfg["current_floor_ma"]
                and not self.fault
            ):
                self.fail("driver_shutdown", hard=True)

    def watch_rotation(self, now, raw):
        # ROT_CONNECTED means something only with INH=0 after a full stop.
        if not self.still:
            return
        linked = raw & ROT_LINK
        gone = self.rot_gone.update(now, not linked)
        if linked:
            self.rot_unsure = False
        elif self.rot_ready or self.rot_link.since is not None:
            # Motion ends at the first sample. One noisy sample is not yet a hand on the selector.
            self.stop()
            self.rot_unsure = True
        elif self.rot_unsure and gone:
            self.rot_unsure = False
            self.drop()
        self.rot_ready = self.rot_link.update(now, linked)

    def revisit(self, now):
        if self.goal or self.drive.axis is not None or now < self.drive.coast_until:
            return
        if self.guard.phase is not None:
            return
        if self.by_hand and self.still and self.rot_ready and self.vm_ok():
            if not self.buttons & 0x10 and not self.hold:
                # Before any server command: find HOME, compare the count and read the plates.
                self.new_goal("home")
        elif now - self.guard.passed_at >= self.cfg["wd_test_every_ms"]:
            self.guard.begin(now, 2)

    def expire_goal(self, now):
        if not self.goal:
            return
        limit = "rotate_timeout_ms" if self.goal in ("rotate", "jog") else "seek_timeout_ms"
        if now - self.goal_at <= self.cfg[limit]:
            return
        # Neither a stuck pendant key nor a slow turn may latch a fault that would refuse the close.
        if self.goal in ("jog", "rotate"):
            self.glitch = "goal_timeout"
            self.stop()
        else:
            self.fail("goal_timeout")

    def supervise(self, now, raw):
        lost = self.no_inputs.update(now, raw is None)
        if not self.valid:
            self.fail("current_sensor", hard=True)
        elif not self.vm_ok():
            # ALL STOP or the supply. Motion stops at once and queued goals drop; rest latches nothing.
            if self.drive.axis is not None:
                self.transient(now, "vm_range", hard=True)
            else:
                self.stop()
        elif not self.cycle_on_time:
            self.transient(now, "loop_delay")
        elif self.inhibited and self.wdi.ready(now) and not self.inhibit_seen:
            # The watchdog dropped the bridges under a live heartbeat. Cut, never resume the goal.
            self.inhibit_seen = True
            self.transient(now, "bridge_inhibit", hard=True)
        elif lost:
            self.fail("invalid_inputs")
        elif raw is None and self.inputs_ok:
            # Without the expander BTS_FAULT, ROT_CONNECTED and the pendant are unknown: EN drops.
            self.transient(now, "invalid_inputs", hard=True)

    def idle(self, now, currents, peak, plate_mv):
        if now < self.drive.coast_until or now - self.az.last_edge < self.cfg["coast_ms"]:
            # Also after a pause: a dome that moved is rechecked when it docks again.
            self.invalidate_probe()
            return
        self.az.direction(0)
        if self.idle_current.update(now, max(map(abs, currents)) > self.cfg["current_idle_ma"]):
            return self.fail("current_sensor")
        quiet = peak[ROT] < self.cfg["coast_ma"][ROT] and peak[SHUT] < self.cfg["coast_ma"][SHUT]
        # Without VM the output diodes clamp the probe, so the plates are read only with VM.
        if quiet and self.vm_ok():
            self.sample_home(now, plate_mv)
            if self.wdi.ready(now) and not self.inhibited and self.guard.phase is None:
                self.plan(now)
        else:
            self.invalidate_probe()

    def notes(self):
        notes = []
        for axis, name in enumerate(("rot", "shut")):
            reading = self.ntc[axis]
            model = self.cfg["ambient_c"] + self.drive.tab[axis]
            if self.sampled[axis] and reading is None:
                notes.append("ntc_" + name)
            elif reading is not None and reading > model + self.cfg["ntc_tolerance_k"]:
                notes.append("heat_" + name)
        if self.slow:
            notes.append("rot_slow")
        return notes

    def snapshot(self):
        busy = (
            self.goal is not None
            or self.drive.axis is not None
            or (self.last or 0) < self.drive.coast_until
        )
        if self.fault:
            mode = "fault"
        elif self.drive.axis == ROT:
            mode = "rotate"
        elif self.drive.axis == SHUT:
            mode = "travel"
        elif busy:
            mode = "settle"
        else:
            mode = "idle"
        if not self.rot_ready or self.shut_lost:
            panel = "disconnected"
        else:
            panel = "recheck" if self.by_hand else "confirmed"
        # As a commit confirmed it: a mark waiting for its write or a failed commit is not shown.
        mark = self.memory.get("open")
        return dict(
            mode=mode,
            self_test="ok" if self.inputs_ok and self.valid else "pending",
            fault=self.fault,
            last_fault=self.last_fault,
            config=self.problem,
            nvs_error=self.memory.error,
            open_mark="unknown" if mark is None else "set" if mark else "clear",
            shutter=self.shutter,
            shutter_travel_ms=self.travel_ms,
            shutter_confirmed=self.closed() and not busy,
            az=self.azimuth(),
            arrived=self.arrived,
            home=self.docked and self.confirmed(),
            protect=self.protect,
            permit=self.permit,
            busy=busy,
            glitch=self.glitch,
            loop_ms=self.loop_ms,
            watchdog=self.guard.fault or ("ok" if self.guard.phase is None else "testing"),
            panel=dict(state=panel, rot=self.rot_ready, shut=not self.shut_lost),
            edges=(self.az.edges_a, self.az.edges_b),
            driver_flag=self.driver_flag,
            rot_pace=self.rot_pace,
            pause="thermal" if any(self.drive.hot) else "",
            tj_c=[round(tj) for tj in self.drive.tj],
            ntc_c=[None if reading is None else round(reading) for reading in self.ntc],
            notes=self.notes(),
            resume_ms=self.drive.resume_ms(),
            vm_mv=self.vm,
            position=dict(
                available=self.azimuth() is not None,
                source="plates",
                review=self.by_hand,
                correction_deg=self.az_check,
                checks=0,
            ),
        )
