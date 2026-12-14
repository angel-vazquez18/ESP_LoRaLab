# Quick bench checks — 2026-12-13 (22:29–22:55 EST)

These are short physical runs through the normal testbed procedures. They are reduced-count checks for the report, **not qualification runs**:

- 5 messages per case, 1 repetition, sender A → receiver B only;
- selected sweep points only, native USB control.

Full procedures use 100 messages, 3 repetitions and both directions. With 5 samples, a 5/5 delivery and the medians below are indicative only.

**Bench**

| Item | Value |
| --- | --- |
| Node A | `esp-8cfd49b5b78c`, boot 95 |
| Node B | `esp-441bf66f99e4`, boot 143 |
| Hardware | Heltec V4.3 on Homar C5 carriers, fixed placement, antennas attached |
| Firmware | walkie USB-power-only image `5f6ea636…` |
| Host | `ESP_LoRaLab-milestones` (same code as `a641c08`) plus the USB port-open fix |
| Radio baseline | 915 MHz, SF7, 125 kHz, CR 4/5, 14 dBm, 64 B messages, 160 B fragments |

Every case passed, except one MEM-01 stage that was inconclusive. All rows are in [`summary.csv`](summary.csv), rebuilt from the saved runs with [`build_summary.py`](build_summary.py). Each procedure folder holds the run detail (`.json`) and the CSV, JSONL and ZIP exports.

## Compression (VOICE-01 C3, on node A)

| Input | Codec 2 3200 output | Ratio | Encode time | Decode time |
| --- | --- | --- | --- | --- |
| 3.000 s, 8 kHz 16-bit mono (48,000 B) | 1,200 B, 150 frames | **40:1** | 1.40 s codec time (5.03 s operation) | 1.43 s codec time (5.03 s operation) |

- Codec time is 0.47× real time on the ESP32-S3.
- The operation time also includes setup and transfer through the artifact store.
- The decoded output is 48,000 B (hash in the run). Listening quality was not assessed.

## Encryption

**AES-128-GCM on the node (SEC-04, node A, 100 iterations)**

| Payload | Encrypt median / p95 | Decrypt median / p95 |
| --- | --- | --- |
| 16 B | 146 / 506 µs | 159 / 514 µs |
| 64 B | 178 / 543 µs | 192 / 553 µs |
| 160 B | 278 / 796 µs | 297 / 826 µs |
| 199 B | 297 / 816 µs | 315 / 832 µs |

**Over RF**
- **SEC-01:** 64 B (1 fragment) and 321 B (3 fragments) delivered 5/5 both plain and with GCM.
- **SEC-02:** a changed ciphertext byte and a changed tag byte were each rejected at authentication, with matched control messages delivered.
- **Delay cost:** the round trip for a 64 B echo rose from 456 ms plain to 506 ms with GCM (see Delay).

## RF transmission (RF-01…04, 64 B, 104 B frame)

| Setting | Delivered | SNR median | Modeled airtime | Measured TX (command → done) | Goodput |
| --- | --- | --- | --- | --- | --- |
| SF7 | 5/5 | 12.5 dB | 179.5 ms | 194.3 ms | 153 b/s |
| SF9 | 5/5 | 11.75 dB | 574.5 ms | 584.4 ms | 132 b/s |
| SF12 | 5/5 | 5.75 dB | 4,104.2 ms | 4,134.3 ms | 69 b/s |
| 125 kHz | 5/5 | 12.5 dB | 179.5 ms | 194.3 ms | 130 b/s |
| 500 kHz | 5/5 | 13.0 dB | 44.9 ms | 74.3 ms | 153 b/s |
| CR 4/5 | 5/5 | 12.5 dB | 179.5 ms | 194.3 ms | 135 b/s |
| CR 4/8 | 5/5 | 12.75 dB | 274.7 ms | 285.1 ms | 134 b/s |
| 2 dBm | 5/5 | 12.25 dB | 179.5 ms | 194.3 ms | 136 b/s |
| 14 dBm | 5/5 | 12.5 dB | 179.5 ms | 194.3 ms | 140 b/s |
| 20 dBm | 5/5 | 13.0 dB | 179.5 ms | 194.3 ms | 138 b/s |

Goodput counts delivered useful bits per sender transfer time, including the per-message setup. It is not the raw LoRa bit rate.

**Limitation: RSSI saturation.**
- The receiver reported a packet RSSI of 0 dBm in every packet (one SF12 sample was −29 dBm). That is the top of the SX1262's reporting range, so the front end is saturated at this close spacing.
- Consequently RSSI cannot be compared across settings, and the power sweep shows no signal-level trend.
- **Rerun at 4 ft (1.2 m) apart** (run `f90e822f`, 23:00–23:03, all 7 levels, folder `RF-04-4ft/`): every level delivered 5/5 with SNR 12.0–13.0 dB. RSSI was −3 dBm median at 2 dBm (range −3 to −2) and 0 dBm at every level from 5 to 20 dBm, so the receiver is still saturated.
- **Why it's still saturated:** free space alone predicts about −27 dBm at 2 dBm and 1.2 m. The roughly 25 dB gap is consistent with the V4.3 KCT8103L front end, which has a power amplifier (Heltec rates the V4 at about 28 dBm output) and a receive amplifier. That is an inference; the output power was not measured.
- **To get an RSSI and power trend:** put a fixed 30–40 dB SMA attenuator in line at the receiving node (B), or use a much longer or obstructed path (another room), then rerun RF-04. Requested power is not calibrated radiated power.

