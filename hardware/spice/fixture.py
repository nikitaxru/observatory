"""Check the polarity and loading of the actual Guard 01 acceptance test."""

from itertools import product

from factory.inspection import guard_probes

from .handover import branch, measure
from .window import interlock


def fixture(a, b, test, delay):
    nodes = {"J2.1": "a", "J2.2": "b", "J3.1": "s", "J3.2": "r"}
    m, n = nodes[a], nodes[b]
    lines = [
        "Guard switch test",
        ".options method=gear itl4=200",
        "Vdd v 0 3.3",
        ".model touch sw(ron=0.1 roff=10G vt=1.5 vh=0.1)",
        "Vmirror mirror 0 3.3",
        "Cplates a b 2n",
        "CstrayA a 0 1n",
        "CstrayB b 0 1n",
        f"Vtest leg {n} {test}",
        f"Rload leg {m} 1k",
        f"Rmeter {m} {n} 10meg",
        *interlock(delay, 1),
    ]
    branch(lines, "guard", "loss")
    lines += [
        ".tran 100u 620m",
        f".meas tran pair_voltage find par('v({m})-v({n})') at=600m",
        ".meas tran armed min v(ready) from=500m to=620m",
        ".meas tran peak max v(ready) from=140m to=620m",
    ]
    return measure(lines)


def simulate():
    # Without monitoring READY the incorrect polarity appears to pass isolation.
    wrong = fixture("J2.2", "J3.1", 1, 140)
    assert wrong["peak"] > 2 and wrong["armed"] < 1 and wrong["pair_voltage"] > 0.98, wrong
    pairs = [row for row in guard_probes() if row["Reference"].startswith("01/")]
    assert len(pairs) == 6
    for row, volts, delay in product(pairs, (0.995, 1.005), (140, 280)):
        _, a, b = row["Reference"].split("/")
        result = fixture(a, b, volts, delay)
        assert result["armed"] > 2, (row, result)
        mv = 1000 * result["pair_voltage"]
        assert float(row["Min"]) <= mv <= float(row["Max"]), (row, mv)
    print("Guard 01: READY stable for all six pairs, both voltage and timing extremes")


if __name__ == "__main__":
    simulate()
