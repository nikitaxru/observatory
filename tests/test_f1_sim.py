import os
import random
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from firmware.f1 import app
from firmware.f1.motion import ROT, SHUT
from firmware.sensors import delta
from sim.f1 import Dome, night

PHASES = ("opening", "slewing", "tracking", "homing", "closing")


def opened(**figures):
    dome = Dome(**figures)
    dome.start()
    dome.run(1500)
    assert dome.command("OPEN") == "ok"
    dome.until(lambda: dome.site.shutter == "open" and not dome.site.goal, 30000)
    return dome


def slewing(target=150, **figures):
    dome = opened(**figures)
    assert dome.command(f"AZ {target}") == "ok"
    dome.until(lambda: dome.site.drive.axis == ROT and dome.site.drive.duty >= 30, 5000)
    return dome


def staged(phase, **figures):
    if phase == "opening":
        dome = Dome(**figures)
        dome.start()
        dome.run(1500)
        dome.command("OPEN")
        dome.until(lambda: dome.plant.shutter > 0.3, 20000)
    elif phase == "closing":
        dome = opened(**figures)
        dome.command("CLOSE")
        dome.until(lambda: dome.plant.shutter < 0.7, 20000)
    else:
        dome = slewing(**figures)
        if phase != "slewing":
            dome.until(lambda: not dome.site.goal, 60000)
        if phase == "homing":
            dome.command("HOME")
            dome.run(2000)
    return dome


def buzzing(dome):
    return dome.plant.expander.outputs() & 0x20


def lose_link(dome, kind):
    if kind == "silence":
        dome.server.online = False
    elif kind == "cable":
        dome.plant.wiz.link = False
    else:
        dome.server.online = False
        dome.plant.wiz.hang_up(0)


class NightTests(unittest.TestCase):
    def test_full_night_closes_at_home_with_soft_stops_only(self):
        dome = Dome()
        night(dome)
        dome.run(2000)
        plant = dome.plant
        self.assertEqual((plant.shutter, plant.at_home(), dome.site.fault), (0, True, ""))
        self.assertTrue(dome.server.status["shutter_confirmed"])
        self.assertLess(max(peak for _, _, peak, _ in plant.regen), 12.5)
        self.assertEqual(dome.server.sessions, 1)

    def test_link_loss_in_every_phase_ends_closed_at_home(self):
        kinds = ("silence", "cable", "hang_up", "silence", "cable")
        for phase, kind in zip(PHASES, kinds):
            with self.subTest(phase=phase, kind=kind):
                dome = staged(phase)
                lose_link(dome, kind)
                dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 120000)
                self.assertEqual((dome.plant.shutter, dome.plant.at_home()), (0, True))
                dome.server.online = dome.plant.wiz.link = True
                dome.run(3000)
                self.assertEqual(dome.server.status["fault"], "")
                self.assertTrue(dome.server.status["shutter_confirmed"])

    def test_reboot_without_the_server_warns_then_closes_in_every_phase(self):
        for phase in PHASES:
            with self.subTest(phase=phase):
                dome = staged(phase, config=dict(boot_close_ms=60000, boot_warn_ms=10000))
                dome.server.online = False
                dome.reset()
                dome.run(59000)
                self.assertFalse(buzzing(dome) or dome.site.goal)
                dome.until(lambda: buzzing(dome), 5000)
                dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 240000)
                plant = dome.plant
                self.assertEqual((plant.shutter, plant.at_home(), dome.site.fault), (0, True, ""))
                self.assertEqual(plant.flash.stored["open"], 0)

    def test_reboot_with_the_shutter_open_sounds_a_minute_before_closing(self):
        dome = staged("tracking", config=dict(boot_close_ms=60000))
        dome.server.online = False
        dome.reset()
        dome.until(lambda: buzzing(dome), 65000)
        warned = dome.plant.us
        dome.until(lambda: any(dome.plant.speed), 70000)
        self.assertAlmostEqual((dome.plant.us - warned) / 1e6, 60.3, delta=0.2)
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 240000)
        self.assertEqual((dome.plant.shutter, dome.plant.at_home()), (0, True))

    def test_interrupted_reboot_close_still_ends_closed(self):
        for interrupt in ("b5", "server"):
            with self.subTest(interrupt=interrupt):
                dome = staged("tracking", config=dict(boot_close_ms=60000, boot_warn_ms=10000))
                dome.server.online = False
                dome.reset()
                dome.until(
                    lambda: (
                        dome.site is not None
                        and dome.site.goal == "close"
                        and any(dome.plant.speed)
                    ),
                    90000,
                )
                if interrupt == "b5":
                    dome.plant.held.add("b5")
                    dome.run(200)
                    dome.plant.held.discard("b5")
                else:
                    dome.server.online = True
                    self.assertEqual(dome.command("STOP"), "ok")
                    dome.server.online = False
                dome.until(lambda: not dome.site.goal, 5000)
                self.assertGreater(dome.plant.shutter, 0)
                dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 240000)
                self.assertEqual((dome.plant.shutter, dome.plant.at_home()), (0, True))

    def test_reboot_with_the_shutter_closed_and_no_server_moves_nothing(self):
        dome = Dome(config=dict(boot_close_ms=60000, boot_warn_ms=10000))
        night(dome)
        dome.server.online = False
        dome.reset()
        with self.assertRaises(AssertionError):
            dome.until(lambda: any(dome.plant.speed) or buzzing(dome), 200000)
        self.assertEqual((dome.plant.shutter, dome.plant.at_home()), (0, True))
        self.assertTrue(dome.plant.expander.outputs() & 0x10)

    def test_server_commands_count_at_once_after_a_reboot(self):
        dome = staged("tracking")
        dome.reset()
        dome.start()
        self.assertEqual(dome.command("CLOSE"), "ok")
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 240000)
        dome.run(2000)
        status = dome.server.status
        self.assertEqual((dome.plant.shutter, dome.plant.at_home()), (0, True))
        self.assertEqual((status["shutter_confirmed"], status["fault"]), (True, ""))

    def test_one_server_answer_after_a_reboot_puts_the_link_policy_back(self):
        dome = staged("opening", config=dict(boot_close_ms=60000))
        dome.reset()
        dome.run(3000)
        self.assertGreater(dome.server.heard, dome.booted_at)
        dome.server.online = False
        dome.until(lambda: dome.site.goal == "close", 5000)
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 120000)
        self.assertEqual((dome.plant.shutter, dome.site.fault), (0, ""))


