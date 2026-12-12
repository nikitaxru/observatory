"""Combinational model extracted from U2–U4 in the KiCad XML export."""


def node_map(root):
    return {
        (node.get("ref"), int(node.get("pin"))): net.get("name").split("/")[-1]
        for net in root.findall("./nets/net")
        for node in net.findall("node")
    }


def unpopulated(root):
    return {
        part.get("ref")
        for part in root.findall("./components/comp")
        if part.find("./property[@name='dnp']") is not None
    }


class GateNetwork:
    def __init__(self, root):
        nodes = node_map(root)
        devices = {
            part.get("ref"): part.findtext("value") for part in root.findall("./components/comp")
        }
        self.gates = []
        for ref in ("U2", "U3", "U4"):
            if (nodes[ref, 7], nodes[ref, 14]) != ("GND", "V33"):
                raise ValueError("gate supply " + ref)
            if devices[ref] not in ("SN74HCS08D", "SN74HCS00D"):
                raise ValueError("unknown device " + ref)
            for a, b, y in [(1, 2, 3), (4, 5, 6), (9, 10, 8), (12, 13, 11)]:
                self.gates.append(
                    (nodes[ref, a], nodes[ref, b], nodes[ref, y], devices[ref] == "SN74HCS00D")
                )
        self.monitor = [
            nodes[ref, pin] for ref, pin in [("J5", 2), ("J6", 2), ("J5", 3), ("J6", 3), ("J7", 2)]
        ]

    def outputs(self, inputs, drive, stuck=None):
        nets = {
            name: (inputs >> i) & 1
            for i, name in [(2, "INDEX"), (7, "SAFE"), (8, "AZ_OK"), (9, "SH_OK"), (10, "PROOF")]
        }
        for i, name in enumerate(("PWM", "DIR", "SELECT", "ARM")):
            nets[name] = (drive >> i) & 1
        if stuck:
            nets.update(stuck)
        for _ in self.gates:
            for a, b, y, inv in self.gates:
                if y not in nets and a in nets and b in nets:
                    nets[y] = (nets[a] & nets[b]) ^ inv
        return sum(nets[name] << bit for bit, name in enumerate(self.monitor))
