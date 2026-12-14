# ESP_LoRaLab experiment results

This collection identifies which observations can be used in the report and what still needs acquisition. The analysis checkout was `a641c08027e47fb6f3b80243b450342a9dc44591`. Each physical dataset retains its own hardware, firmware and acquisition provenance.

## December 13 quick bench checks

[`quick-20261214/`](quick-20261214/README.md) has short physical runs of SEC-04, VOICE-01 C3, MEM-01 C3, RF-01–04, SEC-01/02, PKT-01–03, MODEL-01 and TIME-01. They used 5 messages, 1 repetition and A → B only, and were not qualification runs. Every case passed except one inconclusive MEM-01 stage. Results cover on-node Codec 2 compression (40:1), AES-GCM timing, RF delivery, SNR and airtime, message size, reconstruction, ACK/retry and round-trip delay. RSSI saturated at 0 dBm at the current spacing. [`campaign-20261214/`](campaign-20261214/) holds the full-count IF-01 run: 140/140 passed, with the 6 attended C5 cases not run. It also holds a stopped IF-02 run with 2 cases passed.

## Current measurements

| Experiment | Result | Where to inspect it |
| --- | --- | --- |
| Codec 2 on Homar’s exact 3.000 s input | At 8 kHz, 16-bit mono, the input contains 24,000 samples or 48,000 PCM bytes. The integrated Codec 2 mode 3200 produced 150 frames or 1,200 encoded bytes. The encoded payload is 2.5% of the LPCM payload, a 40:1 ratio. All 21 host-native runs reproduced the same encoded and decoded hashes. | [Payload plot](codec2/payload_bytes.png) · [Measurement and build provenance](codec2/measurement.json) · [Per-operation host timings](codec2/host_timing.csv) |
| MODEL-01 C1 numerical vectors | The host completed 90/90 reference vectors. Maximum absolute airtime residual was 0 µs. LDRO mismatches were zero. Physical timing and controlled-retry observations belong to other cases. | [Vector CSV](procedures/model-01/model-01-c1-vectors.csv) · [Case summary](procedures/model-01/model-01-c1-summary.json) |
| Additional two-node Codec 2 series | Zero new RF transfers at this checkpoint. Both C5 nodes passed the USB-only preflight and were released. Current voice firmware supports AES-GCM for encoded transfers. The original mixed-security design includes ten plaintext rows that the current path cannot execute. | [USB inventory](preflight/usb-inventory.json) · [Study method and limits](design/codec2-20-trial-method.md) · [Preregistered rows](design/codec2-20-trial-preregistration.csv) |

The native codec timings were measured on the Mac. They cannot establish ESP32 processing time, RF delay, or audible quality. The 40:1 ratio applies to useful audio payload before radio framing, acknowledgments and retransmissions. Measured Codec 2 RF timing for the new series is pending.

## Historical measurements available for the report

Homar’s 2026-11-23 study used the same three-second input, sent as LPCM over two radios. Every received PCM recording matched the source byte for byte. The five transfers per direction in each security group yield the following pooled results.

| Historical LPCM group | Verified transfers | Mean sender transaction | Mean receiver DATA span | Total retries |
| --- | ---: | ---: | ---: | ---: |
| Plain | 10/10 | 29.461 s | 29.318 s | 16 |
| AES-128-GCM | 10/10 | 29.537 s | 29.295 s | 14 |

The measurements use sender-local and receiver-local intervals. Plain trials ran first. The difference between group means includes bench conditions and retransmissions. For the new comparison, match direction and security and report differences in modem settings, payload framing and retry policy. Exact encoded-byte recovery establishes transport integrity. Codec 2 is lossy, so decoded PCM gets its own digest.

- [Historic transfer-time plot](lpcm/comparison.png), [20 individual trials](lpcm/trials.csv), and [source and timing definitions](lpcm/summary.md).
- [Four historical V4.2 protected known-data transfers](archived-v42/protected-rf.csv). Each delivered the original 64 bytes. These are the directional RSSI observations, with SNR and sender-local command-to-done time.
- [SEC-04 timing distributions](procedures/historical-sec04-timing-distributions.csv). These represent 96,000 measured operations across the earlier V4.2 study. The matched recovery requirement remains open.
- [Earlier V4.2 protected voice transfer](archived-v42/voice-transfer.csv). One A→B run delivered all 1,200 encoded bytes, with playback reported as heard but unintelligible. Its source, radio settings and timing endpoints differ from Homar’s series. It contributes zero rows to the new comparison.
- [Historical observation index](procedures/historical-physical-observations.csv) identifies the device generation, scope and known limitations of each observation.

