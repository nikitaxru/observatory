"""ConformU 4.5.3 sends structured counts only for device conformance."""

import unittest

from sim.conform import evaluate


class ConformOutput(unittest.TestCase):
    def test_protocol_clean_findings_and_incomplete(self):
        marker = "Device exposes interface version 3\n"
        end = "Your device passes ASCOM Alpaca protocol validation!! \n"
        counts = "Found 0 errors, 2 issues and 1 information message."
        self.assertEqual(evaluate("alpacaprotocol", marker + end, None)["issues"], 0)
        self.assertEqual(
            evaluate("alpacaprotocol", marker + counts, None),
            dict(errors=0, issues=2, information=1),
        )
        for log in (marker, end, marker + "GET Name ISSUE unexpected\n" + end, marker + end[:12]):
            with self.assertRaises(ValueError):
                evaluate("alpacaprotocol", log, None)
