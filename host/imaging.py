"""FITS readout worker. No access to the controller, weather permit or telescope."""

from datetime import timezone

import numpy as np
from astropy.io import fits


def readout(camera, shape, partial, target, start, az, simulated):
    data = np.array(camera.get("imagearray"))
    if (
        data.ndim != 2
        or data.shape != shape
        or data.size == 0
        or data.dtype.kind not in "iuf"
        or not np.isfinite(data).all()
    ):
        raise ValueError("expected monochrome [x,y] image")
    header = fits.Header()
    header["OBJECT"] = target["name"]
    header["DATE-OBS"] = start.astimezone(timezone.utc).replace(tzinfo=None).isoformat()
    header["EXPTIME"] = target["seconds"]
    header["OBJCTRA"] = (target["ra"], "Requested RA J2000 hours")
    header["OBJCTDEC"] = (target["dec"], "Requested Dec J2000 deg")
    header["DOMEAZ"] = az
    header["SIMULATE"] = simulated
    fits.writeto(partial, data.T, header, checksum=True)