## Procedure execution status

Both C5 nodes passed the [attended USB preflight](preflight/c5-3d72521c-7773-4678-b38f-abd030c3f73b/summary.json). Each remained idle over 31 samples, reported zero telemetry drops, and passed three serial cycles. Both ports were released. Full IF-01 C1–C6 remains open.

The [22-row physical execution table](physical-run-status.csv) records which current runs have started. The [IF-01 C3 fixture receipt](procedures/if-01-c3-native/summary.json) records 27 passing host-native cases covering nine framing variants at three repetitions, including the prescribed every-byte-boundary check. These cases did not use a board.

Software coverage is 22 procedures and 76 case families. Full physical qualification is 0/22. TIME-02 and its five families are descoped. The [procedure table](procedures/procedure-coverage.csv) and [case-family table](procedures/case-family-coverage.csv) preserve the requirements and the evidence behind that distinction. The [dashboard preview](preflight/dashboard-preview.json) records planning results with no enrolled nodes. VOICE-04 uses its separate study workflow and needs three identified references, listening conditions and an operator.

The [IF-01 C1 native-USB attempt](procedures/if-01-c1-native-usb/c5-report-if01-c1-20261214T022540Z/summary.json) stopped at enrollment. Node A reported a new boot, so neither board ran a control cycle. Both ports were released. The [second C1 attempt](procedures/if-01-c1-native-usb/c5-report-if01-c1-20261214T022812Z/summary.json) reconciled both fresh boots across 31 samples over 30.06 seconds with zero telemetry drops. The client omitted the selected plan hash and the backend rejected the start. Zero C1 cycles ran. Both ports were released and the bench journal returned to idle. The additional RF study also needs the selected comparison design, fixed placement, approved transmission limits and permission for the reference playback. Clock, RF calibration and listening observations require the instruments or operators specified in the [physical procedure guides](../docs/physical_validation/README.md).

The [completed native USB C1 run](procedures/if-01-c1-native-usb/c5-report-if01-c1-20261214T023132Z/summary.json) verified ten identity and ownership cycles on each C5 node. All 20 post-release status requests returned the required ownership refusal. Both nodes passed the periodic health check and both ports were released. The C1 export covers the native USB control cycles.

The [physical IF-01 C2 result](procedures/if-01-c2-native-usb/c5-report-if01-c2-20261214T023450Z/summary.json) records 24/24 verified cases across both C5 boards. The evidence includes correlated refusal codes, idle status and configuration readbacks for the invalid configuration cases.

The [IF-01 C3–C6 native USB results](procedures/if-01-c3-c6-native-usb/c5-report-if01-c3-c6-20261214T023911Z/summary.json) include all 120 prescribed rows. Verified passes by group were C3 54/54, C4 18/18, C5 30/30, C6 12/18. C4 used incompatible host fixtures derived from live board identities. C3 every-byte splitting exercised the host decoder against a board reply. Each board passed stale and unresponsive detection, then returned on a new boot during reconnect. The two recovery runs failed and the four later repetitions were skipped. Both ports were released. That window ended in quarantine.

The [six individual C6 recovery runs](procedures/if-01-c6-health-silence/c5-report-if01-c6-recovery-20261214T024347Z/summary.json) executed every remaining repetition. Stale and unresponsive detection met the timing bounds in 6/6. Same-boot recovery passed in 0/6. The follow-up closed with both ports released and bench journal state `idle`.

## Reproduction and integrity

From the repository root, use the [LPCM analysis script](lpcm/recompute_lora_comparison.py) on Homar’s archived run, the [native Codec 2 measurement script](codec2/measure.py) on the pinned firmware source, and the [procedure reproduction instructions](procedures/README.md) for MODEL-01. The [archive verifier](archived-v42/derive.py) reads the original V4.2 exports and checks hashes and transferred bytes. Raw recordings stay in their original evidence locations. To check the delivered tables, plots, scripts and receipts, run `cd results && shasum -a 256 -c SHA256SUMS`.
