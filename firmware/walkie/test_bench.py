"""Offline checks for the C5 bench. Run python -m unittest -v test_bench."""

import json
import struct
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import analyze
import bench


class CaptureTests(unittest.TestCase):
    reference = struct.unpack("<24000h", bench.tones())

    def assess(self, capture):
        # Exercise the real capture gate and analyzer without writing measurements.
        clips = {"reference": self.reference, "capture": capture}
        with patch.object(analyze, "read_clip", lambda p: (clips[p.stem], "offline")), \
                patch.object(Path, "write_text") as save, patch.object(bench, "log"):
            passed = bench.analyze_capture(Path("offline"))
        return passed, json.loads(save.call_args.args[0])

    def test_quieter_tones_delayed_by_60_ms(self):
        capture = (0,) * 480 + tuple(round(x / 4) for x in self.reference[:-480])
        passed, report = self.assess(capture)
        self.assertTrue(passed)
        self.assertEqual(report["pairs"]["reference_to_capture"]["lag_ms"], 60)
        pattern = report["tone_pattern"]["capture"]
        self.assertEqual(pattern["dominant_by_3db"], 6)
        self.assertEqual([b["expected_hz"] for b in pattern["bursts"]], [750, 1250] * 3)

    def test_stuck_mic_fails_for_either_bias(self):
        for value in (0, -1):
            with self.subTest(sample=value):
                passed, report = self.assess((value,) * 24000)
                self.assertFalse(passed)
                self.assertEqual(report["pairs"]["reference_to_capture"]["assessment"],
                                 "insufficient AC level")

    def test_one_wrong_burst_fails_despite_strong_tracking(self):
        # Replace the last 1250 Hz burst with a copy of the preceding 750 Hz burst.
        capture = list(self.reference)
        last = 1280 + 5 * 3200
        capture[last:last + 3200] = capture[last - 3200:last]
        passed, report = self.assess(capture)
        self.assertEqual(report["pairs"]["reference_to_capture"]["assessment"], "strong tracking")
        self.assertEqual(report["tone_pattern"]["capture"]["dominant_by_3db"], 5)
        self.assertFalse(passed)


class PlaybackTests(unittest.TestCase):
    def test_missing_or_inconsistent_output_fails_even_if_match_is_set(self):
        for expected, observed, enabled in ((0, 0, 1), (120, 119, 1), (120, 120, 0)):
            with self.subTest(expected=expected, observed=observed, enabled=enabled):
                node = Mock(role="B")
                node.expect.return_value = (
                    f"DIN gpio=47 expected={expected} observed={observed} match=1 "
                    f"SD48 on={enabled} off=0 sd_ok=1")
                with self.assertRaisesRegex(RuntimeError, "speaker pin activity"):
                    bench.Node.check_output(node)


if __name__ == "__main__":
    unittest.main()