class WatchdogTests(unittest.TestCase):
    def test_watchdog_at_the_contract_bounds_passes_the_check_on_slow_cycles(self):
        for trip in (200, 450):
            with self.subTest(trip=trip):
                dome = Dome(wdi_trip_ms=trip, gc_ms=5)
                dome.start()
                self.assertEqual(dome.site.fault, "")

    def test_frozen_firmware_is_cut_by_the_watchdog_then_reboots_disarmed(self):
        for axis, trip in ((ROT, 200), (SHUT, 200), (ROT, 450), (SHUT, 450)):
            with self.subTest(axis=axis, trip=trip):
                dome = staged("slewing" if axis == ROT else "opening", wdi_trip_ms=trip)
                dome.freeze(3000)
                dome.run(trip - 15)
                self.assertTrue(dome.plant.hct)
                dome.run(20)
                self.assertFalse(dome.plant.hct)
                self.assertEqual(dome.plant.amps, [0, 0])
                dome.plant.held.add(("cw", "open")[axis])
                dome.run(300)
                self.assertEqual(dome.plant.amps, [0, 0])
                dome.plant.held.clear()
                dome.until(lambda: dome.plant.hct, 5000)
                self.assertIn("ESP32 WDT reset", dome.timeline())
                dome.run(3000)
                self.assertEqual((dome.plant.speed, dome.site.goal), ([0, 0], None))

    def test_watchdog_inhibit_cuts_and_waits_for_a_new_command(self):
        dome = slewing()
        dome.plant.faults["watchdog"] = True
        dome.run(20)
        site = dome.site
        self.assertEqual((site.glitch, site.goal, site.drive.axis), ("bridge_inhibit", None, None))
        dome.plant.faults["watchdog"] = False
        dome.run(3000)
        self.assertEqual((dome.plant.speed[ROT], site.goal, site.fault), (0, None, ""))
        self.assertEqual(dome.command("AZ 150"), "ok")
        dome.until(lambda: not dome.site.goal, 90000)
        self.assertLess(abs(delta(dome.plant.az - 150)), 3)

    def test_reset_mid_motion_floats_the_bridge_and_boots_without_resuming(self):
        dome = slewing()
        dome.reset()
        dome.run(100)
        self.assertEqual(dome.plant.amps, [0, 0])
        self.assertGreater(dome.plant.regen[-1][2], 12.2)
        dome.run(3000)
        self.assertIsNotNone(dome.site)
        self.assertEqual((dome.site.goal, dome.plant.speed, dome.plant.shutter), (None, [0, 0], 1))

    def test_brownout_resets_expander_and_boots_without_resuming(self):
        dome = slewing()
        dome.plant.expander.registers[0x15] = 0x3F
        dome.brownout(500)
        self.assertEqual(dome.plant.expander.outputs(), 0)
        dome.run(3000)
        self.assertEqual((dome.site.goal, dome.plant.speed), (None, [0, 0]))

    def test_shorted_switch_of_the_first_channel_to_drop_fails_the_check(self):
        for switch, fault in ((None, ""), (0, "watchdog_switch1")):
            with self.subTest(switch=switch):
                dome = Dome(wdi_trip_ms=300, wd_skew_ms=80)
                dome.plant.faults["wd_switch"] = switch
                dome.until(
                    lambda: (
                        dome.site is not None and (dome.site.fault or dome.site.guard.phase is None)
                    ),
                    5000,
                )
                self.assertEqual(dome.site.fault, fault)

    def test_one_watchdog_channel_stuck_at_boot_forbids_motion(self):
        dome = Dome()
        dome.plant.faults["wd_stuck"] = 1
        dome.until(lambda: dome.site is not None and dome.site.fault, 5000)
        dome.run(2000)
        self.assertEqual(dome.server.status["fault"], "watchdog_wd2")
        self.assertEqual(dome.server.status["watchdog"], "watchdog_wd2")
        self.assertEqual(dome.command("CLOSE"), "fault")
        self.assertFalse(dome.plant.hct or dome.plant.expander.outputs() & 0x10)

    def test_gc_pause_cuts_before_wdi_resumes_and_disarms_only_on_repetition(self):
        for pause in (300, 500):
            with self.subTest(pause=pause):
                dome = slewing()
                dome.plant.pause_ms = pause
                dome.until(lambda: dome.site.glitch, 1000)
                self.assertEqual(dome.site.glitch, "loop_delay")
                self.assertEqual((dome.plant.amps[ROT], dome.site.fault), (0, ""))
                dome.until(lambda: dome.plant.hct, 1000)
                dome.plant.pause_ms = 100
                dome.until(lambda: dome.site.fault, 1000)
                self.assertEqual(dome.site.fault, "loop_delay")

    def test_pendant_key_stops_a_goal_and_jogs_through_the_firmware(self):
        dome = slewing()
        dome.plant.held.add("ccw")
        dome.run(1500)
        self.assertIsNone(dome.site.goal)
        self.assertEqual(dome.plant.speed[ROT], 0)
        dome.plant.held.discard("ccw")
        dome.plant.held.add("cw")
        dome.run(1000)
        self.assertEqual(dome.command("AZ 10"), "busy")
        self.assertGreater(dome.plant.speed[ROT], 0)