## Message size and reconstruction

**PKT-01 (plain, 160 B fragments)**

| Message | Fragments | Exact deliveries | Reassembly median | Goodput |
| --- | --- | --- | --- | --- |
| 1 B | 1 | 5/5 | 1.8 ms | 78 b/s |
| 160 B | 1 | 5/5 | 2.1 ms | 3,810 b/s |
| 161 B | 2 | 5/5 | 172 ms | 2,597 b/s |
| 321 B | 3 | 5/5 | 584 ms | 2,861 b/s |
| 1,200 B | 8 | 5/5 | 2,694 ms | 3,169 b/s |

Reassembly runs from the first accepted fragment to the verified message, so multi-fragment times include the airtime of the later fragments.

**PKT-02** (1,200 B in 64 B fragments, GCM; fault on message 3)
- **Intact:** delivered.
- **One fragment dropped:** the message was rejected as incomplete, and the next message was intact.
- **Fragment block reversed:** rebuilt exactly.
- All passed the same-session, follow-up and memory-recovery checks.

**PKT-03 ACK and retry** (321 B, 3 fragments, GCM; the message with the dropped fragment)

| Mode | Outcome | Attempts / retries / ACK timeouts | Sender decision time |
| --- | --- | --- | --- |
| No loss, stop-and-wait, 1 retry | delivered | 3 / 0 / 0 | 1.47 s |
| Fragment dropped, no ACK | not delivered, as expected | 3 / 0 / 0 | 0.98 s |
| Fragment dropped, stop-and-wait, 1 retry | **recovered** | 4 / 1 / 1 | 2.10 s |

## Airtime (MODEL-01)

- **C1 numerical model:** 90/90 reference vectors, maximum residual 0 µs.
- **C2 measured airtime:** measured is node-local TX command → TX done, so the residual includes command and IRQ overhead.

| Setting, frame | Modeled airtime | Measured − model (median, 5 samples) |
| --- | --- | --- |
| SF7 / 125 kHz / CR 4/5, 104 B | 179.5 ms | +14.6 ms |
| SF7 / 125 kHz / CR 4/5, 216 B | 343.3 ms | +28.6 ms |
| SF9 / 125 kHz / CR 4/5, 104 B | 574.5 ms | +10.4 ms |
| SF12 / 125 kHz / CR 4/5, 104 B | 4,104.2 ms | +19.9 ms |

## Delay (TIME-01 round trip, A requests and B echoes)

| Message | Security | Echoes | RTT median | RTT p95 |
| --- | --- | --- | --- | --- |
| 64 B | plain | 5/5 | 455.8 ms | 465.8 ms |
| 64 B | AES-GCM | 5/5 | 505.8 ms | 506.0 ms |
| 160 B | AES-GCM | 5/5 | 805.1 ms | 845.9 ms |

The round trip includes both frames' airtime, processing at both ends and turnaround. One-way delay needs TIME-02 timing hardware, which is descoped.

## Memory (MEM-01 C3, node A)

| Voice stage | Assessment | Internal RAM min free | Largest internal request | PSRAM largest request |
| --- | --- | --- | --- | --- |
| Capture | pass | 265,923 B | 49,024 B | 102,312 B |
| Encode | pass | 236,951 B | 54,884 B | 102,312 B |
| Decode | inconclusive | 236,951 B | 54,884 B | 102,312 B |
| Playback | pass | 257,827 B | 57,216 B | 102,312 B |

- **Decode:** the observation "contains unbound work or lacks an ordered cleanup", so its memory window couldn't be tied to the decode alone.
- **Not run:** the reassembly and integrated-voice stages need both nodes.

## Not covered here

- B → A direction, repetitions and full message counts.
- Calibrated RSSI and power, and spacing that avoids saturation.
- Microphone capture and listening quality (VOICE-01 C1/C2, VOICE-02/03/04).
- Resets and unplugging (OPS-01, IF-01 C5).
- One-way delay (TIME-02, descoped).

**First attempt.** The first attempt at 22:29 failed the codec check because node A's four file slots were taken by leftover 64-byte test files. The runner then disconnected A, which blocked the later checks. The leftovers were deleted (their hashes are in the earlier run records), A was reconnected on the same boot, and the checks were rerun. The failed attempt `a24616b8` is kept in `VOICE-01/`.

**Audio kept private.** The VOICE-01 run's ZIP export (`5e1355b7-….zip`, SHA-256 `706ba809f68dc3117025d1a8675dd67983997fca04365d61a0a9fead7bf235d4`) contains the source and decoded speech recordings. Like the other raw recordings, it stays in the private local evidence store and is not published here. The run's JSON, CSV, JSONL and `codec_operation.json` keep every hash and measurement.

Check file integrity with `shasum -a 256 -c SHA256SUMS`.
