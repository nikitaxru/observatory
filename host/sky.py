import math

import numpy as np
from astropy import units as u
from astropy.coordinates import TETE, AltAz, EarthLocation, SkyCoord, angular_separation, get_sun
from astropy.time import Time
from astropy.utils import iers

from .links import number

iers.conf.auto_download = False
# Astropy would refuse the table's forecast of the Earth's rotation thirty days after the table
# was issued. Past the end of the table it holds the last value. Either way the error is
# arcseconds a year, and a dome needs degrees.
iers.conf.auto_max_age = None


def pointing_error(az, alt, target_az, target_alt):
    """Great-circle separation of two horizontal directions, in degrees."""
    return math.degrees(angular_separation(*map(math.radians, (az, alt, target_az, target_alt))))


def catalog(target):
    ra, dec = number(target["ra"]), number(target["dec"])
    if not 0 <= ra < 24 or not -90 <= dec <= 90:
        raise ValueError("invalid J2000")
    return SkyCoord(ra * u.hourangle, dec * u.deg, frame="fk5", equinox="J2000")


def beam(az, alt, geometry):
    """Return azimuth and horizontal radius of the beam hit in ENU metres."""
    east, north, up = map(number, geometry["offset"])
    radius = number(geometry["radius"])
    if radius <= math.hypot(east, north, up) or not (
        0 <= number(az) < 360 and 0 <= number(alt) <= 90
    ):
        raise ValueError("invalid geometry or pointing")
    a, h = map(math.radians, (az, alt))
    x, y, z = math.sin(a) * math.cos(h), math.cos(a) * math.cos(h), math.sin(h)
    b = east * x + north * y + up * z
    t = math.sqrt(b * b + radius**2 - east**2 - north**2 - up**2) - b
    dx, dy = east + t * x, north + t * y
    distance = math.hypot(dx, dy)
    if distance < 1e-5:
        raise ValueError("zenith singularity")
    return math.degrees(math.atan2(dx, dy)) % 360, distance


def slit(az, alt, geometry):
    return beam(az, alt, geometry)[0]


class Sky:
    def __init__(self, site):
        self.location = EarthLocation.from_geodetic(
            site["lon"] * u.deg, site["lat"] * u.deg, site["height"] * u.m
        )

    def horizontal(self, now):
        return AltAz(obstime=Time(now), location=self.location)

    def topocentric(self, ra, dec, now):
        """Apparent equatorial coordinates reported by Meade Generic, in hours/degrees."""
        if not (0 <= number(ra) < 24 and -90 <= number(dec) <= 90):
            raise ValueError("invalid mount coordinates")
        pointing = SkyCoord(
            ra * u.hourangle, dec * u.deg, frame=TETE(obstime=Time(now), location=self.location)
        ).transform_to(self.horizontal(now))
        return float(pointing.az.deg), float(pointing.alt.deg)

    def dark(self, now, threshold):
        return get_sun(Time(now)).transform_to(self.horizontal(now)).alt.deg < threshold

    def obstruction(self, target, now, seconds, cfg):
        """Check the full planned interval, including upper and lower culmination."""
        if not 0 < seconds <= 86400:
            raise ValueError("invalid visibility interval")
        steps = math.ceil(seconds / 60)
        times = Time(now) + np.linspace(0, seconds, steps + 1) * u.s
        frame = self.horizontal(times)
        # z = sin(alt) is smooth even at zenith. For a fixed star |z''| <=
        # sidereal_rate**2 (~5.32e-9 /s²). Allow 1e-8 for the planning model
        # including the Sun. Linear interpolation error is bounded by M*h²/8.
        margin = 1e-8 * (seconds / steps) ** 2 / 8
        z = np.sin(catalog(target).transform_to(frame).alt.rad)
        if not z.min() - margin >= math.sin(math.radians(cfg["alt_min"])):
            return "below altitude limit"
        if not z.max() + margin <= math.sin(math.radians(cfg["alt_max"])):
            return "above altitude limit"
        sun = np.sin(get_sun(times).transform_to(frame).alt.rad)
        if not sun.max() + margin < math.sin(math.radians(cfg["sun_max"])):
            return "outside darkness window"
        return None

    def coordinates(self, target, now, system):
        source = catalog(target)
        local = source.transform_to(self.horizontal(now))
        if system == 1:
            source = source.transform_to(TETE(obstime=Time(now), location=self.location))
        elif system != 2:
            raise ValueError("unknown mount equinox")
        return (
            float(source.ra.hour),
            float(source.dec.deg),
            float(local.alt.deg),
            float(local.az.deg),
        )
