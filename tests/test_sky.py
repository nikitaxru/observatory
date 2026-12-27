"""Pointing on a sphere, visibility between polls and the decision to expose."""

import json
import math
import tempfile
import unittest
from datetime import timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from astropy import units as u
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time
from astropy.utils import iers

from host import program
from host.sky import beam, pointing_error, slit
from sim.audiostar import PROFILE, AudioStarLab
from sim.demo import SITE, Lab
from sim.network_demo import loopback


def crossing(lab, az, alt, seconds):
    """Fixed FK5 star seen at an independently specified altitude and UTC."""
    frame = lab.sky.horizontal(lab.origin + timedelta(seconds=seconds))
    star = SkyCoord(az=az * u.deg, alt=alt * u.deg, frame=frame).transform_to("fk5")
    return dict(
        name="crossing", ra=float(star.ra.hour), dec=float(star.dec.deg), seconds=600, frames=1
    )


class Geometry(unittest.TestCase):
    def test_sky_is_computed_long_after_the_earth_rotation_table_was_issued(self):
        issued = iers.IERS_Auto.open().meta["predictive_mjd"]
        lab = Lab()
        lab.origin = Time(issued + 200, format="mjd").to_datetime(timezone.utc)
        with patch.object(Time, "now", return_value=Time(issued + 200, format="mjd")):
            self.assertEqual(crossing(lab, 180, 45, 0)["frames"], 1)

    def test_pointing_tolerance_is_a_circle_on_the_sky(self):
        self.assertAlmostEqual(pointing_error(150, 25, 150.45, 25.45), 0.60681, places=5)
        self.assertAlmostEqual(pointing_error(359.5, 82, 0.6, 82), 0.15309, places=5)
        self.assertAlmostEqual(pointing_error(355, 0, 0, 0), 5)
        self.assertAlmostEqual(pointing_error(0, 90, 180, 90), 0)

    def test_slit_follows_actual_pointing_not_the_requested_target(self):
        lab = Lab()
        with tempfile.TemporaryDirectory() as folder:
            s = lab.session(folder)
            s.exposing = True
            for a, h, az, alt, allowed in [
                (150, 25, 150.45, 25.45, False),
                (359.5, 82, 0.6, 82, True),
                (359, 82, 4, 82, False),
            ]:
                s.pointing = lambda: (az, alt)
                s.sky.coordinates = lambda *_: (0, 0, h, a)
                s.status = dict(shutter="open", az=slit(az, alt, SITE), busy=False)
                if allowed:
                    self.assertTrue(s.follow({"name": "test"}))
                    self.assertEqual(s.tracker.prev[1], s.status["az"])
                else:
                    with self.assertRaisesRegex(RuntimeError, "lost target"):
                        s.follow({"name": "test"})

    def test_beam_projection_at_upper_culmination(self):
        az, distance = beam(0, 82.5, SITE)
        east, north, up = SITE["offset"]
        self.assertAlmostEqual(distance * math.sin(math.radians(az)), east)
        height = up + (distance * math.cos(math.radians(az)) - north) * math.tan(math.radians(82.5))
        self.assertAlmostEqual(math.hypot(height, distance), SITE["radius"])
        self.assertAlmostEqual(az, 27.14, places=2)


class Visibility(unittest.TestCase):
    def test_brief_upper_limit_breach_between_grid_points(self):
        lab = Lab()
        target = crossing(lab, 180, 83.0001, 30)
        for sec in (0, 60):
            self.assertLess(
                lab.sky.coordinates(target, lab.origin + timedelta(seconds=sec), 2)[2], 83
            )
        self.assertEqual(lab.sky.obstruction(target, lab.origin, 60, SITE), "above altitude limit")
        self.assertIsNone(lab.sky.obstruction(crossing(lab, 180, 82.99, 30), lab.origin, 60, SITE))

    def test_dark_endpoints_do_not_hide_daylight_inside_an_interval(self):
        lab = Lab()
        target = crossing(lab, 0, 57, 0)
        self.assertTrue(lab.sky.dark(lab.origin, SITE["sun_max"]))
        self.assertTrue(lab.sky.dark(lab.origin + timedelta(days=1), SITE["sun_max"]))
        self.assertEqual(
            lab.sky.obstruction(target, lab.origin, 86400, SITE), "outside darkness window"
        )

    def test_both_culminations_skipped_then_next_target_imaged(self):
        lab = AudioStarLab()
        high = crossing(lab, 180, 83.02, 340)
        low = crossing(lab, 0, 19.995, 340)
        for target in (high, low):
            for sec in (0, 680):
                alt = lab.sky.coordinates(target, lab.origin + timedelta(seconds=sec), 2)[2]
                self.assertTrue(SITE["alt_min"] < alt < SITE["alt_max"])
        job = json.loads(Path("examples/program.example.json").read_text())[0]
        job["targets"] = [high, low, dict(job["targets"][0], frames=1)]
        with (
            tempfile.TemporaryDirectory() as tmp,
            loopback(lab, tmp, dict(audiostar=PROFILE, max_session_s=900)) as factory,
        ):
            (record,) = program.run([job], tmp, factory, lab.sleep_closed)
            self.assertEqual(record["state"], "partial")
            self.assertTrue(record["shutdown_ok"])
            self.assertEqual(program.pending([job], tmp), [])
            journal = map(json.loads, (Path(tmp) / record["log"]).read_text().splitlines())
            reasons = [row["reason"] for row in journal if row["event"] == "skipped"]
            self.assertEqual(reasons, ["above altitude limit", "below altitude limit"])
            self.assertEqual(lab.requests["slewtocoordinatesasync"], 1)
            self.assertEqual(lab.requests["startexposure"], 1)
            self.assertEqual(lab.requests["abortexposure"], 0)
            self.assertTrue(lab.secured())
            self.assertFalse(lab.values["tracking"])
            with fits.open(Path(tmp) / record["files"][0], checksum=True) as hdus:
                self.assertEqual(hdus[0].header["OBJECT"], "M1")
                self.assertEqual(hdus[0].verify_checksum(), 1)

    def test_recheck_after_readout_before_starting_the_next_frame(self):
        lab = Lab()
        target = dict(crossing(lab, 270, 20, 110), frames=2, seconds=10)
        with tempfile.TemporaryDirectory() as tmp:
            session = lab.session(tmp)
            save = session.save_frame
            # Five seconds before the target sets.
            late = lab.origin + timedelta(seconds=105)

            def slow_readout(*args):
                save(*args)
                while lab.utc() < late:
                    lab.origin += min(late - lab.utc(), timedelta(seconds=30))
                    lab.publish()

            session.save_frame = slow_readout
            files = session.observe([target])
            self.assertEqual(len(files), 1)
            self.assertEqual(lab.commands.count("startexposure"), 1)
            self.assertNotIn("abortexposure", lab.commands)
            self.assertIn("below altitude limit", session.logfile.read_text())
            self.assertTrue(session.shutdown_ok)