class SensorTests(unittest.TestCase):
    def test_stalled_rotation_stops_softly(self):
        dome = slewing()
        dome.plant.faults["jam"] = True
        dome.until(lambda: dome.site.fault, 5000)
        self.assertEqual(dome.site.fault, "az_no_pulses")
        dome.run(1000)
        self.assertLess(dome.plant.regen[-1][2], 12.5)

    def test_one_open_rotation_motor_warns_and_still_reaches_the_target(self):
        for open_motor, notes in ((False, []), (True, ["rot_slow"])):
            with self.subTest(open_motor=open_motor):
                dome = slewing()
                dome.plant.faults["open_motor"] = open_motor
                dome.until(lambda: not dome.site.goal, 90000)
                dome.run(1000)
                self.assertEqual((dome.site.fault, dome.server.status["notes"]), ("", notes))
                self.assertIsNotNone(dome.server.status["rot_pace"])
                self.assertLess(abs(delta(dome.plant.az - 150)), 3)

    def test_az_sensor_faults_stop_within_the_stall_window(self):
        for fault, reason in (
            ("dead_a", "az_a_silent"),
            ("dead_b", "az_b_silent"),
            ("cable", "az_no_pulses"),
        ):
            with self.subTest(fault=fault):
                dome = opened()
                self.assertEqual(dome.command("AZ 150"), "ok")
                dome.plant.faults[fault] = True
                dome.until(lambda: dome.site.fault, 5000)
                self.assertEqual(dome.site.fault, reason)
                self.assertLessEqual(dome.site.last - dome.site.drive.started, 2005)

    def test_single_phase_azimuth_ignores_phase_b_and_stops_without_a(self):
        single = dict(az_mode="single", ticks_per_turn=360, seek_step_ticks=2)
        for fault, expected in (("dead_b", ""), ("dead_a", "az_no_pulses")):
            with self.subTest(fault=fault):
                dome = slewing(config=single)
                dome.plant.faults[fault] = True
                dome.until(lambda: dome.site.fault or not dome.site.goal, 60000)
                self.assertEqual(dome.site.fault, expected)
                if not expected:
                    self.assertLess(abs(delta(dome.plant.az - 150)), 2)

    def test_slipping_wheel_is_reanchored_by_the_plates(self):
        dome = opened()
        dome.plant.faults["slip"] = 0.1
        dome.command("AZ 150")
        dome.until(lambda: not dome.site.goal, 60000)
        self.assertGreater(dome.plant.az, 160)
        dome.command("HOME")
        dome.until(lambda: dome.site.docked and not dome.site.goal, 120000)
        self.assertTrue(dome.plant.at_home())
        self.assertEqual(dome.site.az.angle(), 0)

    def test_home_search_steps_on_past_a_count_that_runs_ahead(self):
        dome = opened()
        dome.plant.faults["slip"] = 0.1
        dome.command("AZ 210")
        dome.until(lambda: not dome.site.goal, 60000)
        self.assertLess(dome.plant.az, 200)
        dome.plant.faults["slip"] = 0.0
        dome.command("HOME")
        dome.until(lambda: dome.site.docked and not dome.site.goal, 120000)
        self.assertEqual((dome.plant.at_home(), dome.site.fault), (True, ""))

    def test_wrong_plate_reading_at_home_is_a_fault(self):
        dome = Dome()
        dome.plant.plate_span = 800
        dome.start()
        dome.run(1500)
        self.assertEqual(dome.command("OPEN"), "dock_first")
        dome.command("HOME")
        dome.until(lambda: dome.site.fault, 3000)
        self.assertEqual(dome.site.fault, "plate_reading")

    def test_plate_leakage_at_the_bound_still_opens_and_closes(self):
        for leak in (-50, 50):
            with self.subTest(leak=leak):
                dome = Dome()
                dome.plant.leak_ua = leak
                dome.start()
                dome.run(1500)
                self.assertEqual(dome.command("OPEN"), "ok")
                dome.until(lambda: dome.site.shutter == "open" and not dome.site.goal, 30000)
                self.assertEqual(dome.command("CLOSE"), "ok")
                dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 30000)

    def test_current_sensor_faults_cut_hard_and_report(self):
        for fault, value in (("stuck", True), ("sign", -1)):
            with self.subTest(fault=fault):
                dome = slewing()
                dome.plant.sensor[ROT][fault] = value
                dome.until(lambda: dome.site.fault, 2000)
                self.assertEqual(dome.site.fault, "current_sensor")
                dome.run(2000)
                self.assertEqual(dome.server.status["fault"], "current_sensor")
        dome = Dome()
        dome.plant.sensor[SHUT]["offset_a"] = 1.5
        dome.start()
        dome.until(lambda: dome.site.fault, 2000)
        self.assertEqual(dome.site.fault, "current_sensor")


