# Calibration is intentionally blank. Never use simulator constants for a real drive.
config = dict(
    bench_verified=False,
    lan=False,  # Two-channel Ethernet bench. GP22 grounded at boot selects UART1.
    # RP2040 watchdog recovery. Requires external K0 + J9 guard, verified at every azimuth.
    recovery_verified=False,
    seek_pwm=None,
    seek_timeout=None,
    seek_max_dps=None,
    ticks=None,
    north=None,
    index_half_deg=None,  # optional, measured from repeated complete passes
    marks_deg=None,  # Measured CW from HOME. Optional Rev E J10.
    mark_window_deg=None,
    dock_width=None,
    tol=None,
    off_max_mv=None,  # upper bound of both CS readings at reset, PWM off
    az_drive_min_mv=None,  # lower of two PWM-cycle peaks, including slow seek
    az_max_mv=None,
    sh_max_mv=None,
    sh_idle_min_mv=None,  # measured CS window with 100% drive and EOT cut by DDW
    sh_idle_max_mv=None,
    load_mv=None,
    min_travel=None,
    travel_timeout=None,
    dry_ms=600000,
    stall_ms=None,
    az_timeout=None,
    brake_ms=None,
)
