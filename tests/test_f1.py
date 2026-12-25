import json
import unittest
from math import exp
from types import SimpleNamespace

from firmware.f1.board import MCP23017, Board, Memory
from firmware.f1.motion import ROT, SHUT, Azimuth, Drive, Guard, Heartbeat, Plates, celsius
from firmware.f1.service import Service
from firmware.f1.settings import calibration, configured
from firmware.f1.site import DRIVER_CAPTURED, DRIVER_FLAG, ROT_LINK, Site
from firmware.f1.transport import AudioStar, Framed, Lines
from firmware.f1.w5500 import Channel
from firmware.sensors import delta
from firmware.wire import decode, frame

IDLE = (12000, (0, 0), (0, 0), (1427000, 1427000), True)
NO_EDGES = (0, 0, 0)


def cold(drive):
    drive.tab, drive.hot = [0.0, 0.0], [False, False]


def passed(guard):
    guard.phase, guard.passed_at = None, 0


class Store(dict):
    error = 0

    def set(self, key, value):
        self[key] = value

    def text(self, key):
        return super().get(key, "")

    def saved(self, key):
        return True

    set_text = set


def flash(stored, failing, commits=None):
    def get(key, buffer=None):
        if key not in stored:
            raise OSError(-0x1102, "ESP_ERR_NVS_NOT_FOUND")
        if isinstance(stored[key], OSError):
            raise stored[key]
        if buffer is None:
            return stored[key]
        buffer[: len(stored[key])] = stored[key]
        return len(stored[key])

    def commit():
        if commits is not None:
            commits.append(not failing)
        if failing:
            raise OSError(-0x1105, "ESP_ERR_NVS_NOT_ENOUGH_SPACE")

    return SimpleNamespace(
        get_i32=get,
        set_i32=stored.__setitem__,
        get_blob=get,
        set_blob=stored.__setitem__,
        commit=commit,
    )


