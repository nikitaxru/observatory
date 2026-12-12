import math

from astropy import units as u
from astropy.coordinates import TETE, AltAz, EarthLocation, SkyCoord, get_sun
from astropy.time import Time
from astropy.utils import iers

from .links import number

iers.conf.auto_download = False


def slit(az, alt, geometry):
    """Ray from fork axis intersection to inner spherical surface. ENU, metres."""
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
    if math.hypot(dx, dy) < 1e-5:
        raise ValueError("zenith singularity")
    return math.degrees(math.atan2(dx, dy)) % 360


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

    def coordinates(self, target, now, system):
        ra, dec = number(target["ra"]), number(target["dec"])
        if not 0 <= ra < 24 or not -90 <= dec <= 90:
            raise ValueError("invalid J2000")
        source = SkyCoord(ra * u.hourangle, dec * u.deg, frame="fk5", equinox="J2000")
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
