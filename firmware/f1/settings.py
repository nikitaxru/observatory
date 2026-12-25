"""Times in milliseconds, duty in percent, current in milliamps."""

from firmware.f1.w5500 import ipv4

DEFAULTS = dict(
    bench_verified=False,
    ticks_per_turn=0,
    home_az=0,
    az_mode="quad",
    az_sign=1,
    seek_direction=1,
    loop_limit_ms=20,
    glitch_window_ms=600000,
    inputs_lost_ms=1500,
    wdi_half_ms=10,
    wdi_prime_ms=180,
    pwm_hz=1000,
    ramp_ms=10,
    ramp_up=1,
    ramp_down=1,
    coast_ms=350,
    vm_min_mv=11000,
    vm_max_mv=14500,
    vm_multiplier=11,
    current_zero_uv=(1427000, 1427000),
    current_uv_per_amp=(57100, 57100),
    current_sign=(1, 1),
    current_adc_uv=(150000, 2720000),
    current_hold_ma=(14000, 9000),
    current_trip_ma=(18000, 11000),
    coast_ma=(2000, 1000),
    # Milliseconds since the last sample under overload_ma. Repeated pulses count in the heat model.
    overload_ma=16000,
    overload_stop_ms=60,
    overload_cut_ms=80,
    # Bridge heat model from hardware/f1/design.md, tuned on the bench: 45 °C air plus 5 K from the
    # neighbours, the hot low side, tab to air, Rca·C and junction to case. 10 A settles at 113 °C.
    # Rest begins 5 K under the 125 °C limit: the ramp-down from full duty lasts up to a second
    # and a stiff dome keeps drawing through it, which adds 2.6 K at 14 A and 4.5 K at 16 A.
    ambient_c=50,
    bts_mohm=18,
    tab_k_per_w=33.2,
    tab_ms=19920,
    junction_k_per_w=1.8,
    tj_rest_c=120,
    tj_resume_c=100,
    # Bench-tunable: ROT duty that must draw at least the floor current within the check
    # time, and the largest reading either idle channel may show.
    current_check_duty=20,
    current_check_ms=500,
    current_floor_ma=500,
    current_idle_ma=1000,
    # Site-measured at full duty with both motors: dome deg/s per volt of VM at no load and the
    # pair resistance with bridge and wiring. One motor gone draws the same current but turns
    # slower. A window under the share of the expected pace only warns the server.
    rot_deg_s_per_v=0.0,
    rot_pair_mohm=0,
    rot_pace_share=0.85,
    rot_pace_ms=2000,
    # BTS_FAULT on GPA6 counts when a second read this long after the first is still high.
    driver_confirm_ms=2,
    # GPIO5 through U56: settle after a channel change, then NTC and watchdog levels per the contract.
    diag_settle_ms=5,
    v33_mv=3300,
    # Bench-tunable: an NTC under ntc_fine_mv is read again at 0 dB, ±5 mV where 11 dB gives
    # ±50 mV, ±30 K at 125 °C. 11 dB ends near 2900 mV, where an open NTC may also read: above
    # ntc_mv the reading is a fault, not a cold tab. A hot board lifts WD LOW to about 580 mV.
    ntc_fine_mv=800,
    ntc_mv=(180, 2850),
    ntc_tolerance_k=10,
    wd_high_mv=2250,
    wd_low_mv=1100,
    # Contract window 0.20-0.45 s. The last WDI edge may come up to a half period and a cycle,
    # under 30 ms, before the check holds it, and a WD sample may wait one pass over GPIO5.
    wd_window_ms=(170, 500),
    wd_test_every_ms=3600000,
    rot_ready_ms=100,
    seek_step_ticks=0,
    # Full-duty stopping distance with margin: legs end this far short of HOME or a target.
    lead_deg=10,
    # Covers a search by steps over a whole turn, about 250 s on the model, twice over.
    seek_timeout_ms=600000,
    stall_ms=2000,
    rotate_timeout_ms=120000,
    az_tolerance=2,
    shutter_min_ms=1000,
    shutter_timeout_ms=40000,
    shutter_loaded_ma=1200,
    shutter_low_ma=500,
    shutter_loaded_ms=80,
    shutter_low_ms=200,
    # A close cut short by its plates gets this many starts in a row, then SHUT rests this long. A
    # start that draws no current rests at once.
    shutter_tries=5,
    shutter_retry_ms=60000,
    probe_ms=70,
    probe_max_mv=1800,
    plate_bands=((275, 400, "closed"), (650, 781, "home"), (829, 965, "away")),
    lease_ms=2000,
    boot_close_ms=300000,
    boot_warn_ms=60000,
    permit_dwell_ms=1000,
    debounce_ms=20,
    b5_home_ms=1000,
    b5_toggle_ms=3000,
    pre_move_ms=300,
    bench_drive_max_ms=5000,
    ip="",
    netmask="255.255.255.0",
    gateway="0.0.0.0",
    lan_peer="",
    audiostar_port=4002,
    audiostar_baud=9600,
)
NETWORK = ("ip", "netmask", "gateway", "lan_peer", "audiostar_port", "audiostar_baud")
DOME_PORT = 4001