def check(guard, drops=(300, 300), stuck=None, low=300):
    levels = []
    charged_at = stopped_at = None
    for now in range(10, 4000, 10):
        if guard.phase is None or guard.fault:
            break
        if levels[-1:] != [guard.level()]:
            levels.append(guard.level())
        running = guard.level() is None
        if running and charged_at is None:
            charged_at, stopped_at = now + 150, None
        elif not running and charged_at is not None:
            stopped_at, charged_at = now, None
        high = [
            stuck == channel
            or charged_at is not None
            and now >= charged_at
            or stopped_at is not None
            and now - stopped_at < drops[channel]
            for channel in (0, 1)
        ]
        for channel in (0, 1):
            guard.sample(now, channel, 2700 if high[channel] else low)
        enabled = high[1] if stuck == "switch" else all(high)
        guard.step(now, not enabled and stuck != "oe")
    return levels


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.cfg = calibration()
        self.drive = Drive(self.cfg)
        cold(self.drive)

    def full_duty(self):
        self.drive.start(0, ROT, 1, 100)
        for t in range(10, 1010, 10):
            self.drive.step(t, (6000, 0), (6000, 0), 12000, True)
        self.assertEqual(self.drive.outputs(), (100, 0))

    def test_watchdog_requires_live_completed_cycles(self):
        hb = Heartbeat(self.cfg)
        self.assertEqual([hb.step(t, True) for t in (0, 5, 10, 20)], [1, 1, 0, 1])
        self.assertFalse(hb.ready(179))
        self.assertTrue(hb.ready(180))
        self.assertEqual(hb.step(181, False, 1), 1)
        self.assertFalse(hb.ready(200))
        self.assertEqual(hb.step(201, False), 0)

    def test_rot_ramp_hold_and_trip_use_peak(self):
        self.assertTrue(self.drive.start(0, ROT, 1, 35))
        self.drive.step(9, (0, 0), (0, 0), 12000, True)
        self.assertEqual(self.drive.outputs(), (0, 0))
        self.drive.step(10, (0, 0), (0, 0), 12000, True)
        self.assertEqual(self.drive.outputs(), (1, 0))
        self.drive.step(50, (0, 0), (16000, 0), 12000, True)
        self.assertEqual(self.drive.outputs(), (1, 0))
        self.drive.step(60, (0, 0), (0, 0), 12000, True)
        self.assertEqual(self.drive.outputs(), (2, 0))
        self.drive.step(61, (0, 0), (18000, 0), 12000, True)
        self.assertEqual(self.drive.outputs(), (0, 0))
        self.assertEqual(self.drive.error, "overcurrent")

    def test_axis_exclusion_and_ramp_down_to_coast(self):
        self.drive.start(0, SHUT, -1, 4)
        for t in (10, 20, 30, 40):
            self.drive.step(t, (0, -3000), (0, 3000), 12000, True)
        self.assertFalse(self.drive.start(41, ROT, 1, 10))
        self.drive.stop()
        self.drive.step(50, (0, -3000), (0, 3000), 12000, True)
        self.assertEqual(self.drive.outputs(), (0, -3))
        self.drive.step(60, (0, 1000), (0, 1000), 12000, True)
        self.assertEqual(self.drive.outputs(), (0, 0))
        self.assertFalse(self.drive.start(61, ROT, 1, 10))
        self.assertTrue(self.drive.start(410, ROT, 1, 10))

    def test_gpio_stop_drops_en_before_zeroing_pwm(self):
        events = []
        board = Board.__new__(Board)
        board.issued = (0, 0)
        board.en = [
            lambda val: events.append(("rot_en", val)),
            lambda val: events.append(("sh_en", val)),
        ]
        board.pwm = [
            [
                SimpleNamespace(duty_u16=lambda val, name=name: events.append((name, val)))
                for name in pair
            ]
            for pair in (("rpwm", "lpwm"), ("spwm", "slpwm"))
        ]
        board.outputs((20, 0))
        self.assertEqual(events[-2:], [("rpwm", 13107), ("rot_en", 1)])
        events.clear()
        board.outputs((20, -20))
        self.assertEqual(events[0], ("rot_en", 0))
        self.assertTrue(all(val == 0 for _, val in events))
        self.assertEqual(board.issued, (0, 0))

    def test_inactive_bridge_current_cuts_the_active_bridge(self):
        self.drive.start(0, ROT, 1, 20)
        self.drive.step(10, (0, 0), (1000, 1050), 12000, True)
        self.assertEqual(self.drive.error, "inactive_axis_current")

    def test_overload_stops_softly_at_60_ms_and_cuts_at_80_ms(self):
        self.full_duty()
        for t in range(1010, 1060, 10):
            self.drive.step(t, (16000, 0), (16000, 0), 12000, True)
        self.assertFalse(self.drive.stopping)
        self.drive.step(1060, (16000, 0), (16000, 0), 12000, True)
        self.assertEqual((self.drive.stopping, self.drive.error), (True, "overload"))
        self.drive.step(1070, (16000, 0), (16000, 0), 12000, True)
        self.assertEqual(self.drive.outputs(), (98, 0))
        self.drive.step(1080, (16000, 0), (16000, 0), 12000, True)
        self.assertEqual((self.drive.outputs(), self.drive.error), ((0, 0), "overcurrent"))

    def test_overload_timer_restarts_after_a_sample_under_the_threshold(self):
        self.full_duty()
        for t, over in zip(range(1010, 1110, 10), (1, 1, 1, 1, 1, 0, 1, 1, 1, 1)):
            self.drive.step(t, (6000, 0), (6000 + 10000 * over, 0), 12000, True)
        self.assertEqual((self.drive.stopping, self.drive.error), (False, ""))

    def test_overload_cut_keeps_its_start_through_a_dip_in_the_soft_stop(self):
        for tail, cut in (((10000, 16000), True), ((10000,) * 13, False)):
            with self.subTest(cut=cut):
                self.drive = Drive(self.cfg)
                self.full_duty()
                for t, amps in zip(range(1010, 1200, 10), (16000,) * 6 + tail):
                    self.drive.step(t, (amps, 0), (amps, 0), 12000, True)
                self.assertEqual(self.drive.axis is None, cut)
                self.assertEqual(self.drive.error, "overcurrent" if cut else "overload")

    def hot_after(self, current, ms, start=0):
        for t in range(start + 10, start + ms + 10, 10):
            self.drive.warm(t, (current, 0))
            if self.drive.hot[ROT]:
                return t - start
        return None

    def test_bridge_heat_rests_rotation_at_12_and_14_a_but_not_at_9_a(self):
        for current, seconds in ((12000, 28.4), (14000, 15.6), (9000, None)):
            with self.subTest(current=current):
                self.drive = Drive(self.cfg)
                cold(self.drive)
                self.drive.warm(0, (0, 0))
                hot = self.hot_after(current, 120000)
                if seconds is None:
                    self.assertIsNone(hot)
                else:
                    self.assertAlmostEqual(hot / 1000, seconds, delta=0.2)

    def test_bridge_heat_settles_at_113_c_for_10_a(self):
        self.drive.warm(0, (0, 0))
        self.assertIsNone(self.hot_after(10000, 300000))
        self.assertAlmostEqual(self.drive.tj[ROT], 113, delta=0.5)

    def test_bridge_heat_carries_over_between_runs(self):
        self.drive.warm(0, (0, 0))
        self.assertIsNone(self.hot_after(14000, 10000))
        self.assertIsNone(self.hot_after(0, 2000, start=10000))
        self.assertLess(self.hot_after(14000, 20000, start=12000), 9000)

    def test_bridge_cools_to_the_resume_point_in_the_reported_time(self):
        self.drive.warm(0, (0, 0))
        hot = self.hot_after(14000, 20000)
        self.drive.warm(hot + 10, (0, 0))
        expected = self.drive.resume_ms()
        t = hot + 10
        while self.drive.hot[ROT]:
            t += 10
            self.drive.warm(t, (0, 0))
        self.assertAlmostEqual(t - hot - 10, expected, delta=10)
        self.assertEqual(self.drive.resume_ms(), 0)

    def test_warm_bridge_that_has_not_rested_reports_no_wait(self):
        self.drive.tab = [60.0, 0.0]
        self.drive.warm(0, (0, 0))
        self.assertEqual((self.drive.hot, self.drive.resume_ms()), ([False, False], 0))

    def test_measured_tab_replaces_the_restart_guess(self):
        for measured, hot, tab in ((20.0, False, 0.0), (90.0, False, 40.0), (110.0, True, 60.0)):
            with self.subTest(measured=measured):
                drive = Drive(self.cfg)
                drive.seed(ROT, measured)
                self.assertEqual((drive.hot[ROT], drive.hot[SHUT]), (hot, True))
                self.assertAlmostEqual(drive.tab[ROT], tab)

    def test_ntc_reading_follows_the_contract_table_and_rejects_open_and_short(self):
        cfg = calibration()
        for mv, expected in ((2840, -30), (1895, 0), (1100, 25), (622, 50), (274, 100), (218, 125)):
            with self.subTest(mv=mv):
                self.assertAlmostEqual(celsius(mv, cfg), expected, delta=1.0)
        for mv in (3100, 2900, 2850, 143):
            self.assertIsNone(celsius(mv, cfg))
        self.assertGreater(celsius(185, cfg), 130)

    def test_watchdog_check_passes_both_channels_at_both_levels(self):
        for low in (300, 580):
            with self.subTest(low=low):
                guard = Guard(calibration())
                self.assertEqual(check(guard, low=low), [0, None, 0, None, 1, None])
                self.assertEqual((guard.phase, guard.fault), (None, ""))

    def test_watchdog_check_names_the_channel_that_fails(self):
        for drops, stuck, fault in (
            ((300, 300), 1, "watchdog_wd2"),
            ((300, 300), "oe", "watchdog_oe"),
            ((300, 380), "switch", "watchdog_switch1"),
            ((300, 380), None, ""),
            ((300, 600), None, "watchdog_wd2"),
            ((100, 300), None, "watchdog_wd1"),
            ((150, 300), None, "watchdog_wd1"),
            ((165, 300), None, ""),
            ((480, 500), None, "watchdog_wd2"),
            ((500, 480), None, "watchdog_wd1"),
            ((300, 300), None, ""),
        ):
            with self.subTest(drops=drops, stuck=stuck):
                guard = Guard(calibration())
                check(guard, drops, stuck)
                self.assertEqual(guard.fault, fault)
                self.assertEqual(guard.phase is None, not fault)

    def test_restart_takes_both_bridges_as_just_rested(self):
        drive = Drive(self.cfg)
        drive.warm(0, (0, 0))
        self.assertEqual(drive.hot, [True, True])
        self.assertAlmostEqual(drive.resume_ms() / 1000, 6.7, delta=0.1)
        drive.warm(6800, (0, 0))
        self.assertEqual(drive.hot, [False, False])

    def test_calibration_rejects_limits_beyond_the_board(self):
        for field, value in (
            ("pwm_hz", 2500),
            ("vm_max_mv", 16000),
            ("loop_limit_ms", 30),
            ("overload_ma", 17000),
            ("overload_cut_ms", 90),
            ("current_trip_ma", (19000, 11000)),
            ("boot_close_ms", 30000),
            ("diag_settle_ms", 4),
            ("driver_confirm_ms", 1),
            ("wd_window_ms", (150, 400)),
            ("wd_window_ms", (180, 500)),
            ("ntc_fine_mv", 850),
            ("wd_low_mv", 900),
            ("wd_low_mv", 1300),
            ("wd_high_mv", 2600),
            ("ntc_mv", (100, 2850)),
            ("ntc_mv", (180, 3200)),
            ("v33_mv", 2800),
            ("rot_pace_share", 1.0),
            ("pwm_hz", 1000.0),
            ("audiostar_port", "4002"),
            ("audiostar_port", 4001),
            ("audiostar_baud", 0),
        ):
            with self.subTest(field=field), self.assertRaises(ValueError):
                calibration({field: value})
        with self.assertRaises(ValueError):
            calibration(dict(bench_verified=True, ticks_per_turn=360, seek_step_ticks=10))

    def test_goal_timer_must_hold_a_search_by_steps_over_a_whole_turn(self):
        site = dict(
            bench_verified=True, ticks_per_turn=1440, seek_step_ticks=6, rot_deg_s_per_v=0.6
        )
        calibration(site)
        for timeout in (180000, 320000):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                calibration(dict(site, seek_timeout_ms=timeout))

    def test_broken_settings_start_safe_defaults_and_keep_a_working_network(self):
        def broken():
            raise SyntaxError("invalid syntax")

        def missing():
            raise ImportError("no module named 'f1helpers'")

        def settings(**config):
            network = dict(ip="10.0.0.5", lan_peer="10.0.0.1")
            return lambda: SimpleNamespace(config=dict(network, **config))

        for load, ip, problem in (
            (settings(pwm_hz=1000), "10.0.0.5", ""),
            (settings(pwm_hz=2500), "10.0.0.5", "ValueError"),
            (settings(ip="10.0.0.1", pwm_hz=2500), "", "ValueError"),
            (settings(gateway="10.0.0.256"), "", "ValueError"),
            (settings(audiostar_baud=0), "", "ValueError"),
            (broken, "", "SyntaxError"),
            (missing, "", "ImportError"),
            (lambda: None, "", ""),
            (lambda: SimpleNamespace(confg={}), "", "AttributeError"),
        ):
            with self.subTest(ip=ip, problem=problem):
                cfg, error = configured(load)
                self.assertEqual((cfg["ip"], error.split("(")[0]), (ip, problem))
                self.assertEqual(cfg["pwm_hz"], 1000 if not problem else calibration()["pwm_hz"])
        cfg, problem = configured(lambda: SimpleNamespace(config=dict(pwm_hz=2500)))
        site = Site(cfg, Store(open=0), problem)
        self.assertEqual((site.fault, site.snapshot()["config"]), ("config", problem))

    def test_trip_current_cuts_at_once(self):
        self.full_duty()
        self.drive.step(1010, (18000, 0), (18000, 0), 12000, True)
        self.assertEqual((self.drive.outputs(), self.drive.error), ((0, 0), "overcurrent"))

    def test_plates_model_extrema_separate_three_states(self):
        for expected, low, high in (("away", 884, 912), ("home", 698, 726), ("closed", 325, 338)):
            for amplitude in (low, high):
                with self.subTest(expected=expected, amplitude=amplitude):
                    plates = Plates(calibration())
                    self.assertFalse(plates.update(0, 200))
                    self.assertFalse(plates.update(70, 200))
                    self.assertTrue(plates.update(140, 200 + amplitude))
                    self.assertEqual(plates.state, expected)

    def test_plates_reject_gap_and_clamped_signals(self):
        for low, high in ((200, 1000), (2400, 2730), (200, 0)):
            probe = Plates(calibration())
            probe.update(0, low)
            probe.update(70, low)
            probe.update(140, high)
            self.assertEqual(probe.state, "invalid")

    def test_az_quadrature_and_wrap(self):
        az = Azimuth(calibration(dict(ticks_per_turn=720)))
        az.update(0, 0xFFFFFE, 0, 0)
        az.anchor()
        az.update(5, 2, 2, 1)
        self.assertEqual(az.angle(), 2)
        az.update(10, 0, 3, 2)
        self.assertEqual(az.angle(), 1)
        self.assertEqual(az.last_edge, 10)

    def test_az_single_preserves_command_sign_and_invalidates_unknown_travel(self):
        az = Azimuth(calibration(dict(az_mode="single", ticks_per_turn=360)))
        az.anchor()
        az.direction(-1)
        az.update(5, 19, 3, 0)
        self.assertEqual(az.angle(), 357)
        az.direction(0)
        az.update(10, 20, 4, 0)
        self.assertIsNone(az.angle())

    def test_expander_zeroes_latches_before_directions_and_captures_the_driver_flag(self):
        writes, reads = [], []
        frames = [
            bytes((4, 4, 0, 0, 0x40, 0, 0x40, 0, 0x2E, 0x40)),
            bytes((4, 4, 0, 0, 0, 0, 0x40, 0, 0x7F, 0x80)),
            bytes((0, 0, 0, 0, 0, 0, 0, 0, 0x3F, 0)),
        ]
        bus = SimpleNamespace(
            writeto_mem=lambda address, reg, val: writes.append((address, reg, bytes(val))),
            readfrom_mem=lambda address, reg, size: reads.append((reg, size)) or frames.pop(0),
        )
        mcp = MCP23017(bus)
        self.assertEqual(
            writes,
            [
                (32, 0x14, b"\x00\x00"),
                (32, 0x00, b"\x7f"),
                (32, 0x01, b"\x40"),
                (32, 0x08, b"\x00"),
                (32, 0x04, b"\x40"),
                (32, 0x0A, b"\x04"),
            ],
        )
        self.assertEqual(mcp.read(), 0x11 | DRIVER_CAPTURED | ROT_LINK)
        self.assertEqual(mcp.read(), DRIVER_FLAG)
        with self.assertRaises(OSError):
            mcp.read()
        self.assertEqual(reads, [(0x0A, 10)] * 3)
        mcp.set_outputs(0x80, 0x90)
        self.assertEqual(writes[-1], (32, 0x14, b"\x80\x90"))

    def test_diagnostic_channel_waits_and_drops_the_first_sample(self):
        clock = SimpleNamespace(ms=0, ticks_ms=lambda: clock.ms, ticks_diff=lambda a, b: a - b)
        samples, writes = iter(range(1000000, 10000000, 100000)), []
        board = Board.__new__(Board)
        board.clock, board.cfg = clock, calibration()
        board.adc = [None] * 4 + [SimpleNamespace(read_uv=lambda: next(samples))]
        board.io = SimpleNamespace(set_outputs=lambda a, b: writes.append((a, b)))
        board.channel = board.selected = board.selected_at = 0
        clock.ms = 4
        self.assertIsNone(board.diagnostic())
        clock.ms = 5
        self.assertEqual(board.diagnostic(), (0, 1100))
        board.accessory(5, 0x20)
        self.assertEqual(writes[-1], (0x80, 0x20))
        clock.ms = 9
        self.assertIsNone(board.diagnostic())
        clock.ms = 10
        self.assertEqual(board.diagnostic(), (1, 1300))
        board.accessory(10, 0)
        self.assertEqual(writes[-1], (0, 0x80))

    def test_hot_ntc_is_read_again_at_0_db(self):
        board = Board.__new__(Board)
        board.cfg = calibration()
        board.machine = SimpleNamespace(ADC=SimpleNamespace(ATTN_0DB=0, ATTN_11DB=3))
        board.clock = SimpleNamespace(ticks_ms=lambda: 10, ticks_diff=lambda a, b: a - b)
        board.io, board.selected_at = object(), 0
        for selected, coarse, expected in ((0, 250, 218), (1, 900, 900), (2, 250, 250)):
            with self.subTest(selected=selected):
                adc = SimpleNamespace(atten=3, settled=3, levels={3: coarse * 1000, 0: 218000})

                def read_uv(adc=adc):
                    level, adc.settled = adc.levels[adc.settled], adc.atten
                    return level

                adc.init = lambda atten, adc=adc: setattr(adc, "atten", atten)
                adc.read_uv = read_uv
                board.adc, board.selected = [None] * 4 + [adc], selected
                self.assertEqual(board.diagnostic(), (selected, expected))
                self.assertEqual(adc.atten, 3)

    def test_memory_reads_lost_keys_as_none_and_keeps_failed_writes_until_the_next_set(self):
        stored, commits, failing = {}, [], []
        memory = Memory(lambda: flash(stored, failing, commits))
        self.assertEqual((memory.get("open"), memory.text("fault"), memory.error), (None, "", 0))
        memory.set("open", 1)
        memory.set_text("fault", "watchdog_switch1")
        self.assertEqual((stored, commits, memory.saved("open")), ({}, [], False))
        memory.flush()
        memory.flush()
        self.assertEqual(
            (memory.get("open"), memory.text("fault"), commits, memory.saved("open")),
            (1, "watchdog_switch1", [True], True),
        )
        failing.append(True)
        memory.set("open", 0)
        memory.flush()
        failing.clear()
        memory.flush()
        self.assertEqual((memory.saved("open"), memory.error), (False, -0x1105))
        self.assertEqual((stored["open"], memory.get("open")), (0, 1))
        memory.set("hand", 1)
        memory.flush()
        self.assertEqual(commits, [True, False, True])
        self.assertEqual((memory.saved("open"), memory.error, memory.get("open")), (True, 0, 0))
        stored["bad"] = OSError(-0x1101, "ESP_ERR_NVS_NOT_INITIALIZED")
        self.assertIsNone(memory.get("bad"))
        self.assertEqual(memory.error, -0x1101)

    def test_memory_without_its_namespace_reports_the_error_and_keeps_writes(self):
        def missing():
            raise OSError(-0x1101, "ESP_ERR_NVS_NOT_INITIALIZED")

        memory = Memory(missing)
        memory.set("open", 1)
        memory.flush()
        self.assertEqual((memory.get("open"), memory.text("fault")), (None, ""))
        self.assertEqual((memory.saved("open"), memory.error), (False, -0x1101))

    def test_expander_write_failure_reads_as_missing_inputs(self):
        failing = []

        def write(*_):
            if failing:
                raise OSError(19)

        board = Board.__new__(Board)
        board.bus = SimpleNamespace(
            writeto_mem=write, readfrom_mem=lambda *_: bytes((4, 4, 0, 0, 0, 0, 0, 0, 0x3F, 0))
        )
        board.clock = SimpleNamespace(ticks_ms=lambda: 0)
        board.io, board.i2c_retry, board.channel, board.selected = None, 0, 0, 0
        self.assertEqual(board.inputs(0), 0)
        self.assertTrue(board.accessory(5, 0x10))
        failing.append(True)
        self.assertFalse(board.accessory(5, 0x20))
        self.assertIsNone(board.inputs(10))
        failing.clear()
        self.assertIsNone(board.inputs(400))
        self.assertEqual(board.inputs(505), 0)

    def test_az_inputs_drop_the_pull_ups_pcnt_enables(self):
        class Pin:
            IN, PULL_UP = 1, 2

            def __init__(self, number, mode, pull):
                self.pull = pull

            def init(self, mode, pull):
                self.pull = pull

        def unit(_, *pins, **__):
            for pin in pins:
                pin.pull = Pin.PULL_UP

        board = Board.__new__(Board)
        board.machine = SimpleNamespace(Pin=Pin, Encoder=unit, Counter=unit)
        board.az_a, board.az_b = Pin(39, Pin.IN, None), Pin(40, Pin.IN, None)
        board.attach()
        self.assertEqual((board.az_a.pull, board.az_b.pull), (None, None))

    def test_current_window_uses_pwm_edge_and_falls_back_on_missing_edge(self):
        now = 0

        def ticks_us():
            nonlocal now
            now += 10
            return now

        board = Board.__new__(Board)
        board.cfg = calibration()
        board.clock = SimpleNamespace(
            ticks_us=ticks_us, ticks_diff=lambda a, b: a - b, sleep_us=lambda _: None
        )
        board.adc = [SimpleNamespace(read_uv=lambda: now)]
        board.issued = (20, 0)
        board.pwm_pins = [(lambda: int(300 <= now % 1000 < 500), None)]
        board.pwm_sync = False
        data = board.current_window(ROT)
        self.assertTrue(board.pwm_sync)
        self.assertGreaterEqual(data[0], 300)
        self.assertGreaterEqual(data[-1] - data[0], 980)
        board.pwm_pins = [(lambda: 0, None)]
        board.pwm_sync = False
        self.assertGreater(len(board.current_window(ROT)), 1)
        self.assertFalse(board.pwm_sync)


