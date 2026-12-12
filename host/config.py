"""Reject partially specified site profiles before touching equipment."""

from .audiostar import validate_profile
from .cabinet import validate_cabinet
from .lan import validate_lan
from .links import number


def validate_weather(site):
    for field, low, high in (
        ("wind_max", 0, 100),
        ("humidity_max", 0, 100),
        ("cloud_max", 0, 100),
        ("age_max", 1, 600),
    ):
        if not low <= number(site[field]) <= high:
            raise ValueError(field)
    conf = site["mqtt"]
    if not isinstance(conf, dict) or not isinstance(conf["host"], str) or not conf["host"]:
        raise ValueError("invalid MQTT host")
    if type(conf["port"]) is not int or not 1 <= conf["port"] <= 65535:
        raise ValueError("invalid MQTT port")
    topic = conf["topic"]
    if not isinstance(topic, str) or not topic or any(c in topic for c in "+#\0"):
        raise ValueError("configure a single telemetry topic")
    tls = conf.get("tls", True)
    if type(tls) is not bool or (not tls and conf["host"] not in ("localhost", "127.0.0.1", "::1")):
        raise ValueError("remote weather requires TLS")


def validate(site):
    if site.get("commissioned") is not True or site.get("simulate", False):
        raise ValueError("uncommissioned station")
    if "lan" in site:
        validate_lan(site)
    if "cabinet" in site:
        validate_cabinet(site)
    for field, low, high in [
        ("lat", -90, 90),
        ("lon", -180, 180),
        ("height", -500, 9000),
        ("radius", 0.1, 100),
        ("sun_max", -30, -1),
        ("client_timeout", 1, 600),
        ("max_session_s", 1, 86400),
        ("wait_s", 1, 86400),
        ("shutdown_s", 1, 3600),
        ("slew_timeout", 1, 3600),
    ]:
        if not low <= number(site[field]) <= high:
            raise ValueError(field)
    if not 0 < number(site["alt_min"]) < number(site["alt_max"]) < 90:
        raise ValueError("mount envelope")
    if (
        not 0
        < number(site["point_tol"])
        < number(site["track_start"])
        < number(site["slit_tol"])
        < 90
    ):
        raise ValueError("slit")
    if (
        len(site["offset"]) != 3
        or sum(number(v) ** 2 for v in site["offset"]) >= site["radius"] ** 2
    ):
        raise ValueError("offset")
    if not 0 <= number(site["lead_s"]) <= 60:
        raise ValueError("lookahead")
    if type(site.get("verify_exposure_time", True)) is not bool:
        raise ValueError("verify_exposure_time must be a boolean")
    validate_profile(site.get("audiostar"))
    if site.get("ring") is not None:
        from .ring import validate_ring

        validate_ring(site["ring"], site["slit_tol"], site["track_start"])
    validate_weather(site)


def validate_plan(plan):
    if not isinstance(plan, list) or not plan:
        raise ValueError("empty research plan")
    for t in plan:
        if not (
            isinstance(t, dict)
            and isinstance(t.get("name"), str)
            and t["name"].strip()
            and t["name"].isascii()
            and t["name"].isprintable()
            and 0 <= number(t.get("ra")) < 24
            and -90 <= number(t.get("dec")) <= 90
            and 0 < number(t.get("seconds")) <= 3600
            and type(t.get("frames")) is int
            and 1 <= t["frames"] <= 1000
        ):
            raise ValueError("invalid target, coordinates or exposure")
    return plan
