import os
import random
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from firmware.f1 import app
from firmware.f1.board import DRIVE_PINS
from firmware.f1.motion import ROT, SHUT
from firmware.f1.settings import configured
from firmware.sensors import delta
from sim.f1 import SITE, SPANS, Dome, Plant, night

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


WITH_F1CFG = SimpleNamespace(stat=lambda _: None, urandom=os.urandom)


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

    def test_close_from_just_past_home_searches_a_whole_turn_and_closes(self):
        for cause in ("reboot", "link"):
            with self.subTest(cause=cause):
                dome = opened(config=dict(boot_close_ms=60000, boot_warn_ms=10000))
                self.assertEqual(dome.command("AZ 8"), "ok")
                dome.until(lambda: not dome.site.goal, 60000)
                self.assertGreater(dome.plant.az, 4)
                dome.server.online = cause == "link"
                dome.reset()
                if cause == "link":
                    dome.start()
                    dome.run(3000)
                    dome.server.online = False
                dome.until(lambda: dome.site and dome.site.snapshot()["shutter_confirmed"], 600000)
                plant = dome.plant
                self.assertEqual((plant.shutter, plant.at_home(), dome.site.fault), (0, True, ""))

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

    def test_frozen_firmware_with_the_shutter_open_closes_after_the_reboot(self):
        dome = staged("tracking", config=dict(boot_close_ms=60000, boot_warn_ms=10000))
        booted = dome.booted_at
        dome.server.online = False
        dome.freeze(3000)
        dome.until(lambda: dome.booted_at > booted and buzzing(dome), 90000)
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 400000)
        plant = dome.plant
        self.assertEqual((plant.shutter, plant.at_home(), dome.site.fault), (0, True, ""))
        self.assertEqual(plant.flash.stored["open"], 0)

    def test_restart_command_clears_a_latched_fault_through_a_full_start(self):
        dome = slewing()
        dome.plant.faults["driver"] = ROT
        dome.until(lambda: dome.site.fault, 1000)
        dome.plant.faults["driver"] = None
        dome.run(2000)
        booted = dome.booted_at
        self.assertEqual(dome.command("RESTART"), "ok")
        dome.until(lambda: dome.booted_at > booted, 5000)
        self.assertEqual(
            [text for _, text in dome.plant.trace if "reset" in text][-1], "machine.reset"
        )
        dome.start()
        dome.run(2000)
        status = dome.server.status
        self.assertEqual(
            (status["fault"], status["last_fault"], status["watchdog"]),
            ("", "driver_shutdown", "ok"),
        )
        self.assertEqual(dome.plant.flash.stored["open"], 1)

    def test_restart_with_its_cause_alive_latches_the_fault_again(self):
        dome = Dome()
        dome.plant.faults["wd_stuck"] = 1
        dome.until(lambda: dome.site is not None and dome.site.fault, 5000)
        dome.run(2000)
        booted = dome.booted_at
        self.assertEqual(dome.command("RESTART"), "ok")
        dome.until(lambda: dome.booted_at > booted and dome.site is not None, 5000)
        dome.until(lambda: dome.site.fault, 5000)
        dome.run(2000)
        status = dome.server.status
        self.assertEqual((status["fault"], status["last_fault"]), ("watchdog_wd2", "watchdog_wd2"))

    def test_slow_flash_write_of_a_fault_does_not_hold_back_the_cut(self):
        dome = slewing()
        dome.until(lambda: dome.site.drive.duty == 100, 5000)
        dome.run(1000)
        dome.plant.figures["flash_ms"] = 60
        dome.plant.faults["jam"] = True
        dome.run(500)
        self.assertIn("PSU OVP latched", dome.timeline())

    def test_slow_flash_write_of_a_fault_keeps_its_soft_stop(self):
        dome = slewing(flash_ms=45)
        dome.until(lambda: dome.site.drive.duty == 100, 5000)
        dome.plant.faults["cable"] = True
        dome.until(lambda: dome.site.fault, 5000)
        dome.until(lambda: dome.site.drive.axis is None, 5000)
        self.assertEqual((dome.site.fault, dome.site.glitch), ("az_no_pulses", ""))
        self.assertNotIn("EN dropped under load", dome.timeline())

    def test_slow_flash_write_of_the_open_mark_is_not_a_late_cycle(self):
        dome = Dome(flash_ms=60)
        dome.start()
        dome.run(1500)
        self.assertEqual(dome.command("OPEN"), "ok")
        dome.until(lambda: dome.site.shutter == "open" and not dome.site.goal, 30000)
        self.assertEqual((dome.site.glitch, dome.plant.flash.stored["open"]), ("", 1))

    def test_pause_past_the_watchdog_window_waits_for_a_new_prime(self):
        for cause in ("flash", "gc"):
            with self.subTest(cause=cause):
                dome = Dome(flash_ms=300 if cause == "flash" else 5, wdi_trip_ms=200)
                dome.start()
                dome.run(1500)
                if cause == "gc":
                    dome.plant.pause_ms = 300
                    dome.until(lambda: dome.site.glitch, 1000)
                    dome.run(1000)
                self.assertEqual(dome.command("OPEN"), "ok")
                dome.until(lambda: dome.site.shutter == "open" and not dome.site.goal, 30000)
                glitch = "" if cause == "flash" else "loop_delay"
                self.assertEqual((dome.site.fault, dome.site.glitch), ("", glitch))

    def test_full_flash_refuses_the_open_with_the_reason_and_keeps_the_loop(self):
        dome = Dome()
        dome.start()
        dome.run(1500)
        dome.plant.faults["nvs"] = "full"
        self.assertEqual(dome.command("OPEN"), "ok")
        dome.until(lambda: dome.site.glitch == "nvs_error", 5000)
        dome.run(2000)
        self.assertEqual((dome.plant.shutter, dome.site.goal), (0, None))
        self.assertEqual(dome.server.status["nvs_error"], -0x1105)
        dome.plant.faults["nvs"] = None
        self.assertEqual(dome.command("OPEN"), "ok")
        dome.until(lambda: dome.site.shutter == "open" and not dome.site.goal, 30000)
        self.assertEqual((dome.plant.flash.stored["open"], dome.server.status["nvs_error"]), (1, 0))

    def test_dead_flash_and_ethernet_at_boot_leave_the_local_close_working(self):
        dome = staged("tracking", config=dict(boot_close_ms=60000, boot_warn_ms=10000))
        plant = dome.plant
        plant.faults.update(nvs="open", spi=True)
        booted = dome.booted_at
        dome.reset()
        dome.until(lambda: dome.booted_at > booted, 5000)
        booted = dome.booted_at
        self.assertIsNone(dome.loop.network)
        dome.until(lambda: dome.site.drive.axis is not None, 90000)
        plant.faults["spi"] = False
        dome.until(lambda: dome.loop.network is not None, 30000)
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 400000)
        self.assertEqual((plant.shutter, plant.at_home(), dome.site.fault), (0, True, ""))
        dome.run(2000)
        self.assertEqual((dome.server.status["nvs_error"], dome.booted_at), (-0x1101, booted))

    def test_dead_ethernet_never_holds_back_the_local_close(self):
        for probe_ms, uart in ((70, True), (300, True), (70, False), (300, False)):
            with self.subTest(probe_ms=probe_ms, uart=uart):
                config = dict(
                    probe_ms=probe_ms, seek_timeout_ms=800000, boot_close_ms=60000, boot_warn_ms=0
                )
                dome = staged("tracking", config=config)
                plant = dome.plant
                plant.faults.update(w5500=True, uart=uart)
                booted = dome.booted_at
                dome.reset()
                dome.until(lambda: dome.booted_at > booted, 5000)
                dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 400000)
                self.assertEqual((plant.shutter, plant.at_home(), dome.site.fault), (0, True, ""))

    def test_broken_settings_boot_without_motion_and_tell_the_server_why(self):
        dome = Dome(config=dict(pwm_hz=2500))
        dome.run(3000)
        status = dome.server.status
        self.assertEqual(
            (status["fault"], status["config"].split("(")[0]), ("config", "ValueError")
        )
        self.assertEqual(dome.command("HOME"), "fault")
        self.assertEqual(sum("firmware started" in text for _, text in dome.plant.trace), 1)
        self.assertIn("/f1cfg.py rejected", dome.timeline())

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
                dome.until(lambda: dome.command("AZ 200") == "ok", 10000)
                dome.until(lambda: dome.site.drive.axis == ROT, 5000)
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

    def test_fractional_ramp_steps_reach_the_bridges_as_whole_duty(self):
        dome = slewing(config=dict(ramp_up=0.5, ramp_down=0.5))
        dome.until(lambda: dome.site.drive.duty == 100, 10000)
        self.assertEqual(dome.command("STOP"), "ok")
        dome.until(lambda: dome.site.drive.axis is None, 10000)
        self.assertEqual(dome.site.fault, "")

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

    def test_shutter_stopped_short_by_lost_current_closes_when_the_link_goes(self):
        dome = Dome()
        dome.start()
        dome.run(1500)
        self.assertEqual(dome.command("OPEN"), "ok")
        dome.until(lambda: dome.plant.shutter > 0.02, 20000)
        dome.plant.faults["open_shut"] = True
        dome.until(lambda: dome.site.glitch == "shutter_early_current_loss", 3000)
        self.assertLess(dome.site.snapshot()["shutter_travel_ms"], 1000)
        dome.plant.faults["open_shut"] = False
        lose_link(dome, "silence")
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], 120000)
        self.assertEqual((dome.plant.shutter, dome.site.fault), (0, ""))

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

    def test_driver_that_switches_itself_off_stops_with_its_own_reason(self):
        dome = slewing()
        dome.plant.faults["driver"] = ROT
        dome.until(lambda: dome.site.fault, 1000)
        dome.run(2000)
        status = dome.server.status
        self.assertEqual(status["fault"], "driver_shutdown")
        self.assertLess(abs(status["driver_flag"]["current_ma"][ROT]), 1000)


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

    def test_write_nack_cuts_in_the_same_cycle(self):
        dome = slewing()
        dome.until(lambda: dome.site.drive.duty == 100, 5000)
        expander = dome.plant.expander
        expander.nack_writes = 1
        dome.until(lambda: not expander.nack_writes, 1000)
        self.assertFalse(dome.plant.level(DRIVE_PINS[ROT][2]))

    def test_expander_reset_on_its_own_cuts_and_restores_its_setup(self):
        dome = slewing()
        dome.until(lambda: dome.site.drive.duty == 100, 5000)
        expander = dome.plant.expander
        expander.reset()
        dome.cycle()
        self.assertFalse(dome.plant.level(DRIVE_PINS[ROT][2]))
        self.assertEqual(dome.site.glitch, "invalid_inputs")
        dome.run(600)
        registers = expander.registers
        self.assertEqual((registers[0x00], registers[0x01], registers[0x0A]), (0x7F, 0x40, 4))

    def test_close_taken_after_a_write_nack_is_kept(self):
        dome = opened()
        dome.plant.held.add("b5")
        dome.run(500)
        expander, loop = dome.plant.expander, dome.loop
        answers = []
        serve = loop.serve

        def close(now):
            serve(now)
            if not expander.nack_writes and not answers:
                answers.append(dome.site.receive("CLOSE", True))

        expander.nack_writes = 1
        with patch.object(loop, "serve", close):
            dome.until(lambda: answers, 1000)
        dome.run(1000)
        self.assertEqual((answers, dome.site.close_owed), (["local_stop"], True))

    def test_driver_capture_pulls_i2c_int_n_low_until_the_loop_reads_it(self):
        dome = Dome()
        dome.start()
        expander = dome.plant.expander
        self.assertTrue(expander.interrupt_level())
        expander.edge(1)
        self.assertFalse(expander.interrupt_level())
        dome.cycle()
        self.assertTrue(expander.interrupt_level())

    def test_bench_cut_reaches_en_before_the_reply_and_the_gc(self):
        for typed in (b"off\n", b"\x03"):
            with self.subTest(typed=typed):
                plant = Plant()
                enable = DRIVE_PINS[ROT][2]
                keys, levels = bytearray(), []

                def write(data, offset, size):
                    levels.append(plant.level(enable))
                    return min(size, len(data) - offset)

                usb = SimpleNamespace(
                    write=len,
                    buffer=SimpleNamespace(read=lambda _: bytes((keys.pop(0),)), write=write),
                )
                poll = SimpleNamespace(
                    register=lambda *_: None,
                    poll=lambda _: bool(keys),
                    ipoll=lambda _: [(usb.buffer, 4)],
                )
                select = SimpleNamespace(poll=lambda: poll, POLLIN=1, POLLOUT=4)
                gc = SimpleNamespace(collect=lambda: levels.append(plant.level(enable)))
                with patch.object(sys, "stdin", usb), patch.object(sys, "stdout", usb):
                    loop = app.start(
                        "service",
                        plant.machine(),
                        plant.clock,
                        plant.open_flash,
                        None,
                        select,
                        gc,
                        lambda: SimpleNamespace(config=SITE),
                    )
                plant.all_stop = True
                for line in (b"wdi on\n", b"signals cw 30 1000\n"):
                    keys.extend(line)
                    for _ in range(60):
                        loop.cycle()
                self.assertTrue(plant.level(enable))
                levels.clear()
                keys.extend(typed)
                for _ in range(5):
                    loop.cycle()
                self.assertEqual(set(levels), {False})

    def test_a_cut_reaches_the_bridges_before_the_network_is_served(self):
        dome = slewing()
        dome.until(lambda: dome.site.drive.duty == 100, 5000)
        plant, loop = dome.plant, dome.loop
        enabled = []
        serve = loop.serve

        def slow(now):
            enabled.append(plant.level(DRIVE_PINS[ROT][2]))
            serve(now)

        plant.expander.nack_reads = 1
        with patch.object(loop, "serve", slow):
            dome.cycle()
        self.assertEqual(enabled, [False])

    def test_host_gone_without_a_fin_frees_the_dome_port_for_the_next_one(self):
        dome = Dome()
        dome.start()
        dome.run(2000)
        server = dome.server
        server.online = False
        dome.run(1000)
        server.session, server.online = None, True
        gone = dome.plant.us // 1000
        dome.until(lambda: server.sessions == 2, 200000)
        self.assertGreater(dome.plant.us // 1000 - gone, 175000)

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
        wiz.reset()
        dome.run(3000)
        self.assertEqual(bytes(wiz.common[0x0F:0x13]), bytes((192, 168, 44, 20)))

    def test_audiostar_error_keeps_the_dome_host(self):
        def broken(*_):
            raise OSError(5, "EIO")

        for part in ("uart", "socket"):
            with self.subTest(part=part):
                dome = opened()
                if part == "uart":
                    dome.plant.handset.any = broken
                else:
                    dome.loop.network[2].poll = broken
                dome.run(5000)
                self.assertEqual(
                    (dome.site.lost, dome.site.goal, dome.plant.shutter), (False, None, 1)
                )

    def test_audiostar_uart_that_fails_to_start_keeps_port_4001_and_is_tried_again(self):
        dome = Dome()
        dome.plant.faults["uart"] = True
        dome.run(3000)
        self.assertEqual((dome.server.sessions, dome.loop.audio), (1, None))
        dome.plant.faults["uart"] = False
        dome.run(1500)
        wiz = dome.plant.wiz
        self.assertTrue(wiz.connect(1))
        wiz.send(1, b":GR#")
        dome.run(200)
        self.assertEqual(wiz.sockets[1]["out"], b"12:34:56#")

    def test_audiostar_bytes_pass_through_socket_one(self):
        dome = Dome()
        dome.run(500)
        wiz = dome.plant.wiz
        self.assertTrue(wiz.connect(1))
        wiz.send(1, b":GR#")
        dome.run(200)
        self.assertEqual(wiz.sockets[1]["out"], b"12:34:56#")


class CloseTests(unittest.TestCase):
    """One mishap on the way must not leave the shutter open."""

    def resting(self, **figures):
        dome = slewing(**figures)
        dome.until(lambda: not dome.site.goal and dome.site.drive.axis is None, 90000)
        dome.run(5000)
        return dome

    def closes(self, dome, ms):
        dome.until(lambda: dome.site.snapshot()["shutter_confirmed"], ms)
        self.assertEqual((dome.plant.shutter, dome.site.fault), (0, ""))

    def test_close_held_with_b5_survives_one_expander_nack(self):
        dome = self.resting()
        dome.plant.held.add("b5")
        dome.run(3200)
        dome.plant.held.discard("b5")
        dome.until(lambda: dome.site.goal == "close", 1000)
        dome.run(3000)
        dome.plant.expander.nack_reads = 1
        self.closes(dome, 120000)

    def test_glitches_at_rest_do_not_latch_a_fault(self):
        for cause in ("nack", "pause"):
            with self.subTest(cause=cause):
                dome = self.resting()
                for _ in range(2):
                    if cause == "nack":
                        dome.plant.expander.nack_reads = 1
                    else:
                        dome.plant.pause_ms = 25
                    dome.run(20000)
                self.assertTrue(dome.site.glitch)
                dome.server.online = False
                self.closes(dome, 200000)

    def test_contact_lost_for_a_moment_in_the_first_close_is_retried(self):
        dome = self.resting()
        dome.server.online = False
        dome.until(lambda: dome.site.drive.axis == SHUT and dome.plant.shutter < 0.5, 300000)
        dome.plant.faults["open_shut"] = True
        dome.run(250)
        dome.plant.faults["open_shut"] = False
        self.closes(dome, 200000)

    def test_server_close_outlasts_chattering_plates_without_turning_the_dome(self):
        for lost_ms in (60, 150, 400, 5000):
            with self.subTest(lost_ms=lost_ms):
                dome = opened()
                self.assertEqual(dome.command("CLOSE"), "ok")
                for _ in range(3):
                    dome.until(lambda: dome.site.saw_load, 10000)
                    dome.run(300)
                    dome.plant.faults["plates"] = True
                    dome.run(lost_ms)
                    dome.plant.faults["plates"] = False
                    dome.run(300)
                self.closes(dome, 30000)
                self.assertNotIn("rotating", dome.timeline())

    def test_close_rests_when_the_plates_break_under_every_load(self):
        for lost_ms in (300, 1500):
            with self.subTest(lost_ms=lost_ms):
                dome = opened()
                self.assertEqual(dome.command("CLOSE"), "ok")
                for _ in range(12):
                    dome.until(lambda: dome.site.drive.axis == SHUT and dome.site.saw_load, 90000)
                    dome.plant.faults["plates"] = True
                    dome.run(lost_ms)
                    dome.plant.faults["plates"] = False
                starts = [at for at, text in dome.plant.trace if "shutter moving" in text][-12:]
                self.assertGreater(starts[-1] - starts[0], 2 * dome.site.cfg["shutter_retry_ms"])
                self.closes(dome, 90000)

    def test_close_starts_again_once_current_can_flow_though_the_plates_never_changed(self):
        dome = opened()
        dome.plant.faults["open_shut"] = True
        self.assertEqual(dome.command("CLOSE"), "ok")
        dome.until(lambda: dome.site.shut_lost, 10000)
        dome.plant.faults["open_shut"] = False
        self.closes(dome, 90000)

    def test_plates_back_at_full_duty_before_any_load_do_not_latch_the_close(self):
        dome = opened(ovp_v=30)
        self.assertEqual(dome.command("CLOSE"), "ok")
        dome.until(lambda: dome.site.drive.axis == SHUT, 5000)
        dome.plant.faults["plates"] = True
        dome.until(lambda: dome.site.drive.duty == 100, 5000)
        dome.plant.faults["plates"] = False
        dome.until(lambda: dome.site.glitch == "overcurrent", 1000)
        self.closes(dome, 30000)

    def test_home_command_docks_the_dome_anew_and_the_waiting_close_follows(self):
        dome = opened()
        dome.command("CLOSE")
        dome.until(lambda: dome.plant.shutter < 0.5, 10000)
        dome.plant.faults["plates"] = True
        dome.until(lambda: dome.site.shut_lost == "away", 5000)
        self.assertEqual(dome.command("HOME"), "ok")
        dome.until(lambda: not dome.plant.at_home(), 10000)
        dome.plant.faults["plates"] = False
        self.closes(dome, 400000)

    def test_close_the_plates_never_confirm_ends_without_a_fault(self):
        dome = opened()
        dome.plant.plate_span = SPANS["home"][0]
        self.assertEqual(dome.command("CLOSE"), "ok")
        dome.until(lambda: dome.site.shut_lost, 30000)
        starts = dome.timeline().count("shutter moving")
        dome.run(20000)
        self.assertEqual((dome.plant.shutter, dome.site.fault), (0, ""))
        self.assertEqual(dome.timeline().count("shutter moving"), starts)

    def test_wheel_slip_leaves_a_full_turn_for_the_search(self):
        dome = opened()
        dome.command("AZ 190")
        dome.until(lambda: not dome.site.goal, 90000)
        dome.run(2000)
        dome.plant.az = (dome.plant.az + 15) % 360
        dome.server.online = False
        self.closes(dome, 590000)

    def test_slow_dome_does_not_latch_a_fault_on_a_long_slew(self):
        dome = opened(rot_ke=8.0, rot_gain=1.0)
        dome.command("AZ 180")
        dome.until(lambda: dome.site.fault or not dome.site.goal, 200000)
        self.assertEqual((dome.site.fault, dome.site.glitch), ("", "goal_timeout"))
        self.assertEqual(dome.command("CLOSE"), "ok")

    def test_phase_dithering_on_its_threshold_does_not_hold_the_close_back(self):
        dome = self.resting()
        dome.server.online = False
        for i in range(1000):
            if dome.site.snapshot()["shutter_confirmed"]:
                break
            dome.plant.wheel += (-0.25, 0.25)[i % 2]
            dome.run(300)
        self.assertEqual((dome.plant.shutter, dome.site.fault), (0, ""))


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


class HeatTests(unittest.TestCase):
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
        dome.until(lambda: dome.site is not None and dome.site.inputs_ok, 5000)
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
    def test_watchdog_is_armed_before_the_board_can_fail_to_start(self):
        dome = Dome()
        plant = dome.plant
        machine = plant.machine()

        def missing(*_, **__):
            raise OSError(19, "ENODEV")

        machine.PWM = missing
        modules = dict(
            machine=machine,
            micropython=SimpleNamespace(kbd_intr=lambda _: None),
            f1cfg=SimpleNamespace(config=dome.config),
            esp32=SimpleNamespace(NVS=lambda _: plant.flash),
            gc=SimpleNamespace(collect=lambda: None),
            select=SimpleNamespace(),
        )
        with patch.dict(sys.modules, modules), patch.object(app, "time", plant.clock):
            with patch.object(app, "os", WITH_F1CFG), self.assertRaises(OSError):
                app.run("site")
        self.assertIsNotNone(plant.wdt)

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
            with patch.object(app, "os", WITH_F1CFG), self.assertRaises(KeyboardInterrupt):
                with redirect_stdout(StringIO()):
                    app.run("site")
        self.assertEqual([plant.level(n) for n in (47, 15, 48, 38)], [0, 0, 0, 0])

    def test_only_a_missing_f1cfg_file_starts_the_defaults(self):
        def absent(_):
            raise OSError(2, "ENOENT")

        def start(*args):
            raise KeyboardInterrupt(configured(args[-1])[1])

        stubs = dict((name, SimpleNamespace()) for name in ("esp32", "machine", "micropython"))
        for stat, module, problem in (
            (absent, SimpleNamespace(config=dict(pwm_hz=2500)), ""),
            (WITH_F1CFG.stat, None, "ModuleNotFoundError"),
        ):
            with self.subTest(problem=problem):
                with (
                    patch.dict(sys.modules, stubs, f1cfg=module),
                    patch.object(app, "start", start),
                    patch.object(app, "os", SimpleNamespace(stat=stat)),
                    self.assertRaises(KeyboardInterrupt) as raised,
                ):
                    app.run("site")
                self.assertEqual(str(raised.exception).split("(")[0], problem)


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
            lambda on: plant.faults.update(nvs="full" if on else None),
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
            elif event < 0.73:
                plant.expander.nack_reads = rng.randrange(1, 3)
            elif event < 0.74:
                plant.expander.nack_writes = 1
            elif event < 0.75:
                plant.expander.reset()
            elif event < 0.9:
                upset = rng.choice(upsets)
                upset(True)
                dome.run(rng.randrange(200, 20000))
                upset(False)
            elif event > 0.98:
                dome.reset()


if __name__ == "__main__":
    unittest.main()