class InputTests(unittest.TestCase):
    def test_close_contact_waits_for_b5_release(self):
        dome = opened()
        dome.plant.held.update(("b5", "contact"))
        dome.run(2000)
        self.assertEqual(dome.plant.shutter, 1)
        dome.plant.held.discard("b5")
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 30000)
        self.assertEqual(dome.plant.shutter, 0)

    def test_expander_nack_stops_once_then_latches_in_a_storm(self):
        dome = slewing()
        dome.plant.expander.nack_reads = 1
        dome.run(100)
        self.assertEqual((dome.site.glitch, dome.site.fault), ("invalid_inputs", ""))
        dome.until(lambda: dome.plant.speed[ROT] == 0, 3000)
        dome.plant.expander.nack_reads = 1000
        dome.run(2000)
        self.assertEqual(dome.site.fault, "invalid_inputs")
        self.assertEqual(dome.plant.expander.outputs(), 0)

    def test_write_nack_in_the_main_loop_does_not_escape(self):
        dome = Dome()
        dome.start()
        dome.plant.expander.nack_writes = 1
        dome.run(100)
        self.assertEqual((dome.site.glitch, dome.site.fault), ("invalid_inputs", ""))

    def test_w5500_is_reset_at_boot_then_recovered_softly_before_rstn(self):
        dome = Dome()
        dome.run(500)
        wiz = dome.plant.wiz
        self.assertEqual((wiz.resets, dome.server.sessions), (1, 1))
        wiz.common[0x39] = 0
        dome.run(3000)
        self.assertEqual((wiz.resets, dome.server.sessions), (1, 2))
        wiz.hung = True
        dome.run(3000)
        self.assertEqual((wiz.resets, dome.server.sessions), (2, 3))

    def test_audiostar_bytes_pass_through_socket_one(self):
        dome = Dome()
        dome.run(500)
        wiz = dome.plant.wiz
        self.assertTrue(wiz.connect(1))
        wiz.send(1, b":GR#")
        dome.run(200)
        self.assertEqual(wiz.sockets[1]["out"], b"12:34:56#")


