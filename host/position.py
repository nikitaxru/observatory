"""Operator actions through the already active local Alpaca Dome server."""

import argparse
import json

from .links import Alpaca

ACTIONS = {
    "status": "PositionStatus",
    "calibrate-close": "CalibrateHomeAndClose",
    "acknowledge": "AcknowledgePosition",
}


def request(port, operation):
    dome = Alpaca(f"http://127.0.0.1:{port}/api/v1/dome/0")
    if not dome.get("connected"):
        raise RuntimeError("connect the Dome client first")
    if ACTIONS[operation] not in dome.get("supportedactions"):
        raise RuntimeError("unsupported controller")
    reply = dome.put("action", Action=ACTIONS[operation], Parameters="")
    return json.loads(reply) if operation == "status" else reply


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("operation", choices=ACTIONS, nargs="?", default="status")
    cli.add_argument("--port", type=int, default=11113)
    args = cli.parse_args()
    print(json.dumps(request(args.port, args.operation), indent=2))