def configured(load):
    """The calibration and "", or defaults that move nothing and the reason /f1cfg.py failed.

    load returns the module, or None when there is no /f1cfg.py. An import failing inside the file
    is a broken setting. The network settings are kept when they hold on their own, so the server
    reads the reason.
    """
    try:
        module = load()
        config = {} if module is None else module.config
    except Exception as error:
        return calibration(), repr(error)
    try:
        return calibration(config), ""
    except Exception as error:
        problem = repr(error)
    try:
        return calibration(dict((key, config[key]) for key in NETWORK if key in config)), problem
    except Exception:
        return calibration(), problem


def calibration(overrides=None):
    cfg = dict(DEFAULTS)
    if overrides:
        if set(overrides) - set(cfg):
            raise ValueError("unknown F1 calibration field")
        cfg.update(overrides)
    if not (
        cfg["az_mode"] in ("quad", "single")
        and cfg["az_sign"] in (-1, 1)
        and cfg["seek_direction"] in (-1, 1)
        and cfg["ramp_ms"] >= 10
        and 0 < cfg["ramp_up"] <= 1
        and 0 < cfg["ramp_down"] <= 1
        and 0 < cfg["wdi_half_ms"] < cfg["loop_limit_ms"] <= 20
        and cfg["glitch_window_ms"] > 0
        and cfg["inputs_lost_ms"] > 500
        and 0 < cfg["wdi_prime_ms"] < 500
        and cfg["coast_ms"] >= 200
        and cfg["probe_ms"] >= 70
        and 0 <= cfg["pre_move_ms"] <= 2000
        and 1000 <= cfg["shutter_min_ms"] < cfg["shutter_timeout_ms"]
        and 0 < cfg["shutter_low_ma"] < cfg["shutter_loaded_ma"]
        and cfg["shutter_tries"] >= 1
        and cfg["shutter_retry_ms"] >= 10000
        and 0 < cfg["lease_ms"] <= 5000
        and cfg["boot_close_ms"] >= 60000
        and 0 <= cfg["boot_warn_ms"] <= cfg["boot_close_ms"]
        and cfg["driver_confirm_ms"] >= 2
        and cfg["diag_settle_ms"] >= 5
        and 0 < cfg["ntc_fine_mv"] <= 800
        and 3000 <= cfg["v33_mv"] <= 3600
        and cfg["v33_mv"] / 20 < cfg["ntc_mv"][0] < cfg["ntc_mv"][1] <= 2850
        and cfg["ntc_tolerance_k"] > 0
        and 1000 <= cfg["wd_low_mv"] <= 1200
        and cfg["wd_low_mv"] < cfg["wd_high_mv"] <= 2250
        and 0 < cfg["wd_window_ms"][0] <= 170
        and 450 <= cfg["wd_window_ms"][1] <= 1000
        and cfg["wd_test_every_ms"] >= 60000
        and cfg["rot_ready_ms"] >= 100
        and cfg["rot_pair_mohm"] >= 0
        and 0 < cfg["rot_pace_share"] < 1
        and cfg["rot_pace_ms"] >= 500
        and 500 <= cfg["pwm_hz"] <= 2000
        and 11000 <= cfg["vm_min_mv"] < cfg["vm_max_mv"] <= 14500
        and 0 < cfg["overload_ma"] <= 16000
        and 0 < cfg["overload_stop_ms"] < cfg["overload_cut_ms"] <= 80
        and min(cfg["bts_mohm"], cfg["tab_k_per_w"], cfg["tab_ms"], cfg["junction_k_per_w"]) > 0
        and cfg["ambient_c"] < cfg["tj_resume_c"] < cfg["tj_rest_c"] < 125
    ):
        raise ValueError("invalid F1 calibration")
    for axis in range(2):
        if not (
            0 < cfg["coast_ma"][axis] < cfg["current_hold_ma"][axis] <= cfg["overload_ma"]
            and cfg["current_hold_ma"][axis] < cfg["current_trip_ma"][axis] <= 18000
            and cfg["current_uv_per_amp"][axis] > 0
            and cfg["current_sign"][axis] in (-1, 1)
            and cfg["current_adc_uv"][0] < cfg["current_zero_uv"][axis] < cfg["current_adc_uv"][1]
        ):
            raise ValueError("invalid current calibration")
    if not (
        1 <= cfg["current_check_duty"] <= 100
        and cfg["current_check_ms"] > 0
        and cfg["current_floor_ma"] > 0
        and 0 < cfg["current_idle_ma"] <= min(cfg["coast_ma"])
    ):
        raise ValueError("invalid current plausibility")
    if cfg["bench_verified"] is True and not (
        4 <= cfg["ticks_per_turn"] <= 100000
        and 1 <= cfg["seek_step_ticks"] < cfg["ticks_per_turn"] / 8
        and 0 <= cfg["home_az"] < 360
        and 0 < cfg["az_tolerance"] < 15
        and 0 < cfg["lead_deg"] < 90
    ):
        raise ValueError("measure full-turn count and stationary HOME search increment")
    addresses = [ipv4(cfg[key]) for key in ("ip", "netmask", "gateway", "lan_peer")]
    if cfg["ip"] and (
        not all(len(address) == 4 for address in addresses) or addresses[0] == addresses[3]
    ):
        raise ValueError("W5500 requires static IPv4 and a separate configured peer")
    # MicroPython takes only whole numbers for a PWM frequency, a TCP port and a UART speed.
    if not (
        all(type(cfg[key]) is int for key in ("pwm_hz", "audiostar_port", "audiostar_baud"))
        and 0 < cfg["audiostar_port"] < 65536
        and cfg["audiostar_port"] != DOME_PORT
        and cfg["audiostar_baud"] > 0
    ):
        raise ValueError("pwm_hz, audiostar_port and audiostar_baud must be whole and in range")
    if cfg["bench_verified"] is True and not cfg["rot_deg_s_per_v"] > 0:
        raise ValueError("measure the rotation pace with both motors")
    # Each search step stands for the coast and two plate readings. A close may search a whole
    # turn by steps and then run the shutter, so the goal timer must hold that twice.
    standing = cfg["coast_ms"] + 4 * cfg["probe_ms"]
    steps = cfg["ticks_per_turn"] / cfg["seek_step_ticks"] if cfg["bench_verified"] is True else 0
    if cfg["seek_timeout_ms"] < 2 * steps * standing + cfg["shutter_timeout_ms"]:
        raise ValueError("seek_timeout_ms is shorter than a search by steps over a whole turn")
    return cfg