class PanelTests(unittest.TestCase):
    def test_dome_turned_by_hand_mid_night_is_rechecked_before_the_server_moves_it(self):
        dome = opened()
        self.assertEqual(dome.command("AZ 150"), "ok")
        dome.until(lambda: not dome.site.goal, 90000)
        dome.switch(ROT, "manual")
        dome.run(1500)
        self.assertEqual(dome.server.status["panel"]["state"], "disconnected")
        self.assertEqual(dome.command("AZ 200"), "rot_disconnected")
        dome.plant.reverse[ROT] = 1
        dome.run(8000)
        dome.plant.reverse[ROT] = 0
        self.assertTrue(dome.site.by_hand)
        self.assertEqual(dome.plant.flash.stored["hand"], 1)
        dome.switch(ROT, "board")
        self.assertIn(dome.command("AZ 200"), ("recheck", "busy"))
        dome.until(lambda: not dome.site.by_hand and not dome.site.goal, 120000)
        dome.run(2000)
        status = dome.server.status
        self.assertTrue(dome.plant.at_home())
        self.assertEqual(status["panel"]["state"], "confirmed")
        self.assertLess(abs(status["position"]["correction_deg"]), 3)
        self.assertEqual(dome.command("AZ 200"), "ok")
        dome.until(lambda: not dome.site.goal, 90000)
        self.assertLess(abs(delta(dome.plant.az - 200)), 3)

    def test_shutter_selector_on_hand_at_home_refuses_the_close_until_it_returns(self):
        dome = opened()
        dome.switch(SHUT, "manual")
        dome.run(1500)
        self.assertEqual(dome.server.status["panel"]["shut"], False)
        self.assertEqual(dome.command("CLOSE"), "shut_disconnected")
        dome.switch(SHUT, "board")
        dome.until(lambda: dome.command("CLOSE") == "ok", 5000)
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 30000)
        self.assertEqual(dome.plant.shutter, 0)

    def test_open_ntc_is_reported_and_its_bridge_waits_out_the_restart_guess(self):
        dome = Dome()
        dome.plant.ntc[ROT]["fault"] = "open"
        dome.until(lambda: dome.site is not None and all(dome.site.sampled), 5000)
        self.assertEqual(dome.site.drive.hot, [True, False])
        dome.run(1500)
        self.assertEqual(dome.command("HOME"), "thermal")
        status = dome.server.status
        self.assertEqual((status["notes"], status["ntc_c"][ROT]), (["ntc_rot"], None))
        dome.until(lambda: not dome.site.drive.hot[ROT], 10000)
        self.assertEqual(dome.command("HOME"), "ok")

    def test_driver_that_switches_itself_off_stops_with_its_own_reason(self):
        dome = slewing()
        dome.plant.faults["driver"] = ROT
        dome.until(lambda: dome.site.fault, 1000)
        dome.run(2000)
        status = dome.server.status
        self.assertEqual(status["fault"], "driver_shutdown")
        self.assertLess(abs(status["driver_flag"]["current_ma"][ROT]), 1000)


class HeatTests(unittest.TestCase):
    def test_stiff_dome_rests_the_rotation_bridge_under_its_limit(self):
        dome = opened(rot_friction_a=13.0)
        rests = 0
        while abs(delta(dome.plant.az - 150)) >= 3:
            self.assertEqual(dome.command("AZ 150"), "ok")
            dome.until(lambda: not dome.site.goal, 90000)
            if dome.site.drive.hot[ROT]:
                rests += 1
                self.assertGreater(dome.site.snapshot()["resume_ms"], 0)
                dome.until(lambda: not dome.site.drive.hot[ROT], 30000)
        self.assertGreater(rests, 0)
        self.assertEqual(dome.site.fault, "")

    def test_server_close_after_a_reset_lets_a_hot_bridge_cool_first(self):
        dome = opened(rot_friction_a=13.0, config=dict(seek_step_ticks=170))
        self.assertEqual(dome.command("AZ 150"), "ok")
        dome.until(lambda: dome.site.drive.hot[ROT], 90000)
        dome.until(lambda: dome.site.drive.axis is None, 5000)
        dome.reset()
        dome.until(lambda: dome.site is not None and dome.site.ready, 5000)
        self.assertEqual(dome.command("CLOSE"), "ok")
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 240000)
        self.assertEqual((dome.plant.shutter, dome.plant.at_home()), (0, True))