class Rig:
    def __init__(self, memory=None, **config):
        defaults = dict(
            bench_verified=True,
            ticks_per_turn=360,
            seek_step_ticks=10,
            rot_deg_s_per_v=8,
            rot_pair_mohm=500,
            coast_ms=200,
            wdi_prime_ms=20,
            permit_dwell_ms=10,
            pre_move_ms=0,
        )
        defaults.update(config)
        self.memory = Store(open=0) if memory is None else memory
        self.site = Site(calibration(defaults), self.memory)
        cold(self.site.drive)
        passed(self.site.guard)
        self.now = self.edges_a = self.edges_b = self.total = self.keys = self.flag = 0
        self.position = "closed"
        self.dead_a = self.dead_b = self.inhibit = False
        self.rot = True
        self.samples = []

    def run(self, duration, current=(0, 0), vm=12000, moving=False, raw=True, hand=0):
        for _ in range(duration // 10):
            self.now += 10
            step = hand or moving and self.site.drive.axis == ROT and self.site.drive.direction
            if step:
                self.edges_a += not self.dead_a
                self.edges_b += not self.dead_b
                if self.dead_a or self.dead_b:
                    self.total += step * (1 if (self.edges_a + self.edges_b) & 1 else -1)
                else:
                    self.total += step
            amplitude = {"away": 899, "home": 716, "closed": 332}[self.position]
            mv = 200 + self.site.plates.phase * amplitude
            peaks = tuple(abs(value) for value in current)
            self.site.step(
                self.now,
                (vm, current, peaks, IDLE[3], True),
                self.keys | self.flag | ROT_LINK * self.rot if raw else None,
                (self.total & 0xFFFFFF, self.edges_a, self.edges_b),
                mv,
                self.inhibit,
                self.samples.pop(0) if self.samples else None,
            )
            self.site.wdi.step(self.now, self.site.clock_on, self.site.off_level)
        return self.site

    def serve(self, test, ms, current=(0, 0), moving=False):
        for _ in range(ms // 10):
            if test():
                return
            self.run(10, current, moving=moving)
            if self.now % 500 == 0:
                self.site.receive("", True)

    def start(self):
        return self.run(self.site.cfg["b5_toggle_ms"] + 500)


def ntc_mv(celsius):
    ohms = 10000 * exp(3430 * (1 / (celsius + 273.15) - 1 / 298.15))
    return round(3300 * (ohms + 1000) / (ohms + 23000))


class SiteTests(unittest.TestCase):
    def test_power_up_obeys_the_server_without_a_local_confirmation(self):
        rig = Rig()
        rig.position = "home"
        site = rig.run(600)
        site.receive("", True)
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.run(20)
        self.assertIs(site.drive.axis, SHUT)

    def test_unverified_board_refuses_every_motion_from_power_up(self):
        rig = Rig(bench_verified=False)
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        self.assertEqual(site.fault, "bench_unverified")
        for command in ("CLOSE", "HOME", "OPEN"):
            self.assertEqual(site.receive(command, True), "fault")
        rig.keys = 1
        rig.run(100)
        self.assertEqual(site.drive.outputs(), (0, 0))

    def test_supply_out_of_range_at_rest_holds_motion_without_latching(self):
        for vm in (0, 14800):
            with self.subTest(vm=vm):
                rig = Rig()
                rig.position = "home"
                site = rig.start()
                site.receive("", True)
                rig.run(20, vm=vm)
                self.assertEqual(site.receive("HOME", True), "vm_range")
                self.assertEqual(site.receive("CLOSE", True), "vm_range")
                self.assertEqual((site.fault, site.goal), ("", None))
                rig.run(500)
                site.receive("", True)
                self.assertEqual(site.receive("CLOSE", True), "ok")

    def test_supply_loss_in_motion_cuts_and_latches_on_repetition(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        rig.run(10, (6000, 0), vm=0, moving=True)
        self.assertEqual(site.drive.outputs(), (0, 0))
        self.assertEqual((site.fault, site.glitch, site.goal), ("", "vm_range", None))
        rig.keys = 0
        rig.run(500)
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        rig.run(10, vm=0)
        self.assertEqual(site.fault, "vm_range")

    def test_motion_warning_precedes_enable(self):
        rig = Rig(pre_move_ms=300)
        rig.position = "home"
        site = rig.start()
        self.assertEqual(site.command("CLOSE"), "ok")
        rig.run(200)
        self.assertTrue(site.buzzer(rig.now))
        self.assertEqual(site.drive.outputs(), (0, 0))
        rig.run(130)
        self.assertFalse(site.buzzer(rig.now))
        self.assertLess(site.drive.outputs()[SHUT], 0)

    def test_lost_server_homes_before_closing(self):
        rig = Rig(lease_ms=500)
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        rig.run(500)
        self.assertEqual(site.goal, "close")
        self.assertIs(site.drive.axis, ROT)
        self.assertIsNone(site.az.zero)
        rig.run(100, (3000, 0), moving=True)
        rig.position = "home"
        rig.run(600)
        self.assertIs(site.drive.axis, SHUT)
        rig.run(1200, (0, -2500))
        self.assertEqual(site.shutter, "closing")
        rig.position = "closed"
        rig.run(900)
        self.assertTrue(site.snapshot()["shutter_confirmed"], site.snapshot())
        self.assertFalse(site.protect)

    def test_no_az_pulses_cuts_drive_and_keeps_the_watchdog_running(self):
        rig = Rig(stall_ms=200)
        rig.position = "away"
        site = rig.start()
        self.assertEqual(site.command("HOME"), "ok")
        rig.run(300)
        self.assertEqual(site.fault, "az_no_pulses")
        self.assertTrue(site.wdi.ready(rig.now))
        self.assertEqual(site.drive.outputs(), (0, 0))

    def test_held_pendant_overcurrent_keeps_hct_driving_zero(self):
        rig = Rig()
        site = rig.start()
        rig.keys = 1
        rig.run(120)
        self.assertGreater(site.drive.outputs()[ROT], 0)
        rig.run(20, (18000, 0))
        self.assertEqual(site.fault, "overcurrent")
        rig.run(500)
        self.assertEqual(site.drive.outputs(), (0, 0))
        self.assertTrue(site.wdi.ready(rig.now))

    def test_close_is_triggered_by_dry_contact(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        rig.keys = 32
        rig.run(80)
        self.assertIs(site.drive.axis, SHUT)
        self.assertEqual(site.drive.direction, -1)
        self.assertFalse(site.permit)

    def test_b5_stops_motion_and_requires_new_command(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.run(50)
        self.assertEqual(site.command("OPEN"), "ok")
        rig.run(320)
        self.assertIs(site.drive.axis, SHUT)
        rig.position = "home"
        rig.keys = 16
        rig.run(120, (0, 3000))
        rig.keys = 0
        rig.run(500)
        self.assertIsNone(site.drive.axis)
        self.assertIsNone(site.goal)
        self.assertEqual(site.shutter, "unknown")

    def test_pendant_key_counts_after_20_ms(self):
        rig = Rig()
        site = rig.start()
        rig.keys = 1
        rig.run(30)
        self.assertEqual(site.buttons, 1)

    def test_shutter_current_lost_early_in_a_full_stroke_stops_and_latches_on_repetition(self):
        rig = Rig()
        site = rig.start()
        for fault in ("", "shutter_early_current_loss"):
            site.receive("", True)
            rig.run(50)
            self.assertEqual(site.receive("OPEN", True), "ok")
            rig.run(320)
            rig.run(200, (0, 2000))
            rig.run(240)
            self.assertEqual(
                (site.fault, site.glitch, site.shutter, site.drive.axis),
                (fault, "shutter_early_current_loss", "unknown", None),
            )
            self.assertLess(site.snapshot()["shutter_travel_ms"], 1000)
            rig.run(400)

    def test_pause_waits_for_fresh_plates_before_it_clears_or_starts_a_close(self):
        rig = Rig(lease_ms=1000)
        site = rig.start()
        site.receive("", True)
        rig.run(50)
        site.blocked_ms = 2000
        rig.now += 1990
        rig.run(10)
        site.blocked_ms = 0
        seen = set()
        for _ in range(20):
            rig.run(10)
            status = site.snapshot()
            seen.add((site.goal, site.lost, status["shutter_confirmed"], status["home"]))
        self.assertEqual(seen, {(None, True, False, False)})
        rig.run(300)
        status = site.snapshot()
        self.assertEqual(
            (site.goal, site.lost, status["shutter_confirmed"], status["home"]),
            (None, False, True, True),
        )

    def test_close_owed_to_a_lost_link_survives_a_pause_that_hides_the_plates(self):
        rig = Rig(lease_ms=1000)
        site = rig.start()
        site.receive("", True)
        rig.run(50)
        site.blocked_ms, rig.position = 2000, "away"
        rig.now += 1990
        rig.run(10)
        site.blocked_ms = 0
        rig.run(600)
        self.assertEqual(
            (site.lost, site.shut_lost, site.snapshot()["shutter_confirmed"]), (True, "away", False)
        )
        rig.position = "home"
        rig.run(600)
        self.assertEqual((site.goal, site.drive.axis), ("close", SHUT))

    def test_shutter_travel_ends_at_the_first_low_sample(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.run(50)
        self.assertEqual(site.receive("OPEN", True), "ok")
        rig.serve(lambda: site.drive.axis == SHUT, 500)
        started = site.drive.started
        rig.run(900, (0, 2000))
        low = rig.now + 10
        rig.run(240)
        self.assertEqual(site.snapshot()["shutter_travel_ms"], low - started)
        self.assertEqual((site.glitch, site.shutter), ("shutter_early_current_loss", "unknown"))

    def test_shutter_stopped_short_while_opening_still_closes(self):
        for close in ("CLOSE", "link"):
            with self.subTest(close=close):
                rig = Rig(lease_ms=1000)
                site = rig.start()
                site.receive("", True)
                rig.run(50)
                self.assertEqual(site.receive("OPEN", True), "ok")
                rig.run(320)
                rig.run(200, (0, 2000))
                rig.run(240)
                self.assertEqual(site.glitch, "shutter_early_current_loss")
                rig.position = "home"
                if close == "CLOSE":
                    self.assertEqual(site.receive("CLOSE", True), "ok")
                rig.run(1000)
                self.assertEqual((site.goal, site.drive.axis), ("close", SHUT))
                self.assertLess(site.drive.outputs()[SHUT], 0)
                rig.run(200, (0, -2000))
                rig.run(240)
                rig.position = "closed"
                rig.run(1000)
                self.assertEqual((site.fault, site.shutter, site.goal), ("", "closed", None))

    def test_late_cycle_cuts_once_and_latches_on_repetition(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        self.assertGreater(site.drive.outputs()[ROT], 0)
        rig.now += 11
        rig.run(10, (6000, 0), moving=True)
        self.assertEqual(site.drive.outputs(), (0, 0))
        self.assertFalse(site.cycle_on_time)
        self.assertEqual((site.fault, site.glitch), ("", "loop_delay"))
        rig.run(500)
        site.receive("", True)
        rig.now += 11
        rig.run(10)
        self.assertEqual((site.fault, site.glitch), ("", "loop_delay"))
        rig.keys = 0
        rig.run(1000)
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        self.assertEqual(site.drive.axis, ROT)
        rig.now += 11
        rig.run(10, (6000, 0), moving=True)
        self.assertEqual(site.fault, "loop_delay")

    def test_az_stall_names_a_silent_phase(self):
        for dead, fault in (("", "az_no_pulses"), ("a", "az_a_silent"), ("b", "az_b_silent")):
            with self.subTest(dead=dead):
                rig = Rig(stall_ms=300)
                rig.position = "away"
                site = rig.start()
                self.assertEqual(site.command("HOME"), "ok")
                rig.dead_a, rig.dead_b = dead == "a", dead == "b"
                rig.run(330, moving=bool(dead))
                self.assertEqual(site.fault, fault)
                self.assertEqual(site.snapshot()["edges"], (rig.edges_a, rig.edges_b))

    def test_close_waits_for_local_stop_release(self):
        for keys, lease in ((16, 500), (16 | 32, 5000)):
            with self.subTest(keys=keys):
                rig = Rig(lease_ms=lease)
                rig.position = "home"
                site = rig.start()
                site.receive("", True)
                rig.keys = 16
                rig.run(100)
                rig.keys = keys
                rig.run(600)
                self.assertIsNone(site.goal)
                rig.keys = keys & 32
                rig.run(200)
                self.assertEqual(site.goal, "close")
                self.assertIs(site.drive.axis, SHUT)

    def test_ordinary_stops_ramp_down_before_coasting(self):
        for cause in ("STOP", "az_no_pulses"):
            with self.subTest(cause=cause):
                rig = Rig(stall_ms=300)
                site = rig.start()
                rig.keys = 1
                rig.run(50)
                rig.run(200, (6000, 0), moving=True)
                if cause == "STOP":
                    self.assertEqual(site.receive(cause, True), "ok")
                    rig.run(10, (6000, 0), moving=True)
                else:
                    rig.run(300, (6000, 0))
                    self.assertEqual(site.fault, cause)
                self.assertTrue(site.drive.stopping)
                self.assertGreater(site.drive.outputs()[ROT], 0)
                rig.run(30, (1500, 0))
                self.assertEqual(site.drive.outputs(), (0, 0))

    def test_implausible_rotation_current_is_a_sensor_fault(self):
        for current in ((0, 0), (-6000, 0)):
            with self.subTest(current=current):
                rig = Rig()
                site = rig.start()
                rig.keys = 1
                rig.run(50)
                rig.run(800, current, moving=True)
                self.assertEqual(site.fault, "current_sensor")
                self.assertEqual(site.drive.outputs(), (0, 0))

    def test_idle_current_offset_is_a_sensor_fault(self):
        rig = Rig()
        site = rig.start()
        rig.run(600, (1500, 0))
        self.assertEqual(site.fault, "current_sensor")

    def test_lost_expander_cuts_enable_and_latches_on_repetition(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        rig.run(10, (6000, 0), moving=True, raw=False)
        self.assertEqual((site.fault, site.glitch), ("", "invalid_inputs"))
        self.assertEqual(site.drive.outputs(), (0, 0))
        rig.run(500)
        site.receive("", True)
        rig.run(10, raw=False)
        self.assertEqual((site.fault, site.glitch), ("", "invalid_inputs"))
        rig.keys = 0
        rig.run(500)
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        rig.run(10, (6000, 0), moving=True, raw=False)
        self.assertEqual(site.fault, "invalid_inputs")

    def test_rotation_settles_at_full_duty_once_current_is_seen(self):
        rig = Rig()
        site = rig.start()
        rig.keys = 1
        rig.run(120)
        rig.run(500, moving=True)
        self.assertEqual(site.drive.outputs(), (20, 0))
        site.receive("", True)
        rig.run(1000, (6000, 0), moving=True)
        self.assertEqual(site.drive.outputs(), (100, 0))

    def test_watchdog_inhibit_cuts_once_and_waits_for_a_new_command(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        rig.inhibit = True
        rig.run(10, (6000, 0), moving=True)
        self.assertEqual(site.drive.outputs(), (0, 0))
        self.assertEqual((site.glitch, site.goal), ("bridge_inhibit", None))
        rig.run(100)
        self.assertEqual(site.fault, "")
        rig.keys = 0
        rig.run(100)
        rig.keys = 1
        rig.run(1000)
        self.assertEqual((site.drive.outputs(), site.fault), ((0, 0), ""))
        rig.inhibit = False
        rig.keys = 0
        rig.run(1000)
        self.assertEqual(site.drive.outputs(), (0, 0))

    def test_watchdog_inhibit_cuts_the_ramp_down_after_stop(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(120)
        rig.run(300, (6000, 0), moving=True)
        site.command("STOP")
        rig.run(10, (6000, 0), moving=True)
        self.assertGreater(site.drive.outputs()[ROT], 0)
        rig.inhibit = True
        rig.run(10, (6000, 0), moving=True)
        self.assertEqual(site.drive.outputs(), (0, 0))

    def test_b5_stops_the_server_motion_and_its_release_toggles_nothing(self):
        rig = Rig()
        site = rig.start()
        for _ in range(4):
            site.receive("", True)
            rig.run(1000)
        self.assertEqual(site.receive("AZ 90", True), "ok")
        rig.run(120)
        rig.run(200, (6000, 0), moving=True)
        self.assertIs(site.drive.axis, ROT)
        rig.keys = 16
        rig.run(3000)
        rig.keys = 0
        rig.run(500)
        self.assertEqual((site.goal, site.fault, site.drive.axis), (None, "", None))

    def test_server_close_put_off_by_b5_or_the_supply_follows_once_allowed(self):
        for hold in ("b5", "supply"):
            with self.subTest(hold=hold):
                rig = Rig()
                rig.position = "home"
                site = rig.start()
                site.receive("", True)
                rig.keys = 16 * (hold == "b5")
                vm = 0 if hold == "supply" else 12000
                rig.run(100, vm=vm)
                site.receive("", False)
                rig.run(100, vm=vm)
                self.assertIsNone(site.goal)
                rig.keys = 0
                rig.run(400)
                self.assertEqual(site.goal, "close")

    def test_only_stop_or_a_selector_drops_a_server_close_put_off_by_b5(self):
        for cause, goal in (
            ("STOP", None),
            ("selector", None),
            ("plates", "close"),
            ("expander", "close"),
            ("expander without VM", "close"),
        ):
            with self.subTest(cause=cause):
                rig = Rig()
                rig.position = "home"
                site = rig.start()
                site.receive("", True)
                rig.keys = 16
                rig.run(100)
                self.assertEqual(site.receive("CLOSE", True), "local_stop")
                if cause == "STOP":
                    site.receive("STOP", True)
                elif cause in ("selector", "plates"):
                    rig.run(10, vm=0)
                    if cause == "plates":
                        rig.run(400)
                    rig.position = "away"
                    rig.run(400)
                    rig.position = "home"
                vm = 0 if cause == "expander without VM" else 12000
                rig.run(10, vm=vm, raw=not cause.startswith("expander"))
                rig.keys = 0
                rig.run(400)
                self.assertEqual(site.goal, goal)

    def test_server_close_sent_during_an_expander_outage_is_kept(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        rig.keys = 16
        rig.run(100)
        rig.run(10, raw=False)
        self.assertEqual(site.receive("CLOSE", True), "local_stop")
        rig.run(20, raw=False)
        rig.keys = 0
        rig.run(400)
        self.assertEqual(site.goal, "close")

    def test_close_owed_to_a_lost_link_outlives_handshakes_until_stop_or_a_permit(self):
        for cancel, goal in (("", "close"), ("STOP", None), ("permit", None)):
            with self.subTest(cancel=cancel):
                rig = Rig(lease_ms=500)
                rig.position = "home"
                site = rig.start()
                site.receive("", True)
                rig.keys = 16
                rig.run(600)
                self.assertEqual((site.lost, site.goal), (True, None))
                for _ in range(3):
                    site.receive("STOP" if cancel == "STOP" else "", cancel == "permit")
                    rig.run(100)
                rig.keys = 0
                rig.run(200)
                self.assertEqual(site.goal, goal)

    def test_restart_waits_for_the_close_owed_to_a_lost_link(self):
        rig = Rig(lease_ms=500)
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        rig.keys = 16
        rig.run(600)
        self.assertEqual((site.receive("RESTART", False), site.restart), ("busy", False))
        site.receive("STOP", False)
        self.assertEqual((site.receive("RESTART", False), site.restart), ("ok", True))

    def test_lost_inputs_cut_the_soft_stop_after_a_fault(self):
        rig = Rig(stall_ms=300)
        site = rig.start()
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        rig.run(300, (6000, 0))
        self.assertEqual((site.fault, site.drive.stopping), ("az_no_pulses", True))
        self.assertGreater(site.drive.outputs()[ROT], 0)
        rig.run(10, (6000, 0), raw=False)
        self.assertEqual(site.drive.outputs(), (0, 0))

    def test_lost_inputs_take_back_home_until_two_fresh_plate_readings(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        rig.run(10, raw=False)
        rig.position = "away"
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.run(10)
        self.assertEqual((site.docked, site.drive.axis), (False, None))
        rig.run(400)
        self.assertEqual((site.shut_lost, site.goal, site.drive.axis), ("away", None, None))

    def test_rot_connected_dwells_again_after_lost_inputs(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.run(10, raw=False)
        rig.run(10)
        self.assertEqual(site.receive("HOME", True), "rot_disconnected")
        rig.run(100)
        self.assertEqual(site.receive("HOME", True), "ok")

    def test_close_refused_for_an_axis_off_the_board_is_not_kept(self):
        for vm in (12000, 0):
            with self.subTest(vm=vm):
                rig = Rig()
                rig.position = "away"
                site = rig.start()
                site.receive("", True)
                rig.rot = False
                rig.run(100, vm=vm)
                self.assertEqual(site.receive("CLOSE", True), "rot_disconnected")
                rig.rot = True
                rig.run(300, vm=vm)
                rig.run(300)
                self.assertIsNone(site.goal)

    def test_driver_flag_needs_two_high_reads_in_a_row(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(300, (6000, 0), moving=True)
        for flag in (DRIVER_FLAG | DRIVER_CAPTURED, 0, DRIVER_FLAG):
            rig.flag = flag
            rig.run(10, moving=True)
        self.assertEqual((site.fault, site.drive.axis), ("", ROT))

    def test_frames_without_permission_leave_the_boot_close_counting(self):
        rig = Rig(Store(open=1), boot_close_ms=60000, boot_warn_ms=10000)
        rig.position = "home"
        site = rig.run(1000)
        for _ in range(128):
            site.receive("", False)
            rig.run(500)
        self.assertTrue(site.buzzer(rig.now))

    def test_stuck_pendant_key_times_out_without_a_latched_fault(self):
        rig = Rig(rotate_timeout_ms=2000)
        site = rig.start()
        site.receive("", True)
        rig.now += 490
        rig.run(10)
        self.assertEqual((site.fault, site.glitch), ("", "loop_delay"))
        rig.run(300)
        rig.keys = 1
        rig.run(50)
        rig.serve(lambda: site.glitch == "goal_timeout", 3000, (6000, 0), moving=True)
        self.assertEqual((site.fault, site.glitch, site.goal), ("", "goal_timeout", None))
        rig.keys = 0
        rig.run(300)
        rig.position = "home"
        rig.run(100)
        self.assertEqual(site.receive("CLOSE", True), "ok")

    def test_pendant_close_does_nothing_while_b5_is_held(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        rig.keys = 16
        rig.run(100)
        rig.keys = 16 | 8
        rig.run(100)
        self.assertEqual((site.goal, site.drive.axis), (None, None))

    def test_held_b5_refuses_every_server_motion(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        rig.keys = 16
        rig.run(100)
        for command in ("HOME", "AZ 90", "OPEN", "CLOSE"):
            self.assertEqual(site.receive(command, True), "local_stop")

    def test_b5_held_through_a_supply_loss_is_ignored_after_the_return(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        rig.keys = 16
        rig.run(500, vm=0)
        rig.run(3500)
        rig.keys = 0
        rig.run(100)
        self.assertEqual((site.goal, site.fault), (None, ""))

    def test_hot_rotation_rests_and_waits_for_a_new_command(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(120)
        started = rig.now
        rig.serve(lambda: site.drive.hot[ROT], 20000, (13900, 0), moving=True)
        self.assertAlmostEqual((rig.now - started) / 1000, 16.0, delta=0.1)
        self.assertGreaterEqual(site.drive.duty, 99)
        rig.serve(lambda: site.drive.axis is None, 2000, (13900, 0), moving=True)
        self.assertLessEqual(site.drive.tj[ROT], 125)
        status = site.snapshot()
        self.assertEqual(
            (site.goal, site.manual, site.fault, status["pause"]), (None, None, "", "thermal")
        )
        self.assertGreater(status["resume_ms"], 0)
        self.assertEqual(site.receive("HOME", True), "thermal")
        rig.keys = 0
        rig.run(100)
        rig.keys = 1
        rig.run(1000)
        self.assertEqual(site.drive.outputs(), (0, 0))
        rig.keys = 0
        rig.serve(lambda: not site.drive.hot[ROT], 10000)
        rig.keys = 1
        rig.run(200)
        self.assertGreater(site.drive.outputs()[ROT], 0)

    def test_close_runs_while_rotation_rests(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        site.drive.tab[ROT] = 80.0
        rig.run(10)
        self.assertEqual(site.receive("HOME", True), "thermal")
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.run(70)
        self.assertIs(site.drive.axis, SHUT)
        rig.run(1200, (0, -2500))
        site.receive("", True)
        rig.position = "closed"
        rig.run(900)
        self.assertEqual((site.shutter, site.fault), ("closed", ""))

    def test_close_waits_for_a_hot_rotation_then_seeks_home(self):
        rig = Rig()
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        site.drive.tab[ROT] = 80.0
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.run(2000)
        site.receive("", True)
        self.assertEqual((site.goal, site.drive.axis), ("close", None))
        rig.serve(lambda: not site.drive.hot[ROT], 10000)
        rig.run(10)
        self.assertIs(site.drive.axis, ROT)

    def test_resting_close_stays_off_the_goal_timer_and_warns_before_moving_again(self):
        rig = Rig(
            pre_move_ms=300, seek_timeout_ms=10000, seek_step_ticks=44, shutter_timeout_ms=2000
        )
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.serve(lambda: site.drive.axis == ROT, 1000)
        site.drive.tab[ROT] = 90.0
        rig.run(10)
        self.assertEqual((site.drive.axis, site.drive.hot[ROT]), (None, True))
        rested = rig.now
        rig.serve(lambda: not site.drive.hot[ROT], 15000)
        self.assertGreater(rig.now - rested, 10000)
        rig.run(10)
        self.assertEqual((site.goal, site.drive.axis, site.fault), ("close", None, ""))
        self.assertTrue(site.buzzer(rig.now))
        rig.run(300)
        self.assertIs(site.drive.axis, ROT)

    def test_slow_rotation_at_full_duty_warns_without_stopping(self):
        for per_volt, notes in ((10, []), (20, ["rot_slow"])):
            with self.subTest(per_volt=per_volt):
                rig = Rig(rot_deg_s_per_v=per_volt)
                site = rig.start()
                site.receive("", True)
                rig.keys = 1
                rig.run(120)
                rig.serve(lambda: site.rot_pace, 8000, (6000, 0), moving=True)
                status = site.snapshot()
                self.assertEqual((status["notes"], site.fault, site.drive.axis), (notes, "", ROT))
                self.assertEqual(
                    status["rot_pace"], dict(deg_s=100.0, current_ma=6000, vm_mv=12000)
                )

    def test_rotation_pace_skips_the_first_full_duty_window(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(120)
        rig.serve(lambda: site.drive.duty == 100, 3000, (6000, 0), moving=True)
        rig.run(1000, (6000, 0))
        rig.serve(lambda: site.rot_pace, 4000, (6000, 0), moving=True)
        self.assertEqual((site.snapshot()["notes"], site.fault), ([], ""))

    def test_driver_flag_with_the_current_gone_stops_as_a_self_shutdown(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(300, (6000, 0), moving=True)
        rig.flag = DRIVER_FLAG | DRIVER_CAPTURED
        rig.run(10)
        flagged = rig.now
        self.assertEqual(site.fault, "")
        rig.flag = DRIVER_FLAG
        rig.run(10)
        self.assertEqual((site.fault, site.drive.outputs()), ("driver_shutdown", (0, 0)))
        self.assertEqual(
            site.snapshot()["driver_flag"], dict(at_ms=flagged, current_ma=(0, 0), vm_mv=12000)
        )

    def test_driver_flag_with_load_current_or_a_lone_pulse_is_only_recorded(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(300, (6000, 0), moving=True)
        rig.flag = DRIVER_FLAG
        rig.run(20, (14000, 0), moving=True)
        rig.flag = DRIVER_CAPTURED
        rig.run(10, moving=True)
        rig.flag = 0
        rig.run(10, moving=True)
        self.assertEqual((site.fault, site.drive.axis), ("", ROT))
        self.assertEqual(site.snapshot()["driver_flag"]["at_ms"], rig.now - 10)

    def test_driver_flag_keeps_the_current_and_vm_of_its_rise(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(300, (6000, 0), moving=True)
        rig.flag = DRIVER_FLAG | DRIVER_CAPTURED
        rig.run(10, (14000, 0), moving=True)
        risen = rig.now
        rig.flag = DRIVER_FLAG
        rig.run(40, (9000, 0), vm=11000, moving=True)
        self.assertEqual(
            site.snapshot()["driver_flag"], dict(at_ms=risen, current_ma=(14000, 0), vm_mv=12000)
        )

    def test_ntc_seeds_the_heat_model_and_warns_when_it_reads_hotter(self):
        rig = Rig()
        site = rig.site
        site.drive = Drive(site.cfg)
        rig.samples = [(0, ntc_mv(80)), (1, ntc_mv(25))]
        rig.run(20)
        self.assertEqual(site.drive.hot, [False, False])
        self.assertAlmostEqual(site.drive.tab[ROT], 30, delta=0.5)
        self.assertEqual(site.snapshot()["notes"], [])
        rig.samples = [(0, ntc_mv(95))]
        rig.run(10)
        self.assertEqual(site.snapshot()["notes"], ["heat_rot"])
        self.assertAlmostEqual(site.drive.tab[ROT], 30, delta=0.5)

    def test_failed_ntc_keeps_the_restart_guess_and_is_reported(self):
        rig = Rig()
        site = rig.site
        site.drive = Drive(site.cfg)
        rig.samples = [(0, 3100), (1, 143)]
        rig.run(20)
        status = site.snapshot()
        self.assertEqual(site.drive.hot, [True, True])
        self.assertEqual(
            (status["notes"], status["ntc_c"]), (["ntc_rot", "ntc_shut"], [None, None])
        )
        self.assertGreater(status["resume_ms"], 6000)

    def test_first_valid_ntc_reading_seeds_the_heat_model(self):
        rig = Rig()
        site = rig.site
        site.drive = Drive(site.cfg)
        rig.samples = [(0, 3100), (1, ntc_mv(25)), (0, ntc_mv(25))]
        rig.run(30)
        self.assertEqual(site.drive.hot, [False, False])

    def test_ntc_valid_only_after_a_run_leaves_the_heat_model_alone(self):
        rig = Rig()
        site = rig.site
        site.drive = Drive(site.cfg)
        rig.samples = [(0, 3100), (1, ntc_mv(25))]
        rig.run(7000)
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(3000, (14000, 0), moving=True)
        warm = site.drive.tab[ROT]
        rig.samples = [(0, ntc_mv(25))]
        rig.run(10, (14000, 0), moving=True)
        self.assertEqual(round(site.ntc[ROT]), 25)
        self.assertGreaterEqual(site.drive.tab[ROT], warm)

    def test_failed_watchdog_channel_forbids_motion_with_the_reason(self):
        rig = Rig()
        rig.position = "home"
        site = rig.site
        site.guard = Guard(site.cfg)
        rig.inhibit = True
        rig.samples = [(2, 300), (3, 2700)] * 40
        rig.run(800)
        site.receive("", True)
        self.assertEqual((site.fault, site.snapshot()["watchdog"]), ("watchdog_wd2",) * 2)
        self.assertEqual(site.receive("CLOSE", True), "fault")
        self.assertFalse(site.clock_on)

    def test_watchdog_check_repeats_at_rest_and_holds_motion_meanwhile(self):
        rig = Rig(wd_test_every_ms=60000)
        rig.position = "home"
        site = rig.start()
        rig.run(56000)
        self.assertTrue(site.clock_on)
        rig.run(500)
        self.assertEqual((site.guard.phase, site.clock_on, site.off_level), (2, False, 0))
        rig.samples = [(2, 2700), (3, 2700)] * 10 + [(2, 300), (3, 300)] * 5
        rig.inhibit = True
        rig.run(300)
        self.assertEqual(site.guard.phase, 3)
        site.receive("", True)
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.inhibit = False
        rig.run(100)
        self.assertTrue(site.wdi.ready(rig.now))
        self.assertEqual((site.goal, site.drive.axis), ("close", None))

    def test_watchdog_check_starts_over_after_a_late_cycle_a_lost_expander_or_no_supply(self):
        for upset in ("late", "expander", "supply"):
            with self.subTest(upset=upset):
                rig = Rig()
                site = rig.start()
                site.guard.begin(rig.now, 2)
                rig.run(100)
                rig.now += 11 * (upset == "late")
                rig.run(10, vm=0 if upset == "supply" else 12000, raw=upset != "expander")
                self.assertEqual(
                    (site.guard.phase, site.guard.since, site.guard.fault), (0, rig.now, "")
                )

    def test_disconnected_rotation_refuses_commands_and_drops_queued_goals(self):
        rig = Rig(pre_move_ms=300)
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        rig.rot = False
        rig.run(10)
        self.assertEqual(site.snapshot()["panel"], dict(state="disconnected", rot=False, shut=True))
        for command in ("HOME", "AZ 10", "CLOSE"):
            self.assertEqual(site.receive(command, True), "rot_disconnected")
        rig.rot = True
        rig.run(90)
        self.assertEqual(site.receive("HOME", True), "rot_disconnected")
        rig.position = "home"
        rig.run(400)
        site.receive("", True)
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.run(100)
        rig.rot = False
        rig.run(10 + site.cfg["debounce_ms"])
        self.assertEqual((site.goal, site.close_owed), (None, False))

    def test_one_noisy_rotation_sample_does_not_drop_the_owed_close(self):
        rig = Rig()
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        for settling in (False, True):
            with self.subTest(settling=settling):
                rig.run(10, raw=not settling)
                rig.run(10)
                self.assertEqual(site.receive("", False), "")
                rig.rot = False
                rig.run(10)
                self.assertIsNone(site.goal)
                rig.rot = True
                rig.run(500)
                self.assertEqual(site.goal, "close")
                site.receive("STOP", True)
                rig.run(500)

    def test_two_noisy_rotation_samples_around_a_lost_expander_keep_the_owed_close(self):
        rig = Rig()
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        rig.run(10)
        site.receive("", False)
        rig.rot = False
        rig.run(10)
        rig.run(500, raw=False)
        rig.run(20)
        rig.rot = True
        rig.run(500)
        self.assertEqual(site.goal, "close")

    def test_rotation_link_is_read_only_with_the_bridge_stopped(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.rot = False
        rig.run(300, (6000, 0), moving=True)
        self.assertTrue(site.rot_ready)
        self.assertGreater(site.drive.outputs()[ROT], 0)

    def test_shutter_selector_off_the_board_is_seen_at_home(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.position = "away"
        rig.run(400)
        self.assertEqual(
            (site.snapshot()["panel"]["state"], site.shutter), ("disconnected", "unknown")
        )
        self.assertEqual(site.receive("CLOSE", True), "shut_disconnected")
        self.assertEqual(site.receive("OPEN", True), "shut_disconnected")
        rig.position = "home"
        rig.run(400)
        self.assertEqual(site.snapshot()["panel"]["state"], "confirmed")
        self.assertEqual(site.receive("CLOSE", True), "ok")

    def test_shutter_without_current_rests_until_the_plates_change_or_all_stop_or_its_time(self):
        for cause, rest_ms, vm in (("plates", 400, 12000), ("stop", 10, 0), ("time", 60000, 12000)):
            with self.subTest(cause=cause):
                rig = Rig()
                rig.position = "home"
                site = rig.start()
                site.receive("", True)
                self.assertEqual(site.receive("CLOSE", True), "ok")
                rig.serve(lambda: site.drive.axis is None and not site.goal, 3000)
                self.assertEqual((site.fault, site.snapshot()["panel"]["shut"]), ("", False))
                rig.run(400)
                self.assertEqual(site.receive("OPEN", True), "shut_disconnected")
                rig.run(400)
                self.assertIsNone(site.goal)
                rig.position = "away" if cause == "plates" else "home"
                rig.run(rest_ms, vm=vm)
                rig.position = "home"
                rig.run(400)
                self.assertEqual(site.goal, "close")

    def test_close_rests_after_five_tries_since_the_last_closed_reading(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        for tries in (3, 5):
            rig.position = "home"
            rig.run(400)
            self.assertEqual(site.receive("CLOSE", True), "ok")
            for _ in range(tries):
                rig.serve(lambda: site.drive.axis == SHUT, 1000)
                self.assertEqual(site.drive.axis, SHUT)
                rig.run(100, (0, -2000))
                rig.run(300)
            if tries == 3:
                rig.position = "closed"
                rig.serve(lambda: site.closed() and not site.goal, 2000)
        for position in ("home", "away", "home"):
            rig.position = position
            rig.run(800)
            self.assertEqual((site.goal, site.fault), (None, ""))
        rig.serve(lambda: site.goal, 60000)
        self.assertEqual(site.goal, "close")

    def test_fifth_try_without_current_rests_once(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        self.assertEqual(site.receive("CLOSE", True), "ok")
        for current in (2000, 2000, 2000, 2000, 0):
            rig.serve(lambda: site.drive.axis == SHUT, 1000)
            rig.run(100, (0, -current))
            rig.run(300)
        rig.serve(lambda: site.shut_lost, 2000)
        rested = rig.now
        rig.serve(lambda: site.drive.axis == SHUT, 70000)
        self.assertEqual(site.drive.axis, SHUT)
        self.assertGreaterEqual(rig.now - rested, site.cfg["shutter_retry_ms"])

    def test_overcurrent_at_the_start_of_a_close_latches_on_repetition(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        self.assertEqual(site.receive("CLOSE", True), "ok")
        for fault in ("", "overcurrent"):
            rig.serve(lambda: site.drive.axis == SHUT, 1000)
            rig.run(20, (0, -12000))
            self.assertEqual(
                (site.drive.axis, site.fault, site.glitch), (None, fault, "overcurrent")
            )

    def test_overcurrent_while_opening_latches_though_a_close_was_just_asked(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.run(50)
        self.assertEqual(site.receive("OPEN", True), "ok")
        rig.serve(lambda: site.drive.axis == SHUT, 500)
        rig.run(60, (0, 3000))
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.run(10, (0, 12000))
        self.assertEqual(site.fault, "overcurrent")

    def test_close_asked_while_the_plates_are_lost_waits_for_them(self):
        for hand in (False, True):
            with self.subTest(hand=hand):
                rig = Rig()
                rig.position = "home"
                site = rig.start()
                site.receive("", True)
                rig.position = "away"
                rig.run(400)
                self.assertEqual(site.receive("CLOSE", True), "shut_disconnected")
                if hand:
                    rig.run(10, vm=0)
                rig.run(800)
                self.assertEqual(site.receive("CLOSE", True), "shut_disconnected")
                self.assertEqual((site.goal, site.drive.axis), (None, None))
                rig.position = "home"
                rig.run(400)
                self.assertEqual(site.goal, None if hand else "close")

    def test_dome_turned_by_hand_is_rechecked_at_home_before_server_commands(self):
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.position = "away"
        rig.run(300, hand=1)
        self.assertEqual((site.by_hand, rig.memory["hand"], site.goal), (True, 1, None))
        self.assertEqual(site.receive("AZ 90", True), "recheck")
        self.assertEqual(site.snapshot()["panel"]["state"], "recheck")
        rig.run(250)
        self.assertEqual(site.goal, "home")
        rig.serve(lambda: site.drive.axis == ROT, 1000)
        self.assertEqual((site.drive.direction, site.snapshot()["az"]), (1, None))
        rig.run(150, (3000, 0), moving=True)
        rig.position = "closed"
        rig.serve(lambda: not site.goal, 3000)
        status = site.snapshot()
        self.assertEqual((site.by_hand, rig.memory["hand"]), (False, 0))
        self.assertEqual(status["panel"]["state"], "confirmed")
        self.assertGreater(rig.total, 30)
        self.assertEqual(status["position"]["correction_deg"], round(delta(rig.total), 1))
        site.receive("", True)
        self.assertEqual(site.receive("AZ 90", True), "ok")

    def test_edges_while_the_dome_coasts_after_a_restart_are_not_a_hand_turn(self):
        rig = Rig()
        site = rig.run(150, hand=1)
        rig.run(400)
        self.assertFalse(site.by_hand)
        rig.run(20, hand=1)
        self.assertFalse(site.by_hand)
        rig.run(20, hand=1)
        self.assertTrue(site.by_hand)

    def test_hand_turn_that_starts_in_a_pause_is_rechecked_at_home(self):
        rig = Rig()
        site = rig.start()
        site.blocked_ms = 100
        rig.now += 90
        rig.run(10, hand=1)
        site.blocked_ms = 0
        rig.run(30, hand=1)
        rig.run(2000)
        self.assertEqual((site.by_hand, rig.memory["hand"]), (False, 0))

    def test_hand_turn_is_seen_with_one_encoder_phase(self):
        rig = Rig(az_mode="single")
        site = rig.start()
        rig.run(40, hand=1)
        self.assertTrue(site.by_hand)

    def test_stop_or_b5_holds_a_dome_turned_by_hand_until_the_next_command(self):
        for local in (False, True):
            with self.subTest(local=local):
                rig = Rig()
                site = rig.start()
                rig.position = "away"
                rig.keys = 16 * local
                rig.run(40, hand=1)
                self.assertTrue(site.by_hand)
                if local:
                    self.assertEqual(site.receive("AZ 90", True), "local_stop")
                    rig.keys = 0
                else:
                    self.assertEqual(site.receive("STOP", True), "ok")
                rig.serve(lambda: site.goal, 3000)
                for refused in ("PARK", "AZ nonsense", "AZ 360", "AZ nan"):
                    self.assertEqual(site.receive(refused, True), "invalid")
                rig.serve(lambda: site.goal, 3000)
                self.assertIsNone(site.goal)
                self.assertEqual(site.receive("AZ 90", True), "recheck")
                rig.serve(lambda: site.goal, 3000)
                self.assertEqual(site.goal, "home")

    def test_hand_latch_survives_a_restart_and_is_cleared_at_home(self):
        rig = Rig(Store(hand=1))
        rig.position = "home"
        site = rig.run(50)
        self.assertEqual(site.receive("HOME", True), "recheck")
        rig.run(500)
        status = site.snapshot()
        self.assertEqual((site.by_hand, status["position"]["correction_deg"]), (False, None))
        self.assertEqual(rig.memory["hand"], 0)

    def test_close_waits_for_rotation_to_settle_after_a_lost_expander(self):
        rig = Rig(Store(open=1))
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        rig.run(10, raw=False)
        rig.run(20)
        self.assertFalse(site.rot_ready)
        site.receive("", False)
        rig.run(500)
        self.assertEqual(site.goal, "close")

    def test_back_emf_of_a_coasting_dome_does_not_drop_the_close(self):
        rig = Rig(Store(open=1))
        rig.position = "away"
        site = rig.start()
        self.assertEqual(site.receive("AZ 90", False), "unsafe")
        site.receive("", True)
        site.receive("HOME", True)
        rig.serve(lambda: site.drive.axis == ROT, 1000)
        rig.run(300, (6000, 0), moving=True)
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.serve(lambda: site.drive.axis is None, 1000)
        rig.rot = False
        rig.run(site.cfg["coast_ms"] + 200, hand=1)
        self.assertTrue(site.close_owed)
        rig.rot = True
        rig.run(1000)
        self.assertEqual(site.goal, "close")

    def test_plates_are_read_only_with_vm(self):
        rig = Rig()
        site = rig.run(1000, vm=0)
        self.assertEqual((site.docked, site.plates.phase, site.shutter), (False, 0, "unknown"))
        rig.run(400)
        self.assertEqual((site.docked, site.shutter), (True, "closed"))

    def test_open_starts_once_its_mark_is_in_flash_and_is_refused_when_it_is_not(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                stored, failing = dict(open=0), [True] * failed
                memory = Memory(lambda: flash(stored, failing))
                rig = Rig(memory)
                site = rig.start()
                site.receive("", True)
                rig.run(50)
                self.assertEqual(site.receive("OPEN", True), "ok")
                rig.run(400)
                self.assertEqual((site.goal, site.drive.axis, stored["open"]), ("open", None, 0))
                self.assertEqual(site.snapshot()["open_mark"], "clear")
                memory.flush()
                rig.run(10)
                if failed:
                    self.assertEqual((site.goal, site.drive.axis), (None, None))
                    self.assertEqual(site.glitch, "nvs_error")
                    self.assertEqual(site.snapshot()["nvs_error"], -0x1105)
                    failing.clear()
                    self.assertEqual(site.command("OPEN"), "ok")
                    memory.flush()
                rig.run(320)
                self.assertEqual((site.drive.axis, stored["open"]), (SHUT, 1))
                self.assertEqual(site.snapshot()["open_mark"], "set")

    def test_open_starts_only_on_plates_read_after_its_mark_is_in_flash(self):
        for position, lost in (("away", "away"), ("home", None)):
            with self.subTest(position=position):
                memory = Memory(lambda: flash(dict(open=0), []))
                rig = Rig(memory)
                site = rig.start()
                site.receive("", True)
                rig.run(50)
                self.assertEqual(site.receive("OPEN", True), "ok")
                rig.run(400)
                memory.flush()
                rig.position = position
                rig.run(600)
                self.assertEqual((site.drive.axis, site.goal, site.shut_lost), (None, None, lost))

    def test_plates_read_before_a_pause_do_not_start_the_shutter(self):
        rig = Rig()
        rig.position = "home"
        site = rig.start()
        site.receive("", True)
        rig.run(80)
        site.blocked_ms, rig.position = 100, "away"
        rig.now += 90
        rig.run(10)
        site.blocked_ms = 0
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.run(400)
        self.assertEqual((site.drive.axis, site.goal, site.shut_lost), (None, None, "away"))

    def test_reboot_closes_only_a_shutter_this_controller_left_open(self):
        for left_open in (1, 0):
            with self.subTest(left_open=left_open):
                rig = Rig(Store(open=left_open), boot_close_ms=60000, boot_warn_ms=10000)
                rig.position = "home"
                site = rig.run(59990)
                self.assertFalse(site.buzzer(rig.now))
                rig.run(9900)
                self.assertEqual((site.buzzer(rig.now), site.goal), (bool(left_open), None))
                rig.run(200)
                self.assertEqual(site.goal, "close" if left_open else None)
                if left_open:
                    rig.run(1200, (0, -2500))
                    rig.position = "closed"
                    rig.run(900)
                    self.assertEqual(
                        (site.shutter, site.goal, rig.memory["open"]), ("closed", None, 0)
                    )

    def test_missing_open_mark_reads_as_possibly_open_and_closes_after_the_boot_wait(self):
        rig = Rig(Store(), boot_close_ms=60000, boot_warn_ms=10000)
        rig.position = "home"
        site = rig.run(1000)
        self.assertEqual(site.snapshot()["open_mark"], "unknown")
        rig.run(69100)
        self.assertEqual(site.goal, "close")
        rig.run(1200, (0, -2500))
        rig.position = "closed"
        rig.run(900)
        self.assertEqual((site.shutter, rig.memory["open"]), ("closed", 0))
        self.assertEqual(site.snapshot()["open_mark"], "clear")

    def test_b5_during_the_boot_warning_cancels_and_counts_again(self):
        rig = Rig(Store(open=1), boot_close_ms=60000, boot_warn_ms=10000)
        rig.position = "home"
        site = rig.run(65000)
        self.assertTrue(site.buzzer(rig.now))
        rig.keys = 16
        rig.run(100)
        rig.keys = 0
        rig.run(100)
        self.assertFalse(site.buzzer(rig.now))
        rig.run(69000)
        self.assertIsNone(site.goal)
        rig.run(1100)
        self.assertEqual(site.goal, "close")

    def test_interrupted_boot_close_counts_again(self):
        for interrupt in ("B5", "ALL STOP", "watchdog"):
            with self.subTest(interrupt=interrupt):
                rig = Rig(Store(open=1), boot_close_ms=60000, boot_warn_ms=10000)
                rig.position = "home"
                site = rig.run(70100)
                self.assertIs(site.drive.axis, SHUT)
                if interrupt == "B5":
                    rig.keys = 16
                    rig.run(100)
                    rig.keys = 0
                elif interrupt == "watchdog":
                    rig.inhibit = True
                    rig.run(100)
                    rig.inhibit = False
                else:
                    rig.run(100, vm=0)
                rig.run(500)
                self.assertEqual((site.goal, site.drive.axis, site.fault), (None, None, ""))
                rig.run(68000)
                self.assertIsNone(site.goal)
                rig.run(2000)
                self.assertEqual(site.goal, "close")

    def test_boot_close_cut_short_is_repeated_at_once(self):
        for ms, current, glitch in ((3000, 4000, "close_unconfirmed"), (10, 12000, "overcurrent")):
            with self.subTest(glitch=glitch):
                rig = Rig(Store(open=1), boot_close_ms=60000, boot_warn_ms=10000)
                rig.position = "home"
                site = rig.run(70000)
                while site.drive.axis is None:
                    rig.run(10)
                rig.run(ms, (0, -current))
                rig.serve(lambda: site.glitch, 3000)
                self.assertEqual((site.glitch, site.fault), (glitch, ""))
                rig.run(1000)
                self.assertEqual(site.goal, "close")

    def test_boot_close_refused_without_vm_counts_again(self):
        rig = Rig(Store(open=1), boot_close_ms=60000, boot_warn_ms=10000)
        rig.position = "home"
        site = rig.run(1000)
        rig.run(70000, vm=0)
        rig.run(1000)
        self.assertIsNone(site.goal)
        rig.run(69000)
        self.assertEqual(site.goal, "close")

    def test_server_frames_hold_off_the_boot_close_and_their_loss_closes_at_once(self):
        rig = Rig(Store(open=1), boot_close_ms=60000, boot_warn_ms=10000)
        rig.position = "home"
        site = rig.run(1000)
        rig.serve(lambda: site.goal, 100000)
        self.assertEqual((site.goal, site.buzzer(rig.now)), (None, False))
        rig.run(2100)
        self.assertEqual(site.goal, "close")

    def test_boot_close_leaves_a_latched_fault_alone(self):
        rig = Rig(Store(open=1), boot_close_ms=60000, boot_warn_ms=10000)
        rig.position = "home"
        site = rig.run(1000, (1500, 0))
        self.assertEqual(site.fault, "current_sensor")
        rig.run(70000)
        self.assertEqual((site.goal, site.buzzer(rig.now), rig.memory["open"]), (None, False, 1))

    def test_boot_close_needs_an_accepted_board(self):
        rig = Rig(Store(open=1), boot_close_ms=60000, boot_warn_ms=10000, bench_verified=False)
        rig.position = "home"
        self.assertIsNone(rig.run(71000).goal)

    def test_restart_waits_for_rest_and_is_taken_in_a_fault(self):
        rig = Rig(pre_move_ms=300)
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        self.assertEqual(site.receive("CLOSE", True), "ok")
        rig.run(10)
        self.assertEqual((site.goal, site.drive.axis), ("close", None))
        self.assertEqual((site.receive("RESTART", True), site.restart), ("busy", False))
        rig = Rig()
        site = rig.start()
        site.receive("", True)
        rig.keys = 1
        rig.run(50)
        rig.run(200, (6000, 0), moving=True)
        self.assertEqual((site.receive("RESTART", True), site.restart), ("busy", False))
        rig.keys = 0
        rig.serve(lambda: site.manual is None, 500, (6000, 0), True)
        self.assertEqual((site.manual, site.drive.stopping), (None, True))
        self.assertEqual((site.receive("RESTART", True), site.restart), ("busy", False))
        rig.serve(lambda: site.drive.axis is None, 1000)
        self.assertEqual((site.receive("RESTART", True), site.restart), ("busy", False))
        rig.serve(lambda: rig.now >= site.drive.coast_until, 1000)
        self.assertEqual((site.receive("RESTART", True), site.restart), ("ok", True))
        self.assertEqual((site.receive("", False), site.goal), ("busy", None))
        self.assertEqual(site.receive("HOME", True), "busy")
        rig = Rig()
        rig.position = "away"
        site = rig.start()
        site.receive("", True)
        rig.keys = 16
        rig.run(100)
        self.assertEqual(site.receive("CLOSE", True), "local_stop")
        self.assertEqual((site.receive("RESTART", True), site.restart), ("busy", False))
        rig.run(1000, (1500, 0))
        self.assertEqual((site.fault, site.close_owed), ("current_sensor", True))
        self.assertEqual((site.receive("RESTART", True), site.restart), ("ok", True))

    def test_latched_fault_is_stored_once_and_shown_after_the_next_start(self):
        memory = Store(open=0)
        writes = []
        memory.set_text = lambda key, value: writes.append((key, value))
        site = Rig(memory).site
        for error in ("current_sensor", "current_sensor", "overcurrent"):
            site.fail(error)
        self.assertEqual(writes, [("fault", "current_sensor")])
        site = Rig(Store(fault="driver_shutdown")).run(10)
        self.assertEqual((site.fault, site.snapshot()["last_fault"]), ("", "driver_shutdown"))


class ServiceTests(unittest.TestCase):
    def test_boot_idle_and_bridge_exercise_requires_command_and_wdi(self):
        service = Service(calibration())
        cold(service.drive)
        service.step(0, IDLE, 0, NO_EDGES, 0, False, None)
        self.assertEqual(service.snapshot()["drive"], (0, 0))
        self.assertEqual(service.command("drive cw 30 1000", 0), "wdi_not_ready")
        service.command("wdi on", 0)
        service.wdi.step(0, True)
        self.assertEqual(service.command("drive cw 30 1000", 200), "ok")
        self.assertEqual(service.command("drive close 5 400", 201), "busy_or_fault")
        self.assertEqual(service.command("wdi high", 210), "ok")
        self.assertEqual(service.drive.outputs(), (0, 0))

    def test_bench_status_shows_each_diagnostic_channel(self):
        service = Service(calibration())
        for now, sample in enumerate(((0, 1650), (2, 2700), (3, 300))):
            service.step(now, IDLE, 0, NO_EDGES, 0, False, sample)
        self.assertEqual(
            service.snapshot()["diag_mv"], dict(ntc_rot=1650, ntc_shut=None, wd1=2700, wd2=300)
        )

    def test_shut_signal_exercise_with_removed_f2(self):
        service = Service(calibration())
        service.command("wdi on", 0)
        service.wdi.step(0, True)
        service.step(200, IDLE, None, NO_EDGES, 0, False, None)
        self.assertEqual(service.command("signals close 45 100", 200), "open_all_stop")
        service.step(205, (0, *IDLE[1:]), None, NO_EDGES, 0, False, None)
        self.assertEqual(service.command("signals close 45 100", 205), "ok")
        self.assertEqual(service.step(215, (0, *IDLE[1:]), None, NO_EDGES, 0, False, None), (0, -1))

    def test_plate_poll_needs_vm_from_start_to_end(self):
        service = Service(calibration())
        for vm in (0, 15000):
            service.step(0, (vm, *IDLE[1:]), 0, NO_EDGES, 200, False, None)
            self.assertEqual(service.command("plates", 0), "vm_range")
        service.step(5, IDLE, 0, NO_EDGES, 200, False, None)
        self.assertIn("pending", service.command("plates", 5))
        service.step(10, (0, *IDLE[1:]), 0, NO_EDGES, 200, False, None)
        self.assertEqual((service.probing, service.plates.state), (False, "invalid"))

    def test_plate_poll_aborts_on_button_press(self):
        service = Service(calibration())
        service.step(0, IDLE, 0, NO_EDGES, 200, False, None)
        self.assertIn("pending", service.command("plates", 0))
        service.step(10, IDLE, 1, NO_EDGES, 200, False, None)
        self.assertFalse(service.probing)
        self.assertEqual(service.plates.state, "invalid")

    def test_b5_held_refuses_and_stops_a_bench_drive_and_the_plates(self):
        service = Service(calibration())
        cold(service.drive)
        service.command("wdi on", 0)
        service.wdi.step(0, True)
        service.step(180, IDLE, 16, NO_EDGES, 200, False, None)
        self.assertEqual(
            (service.command("drive cw 30 1000", 180), service.command("plates", 180)),
            ("supply_or_pendant", "busy"),
        )
        service.step(185, IDLE, 0, NO_EDGES, 200, False, None)
        self.assertIn("pending", service.command("plates", 185))
        service.step(190, IDLE, 16, NO_EDGES, 200, False, None)
        self.assertFalse(service.probing)
        self.assertEqual(service.command("drive cw 30 1000", 190), "supply_or_pendant")
        service.step(195, IDLE, 0, NO_EDGES, 200, False, None)
        self.assertEqual(service.command("drive cw 30 1000", 195), "ok")
        service.step(205, IDLE, 16, NO_EDGES, 200, False, None)
        self.assertEqual(service.step(215, IDLE, 16, NO_EDGES, 200, False, None), (0, 0))

    def test_load_test_lease_requires_periodic_local_hold(self):
        service = Service(calibration())
        cold(service.drive)
        service.command("wdi on", 0)
        service.wdi.step(0, True)
        service.step(180, IDLE, 0, NO_EDGES, 0, False, None)
        self.assertEqual(service.command("drive cw 30 5000", 180), "ok")
        self.assertEqual(service.command("hold", 181), "ok")
        self.assertEqual(service.timeout, 5181)
        self.assertEqual(service.command("hold", 5181), "idle_or_stopping")

    def test_watchdog_scope_test_keeps_mcu_enable_until_vm_returns(self):
        service = Service(calibration())
        vm_off = (0, *IDLE[1:])
        service.command("wdi on", 0)
        service.wdi.step(0, True)
        service.step(180, vm_off, None, NO_EDGES, 0, False, None)
        self.assertEqual(service.command("freeze high", 180), "signals_required")
        self.assertEqual(service.command("signals cw 20 2000", 180), "ok")
        self.assertEqual(service.step(190, vm_off, None, NO_EDGES, 0, False, None), (1, 0))
        self.assertEqual(service.command("freeze high", 191), "ok")
        self.assertEqual(service.wdi.step(191, service.clock_on, service.off_level), 1)
        self.assertEqual(service.step(200, vm_off, None, NO_EDGES, 0, False, None), (1, 0))
        self.assertEqual(service.command("wdi on", 201), "off_first")
        self.assertEqual(service.step(210, IDLE, None, NO_EDGES, 0, False, None), (0, 0))
        self.assertEqual(service.drive.error, "unexpected_vm")

    def test_load_test_rests_a_hot_bridge(self):
        service = Service(calibration())
        cold(service.drive)
        service.command("wdi on", 0)
        service.wdi.step(0, True)
        service.step(180, IDLE, 0, NO_EDGES, 0, False, None)
        self.assertEqual(service.command("drive cw 30 5000", 180), "ok")
        for t in range(190, 18190, 10):
            if t % 3000 == 0:
                service.command("hold", t)
            amps = (13900, 0) if service.drive.axis is not None else (0, 0)
            service.step(t, (12000, amps, amps, IDLE[3], True), 0, NO_EDGES, 0, False, None)
            if t == 15500:
                self.assertEqual(service.drive.outputs(), (30, 0))
        self.assertEqual(service.drive.outputs(), (0, 0))
        self.assertGreater(service.snapshot()["resume_ms"], 0)
        self.assertEqual(service.command("drive cw 30 1000", 18190), "thermal")

    def test_load_test_stops_when_the_watchdog_drops_the_bridges(self):
        service = Service(calibration())
        cold(service.drive)
        service.command("wdi on", 0)
        service.wdi.step(0, True)
        service.step(180, IDLE, 0, NO_EDGES, 0, False, None)
        self.assertEqual(service.command("drive cw 30 5000", 180), "ok")
        self.assertEqual(service.step(190, IDLE, 0, NO_EDGES, 0, False, None), (1, 0))
        self.assertEqual(service.step(200, IDLE, 0, NO_EDGES, 0, True, None), (0, 0))
        self.assertEqual(service.snapshot()["fault"], "drive_inhibited")
        self.assertTrue(service.snapshot()["inhibit"])


class TransportTests(unittest.TestCase):
    def test_line_bounds_and_fragmentation(self):
        lines = Lines(5)
        self.assertEqual(lines.feed(b"spo"), [])
        self.assertEqual(lines.feed(b"ol\nlonger\nSTOP\n"), [b"spool", b"STOP"])
        self.assertEqual(lines.feed(b"xx\x03x\n"), [])
        self.assertTrue(lines.interrupt)

    def test_existing_usb_protocol_carries_the_new_status(self):
        rig = Rig()
        site = rig.start()
        proto = Framed(None, None)
        self.assertIsNotNone(proto.request(site, frame("12345678,0,0,").rstrip()))
        reply = proto.request(site, frame("12345678,1,0,STOP").rstrip())
        self.assertIsNotNone(reply)
        result = json.loads(decode(reply))
        self.assertEqual(result["reply"], "ok")
        self.assertEqual((result["fault"], result["watchdog"]), ("", "ok"))

    def test_audiostar_uart_forwards_bytes_both_ways(self):
        commands, replies = [], []
        uart = SimpleNamespace(
            write=lambda packet: commands.append(packet) or len(packet),
            any=lambda: len(replies[0]) if replies else 0,
            read=lambda _: replies.pop(0),
        )
        requests, received = [b":GR#"], []
        stream = SimpleNamespace(
            epoch=1,
            connected=True,
            read=lambda _: requests.pop(0) if requests else b"",
            send=lambda data: received.append(data) or True,
        )
        audio = AudioStar(uart, 9600)
        audio.poll(stream, 0)
        replies.append(b"12:34:56#")
        audio.poll(stream, 10)
        self.assertEqual(commands, [b":GR#"])
        self.assertEqual(received, [b"12:34:56#"])

    def test_existing_lan_protocol_rejects_expired_move(self):
        rig = Rig()
        site = rig.start()
        clock = SimpleNamespace(ticks_ms=lambda: rig.now, ticks_diff=lambda a, b: a - b)
        proto = Framed(clock, lambda _: b"1234", "ff00000000000001")
        start = json.loads(decode(proto.request(site, frame("12345678,0,0,"))))
        self.assertEqual(start["board_id"], "ff00000000000001")
        payload = frame("12345678,1,1," + start["token"] + ",HOME")
        rig.now += 1600
        self.assertIsNone(proto.request(site, payload))
        self.assertIsNone(site.goal)

    def test_lan_connection_without_a_valid_frame_for_three_minutes_is_closed(self):
        rig = Rig()
        site = rig.start()
        clock = SimpleNamespace(ticks_ms=lambda: rig.now, ticks_diff=lambda a, b: a - b)
        proto = Framed(clock, lambda _: b"1234", "ff00000000000001")
        incoming, closed = [], []
        channel = SimpleNamespace(
            epoch=1,
            read=lambda _: incoming.pop(0) if incoming else b"",
            send=lambda _: True,
            close=lambda: closed.append(True),
        )
        for now, data in ((0, b""), (1000, b"noise\n"), (179990, b"")):
            incoming.append(data)
            proto.poll(channel, site, now)
            proto.reset()
        self.assertEqual(closed, [])
        proto.poll(channel, site, 180000)
        self.assertEqual(closed, [True])
        channel.epoch = 3
        incoming.append(frame("12345678,0,0,"))
        for now in (181000, 181010, 360990):
            proto.poll(channel, site, now)
        self.assertEqual((closed, site.server_seen), ([True], True))
        proto.poll(channel, site, 361000)
        self.assertEqual((closed, site.server_seen), ([True, True], False))

    def test_w5500_poll_rejects_wrong_peer_and_moves_data_across_ring_boundary(self):
        regs = {}

        def write(block, address, data):
            for index, byte in enumerate(data):
                regs[block, address + index] = byte

        def read(block, address, length):
            return bytes(regs.get((block, address + index), 0) for index in range(length))

        chip = SimpleNamespace(write=write, read=read, peer=b"\xc0\xa8\x00\x02")
        socket = Channel(chip, 0, 4001)
        socket.poll(True)
        self.assertEqual(read(1, 1, 1), b"\x01")
        self.assertEqual(int.from_bytes(read(1, 4, 2), "big"), 4001)
        write(1, 1, b"\x00")
        write(1, 3, b"\x17")
        socket.poll(True)
        self.assertFalse(socket.connected)
        self.assertEqual(read(1, 1, 1), b"\x10")
        write(1, 1, b"\x00")
        write(1, 12, chip.peer)
        socket.poll(True)
        self.assertTrue(socket.connected)
        self.assertEqual(read(1, 0x2F, 1), b"\x0c")
        write(1, 0x26, b"\x00\x04\x07\xfe")
        write(3, 2046, b"ab")
        write(3, 0, b"cd")
        self.assertEqual(socket.read(4), b"abcd")
        self.assertEqual(read(1, 0x28, 2), b"\x08\x02")
        write(1, 1, b"\x00")
        write(1, 0x20, b"\x08\x00")
        write(1, 0x24, b"\x07\xff")
        self.assertTrue(socket.send(b"abc"))
        self.assertEqual(read(2, 2047, 1) + read(2, 0, 2), b"abc")
        self.assertEqual(read(1, 0x24, 2), b"\x08\x02")
        socket.close()
        write(1, 1, b"\x00")
        write(1, 3, b"\x16")
        socket.poll(True)
        self.assertEqual(read(1, 1, 1), b"\x00")
