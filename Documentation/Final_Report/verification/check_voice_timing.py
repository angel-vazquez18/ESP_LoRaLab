"""Recalculate protected voice timing. No device, network or data files required.

Run with Python 3.10+. For the optional numerical comparison, add --compare-host
in the matching testbed Python environment, with lora_testbed importable.
This checks arithmetic and settings only. It cannot measure radio timing.
"""

import argparse
from fractions import Fraction
from itertools import product
from math import ceil


def airtime_us(length, sf, khz, cr=5, preamble=8):
    """Explicit header and payload CRC. CR is the denominator in 4/CR."""
    # Enumerate long symbols in the tested domain, independently of host logic.
    ldro = (sf, khz) in {(11, 125), (12, 125), (12, 250)}
    bits = 8 * length + 20 + 16 + 8 - 4 * sf
    blocks = max(0, ceil(Fraction(bits, 4 * (sf - 2 * ldro))))
    symbols = preamble + Fraction(17, 4) + 8 + cr * blocks
    return ceil(symbols * Fraction(1000 * 2**sf, khz))


def compare_host():
    from lora_testbed.experiments_v2 import Radio, airtime_us as host_us

    # The 90 MODEL-01 C1 setting and frame-length combinations, plus ACKs,
    # tail packets and the standalone preamble. No execution of physical cases.
    cases = list(product((7, 9, 12), (125, 250, 500), (5, 8), (104, 120, 200, 216, 255), (8,)))
    for sf, khz, preamble in [(7, 125, 8), (7, 500, 8), (12, 125, 8), (7, 500, 16)]:
        for length in (56, 136, 216):
            case = (sf, khz, 5, length, preamble)
            if case not in cases:
                cases.append(case)
    for sf, khz, cr, length, preamble in cases:
        radio = Radio(spreading_factor=sf, bandwidth_hz=khz * 1000,
                      coding_rate_denominator=cr, preamble_symbols=preamble)
        if host_us(radio, length) != airtime_us(length, sf, khz, cr, preamble):
            raise ValueError((sf, khz, cr, length, preamble))
    print(f"Host model matched all {len(cases)} frame calculations.")


def report():
    print("No retries. Service ends at last DATA or last ACK, excluding software overhead.")
    print("Profile            DATA ms    ACK ms  service ms  bits/service s")
    for label, sf, khz, preamble, gap_ms, reliable in (
        ("Host example", 7, 125, 8, 50, False),
        ("Host + ACK", 7, 125, 8, 50, True),
        ("VOICE-03 C1", 7, 500, 8, 50, False),
        ("VOICE-03 C2", 7, 500, 8, 50, True),
        ("VOICE-03 C3", 12, 125, 8, 50, False),
        ("Standalone", 7, 500, 16, 16, True),
    ):
        frames = [airtime_us(length, sf, khz, preamble=preamble)
                  for length in [216] * 7 + [136]]
        data = sum(frames)
        ack = airtime_us(56, sf, khz, preamble=preamble) if reliable else 0
        response = (20_000 + ack) if reliable else 0
        service = data + 7 * gap_ms * 1000 + 8 * response
        print(f"{label:<16} {data/1000:10.3f} {8*ack/1000:9.3f}"
              f" {service/1000:11.3f} {9600e6/service:14.2f}")
        if label == "Standalone":
            # The final grace period starts at last DATA receipt and overlaps
            # the final ACK. Assumes idle peer and no previous playback guard.
            ready = service - response + 800_000
            print(f"Decode eligible {ready/1000:.3f} ms from first DATA, "
                  f"{(ready + 3_000_000)/1000:.3f} ms from nominal capture start.")
            print(f"Nominal playback end {(ready + 6_000_000)/1000:.3f} ms from capture start.")
            # Next capture can overlap the post-success guard on this sender.
            period = service + 5_300_000
            print(f"Back-to-back successes on one sender need >= {period/1000:.3f} ms "
                  f"per clip, at most {9600e6/period:.2f} encoded bit/s long term.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-host", action="store_true")
    args = parser.parse_args()
    report()
    if args.compare_host:
        compare_host()