class SupplyTests(unittest.TestCase):
    def test_overcurrent_cut_can_latch_the_supply_and_kill_the_controller(self):
        dome = slewing()
        dome.until(lambda: dome.site.drive.duty == 100, 5000)
        dome.run(1000)
        dome.plant.faults["jam"] = True
        dome.run(500)
        self.assertIn("PSU OVP latched", dome.timeline())
        self.assertFalse(dome.plant.psu)
        dome.run(5000)
        self.assertIsNone(dome.site)
        self.assertEqual(dome.plant.shutter, 1)


class EntryTests(unittest.TestCase):
    def test_run_returns_outputs_to_safe_when_the_loop_raises(self):
        dome = Dome()
        plant = dome.plant

        def collect():
            plant.advance(1000)
            if plant.us > 2e6:
                raise KeyboardInterrupt

        modules = dict(
            machine=plant.machine(),
            micropython=SimpleNamespace(kbd_intr=lambda _: None),
            f1cfg=SimpleNamespace(config=dome.config),
            esp32=SimpleNamespace(NVS=lambda _: plant.flash),
            gc=SimpleNamespace(collect=collect),
            select=SimpleNamespace(),
        )
        with patch.dict(sys.modules, modules), patch.object(app, "time", plant.clock):
            with self.assertRaises(KeyboardInterrupt), redirect_stdout(StringIO()):
                app.run("site")
        self.assertEqual([plant.level(n) for n in (47, 15, 48, 38)], [0, 0, 0, 0])


class SoakTests(unittest.TestCase):
    def test_random_commands_and_faults_keep_every_invariant(self):
        minutes = float(os.environ.get("F1_SOAK_MINUTES", "6"))
        rng = random.Random(int(os.environ.get("F1_SOAK_SEED", "1")))
        dome = Dome()
        plant = dome.plant
        commands = ("HOME", "HOME", "CLOSE", "STOP", "AZ 40", "AZ 200", "AZ 320")
        upsets = (
            lambda on: setattr(plant, "all_stop", on),
            lambda on: dome.switch(ROT, "manual" if on else "board"),
            lambda on: dome.switch(SHUT, "manual" if on else "board"),
            lambda on: plant.reverse.__setitem__(ROT, rng.choice((-1, 1)) * on),
            lambda on: plant.faults.update(driver=rng.choice((ROT, SHUT)) if on else None),
            lambda on: plant.ntc[ROT].update(fault="open" if on else ""),
            lambda on: plant.held.symmetric_difference_update({"b5"}),
            lambda on: plant.held.symmetric_difference_update({"contact"}),
            lambda on: setattr(dome.server, "online", not on),
            lambda on: setattr(plant.wiz, "link", not on),
            lambda on: plant.faults.update(dead_a=on),
            lambda on: plant.faults.update(dead_b=on),
            lambda on: plant.faults.update(jam=on),
            lambda on: plant.faults.update(open_motor=on),
            lambda on: plant.faults.update(slip=0.1 * on),
        )
        end = plant.us + minutes * 60e6
        while plant.us < end:
            dome.run(rng.randrange(500, 6000))
            if dome.site is None:
                continue
            event = rng.random()
            if event < 0.6:
                status = dome.server.status or {}
                closed = status.get("shutter_confirmed") and status.get("shutter") == "closed"
                dome.server.queue.append("OPEN" if closed else rng.choice(commands))
            elif event < 0.7:
                plant.pause_ms = rng.choice((50, 120, 300))
            elif event < 0.75:
                plant.expander.nack_reads = rng.randrange(1, 3)
            elif event < 0.9:
                upset = rng.choice(upsets)
                upset(True)
                dome.run(rng.randrange(200, 20000))
                upset(False)
            elif event > 0.98:
                dome.reset()


if __name__ == "__main__":
    unittest.main()
