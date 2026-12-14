# Historical LoRa comparison: 20 trials

## Evidence-backed summary

This is a retrospective analysis of the archived 2026-11-23 run. Execution outcome, assessment, and physical qualification are distinct: the archive reports 20 completed trials; the recovered PCM was recomputed byte-for-byte against the source; this review grants no procedure-level physical qualification.

| Cohort | Trials | Completed | PCM equals source | Mean sender transaction (s) | Mean receiver DATA span (s) | Mean estimated airtime (s) | Retries |
|---|---:|---:|---:|---:|---:|---:|---:|
| PLAIN | 10 | 10 | 10 | 29.460997 | 29.318462 | 22.201715 | 16 |
| GCM | 10 | 10 | 10 | 29.537396 | 29.295282 | 22.214118 | 14 |

![Per-trial sender transaction and receiver DATA span](comparison.svg)

## Source, identities, and radio profile

The source is 48000 bytes of PCM (1 channel, 16 bit, 8000 Hz, 24000 frames); only its SHA-256 is exported. Device, boot, and radio settings are listed in `summary.json` and repeated by trial in `trials.csv`. The saved profile reports 915 MHz, 500 kHz bandwidth, SF7, CR5, sync word 18, chip power −9 dBm, FEM RX bypass, 1.8 V TCXO, 251-byte DATA payload, 14-byte ACK, 500 ms ACK timeout and six maximum attempts.

## Timing phases

Sender transaction uses `sender_local_transfer_us`; receiver DATA span uses `receiver_local_span_us`; receiver-ready uses `receiver_ready_span_us`. These are node-local elapsed timer intervals. Estimated airtime sums configured airtime for successful radio calls and includes PHY overhead; airtime of unsuccessful calls is unknown. Intervals overlap and must not be added.

## Limits and skipped checks

- PLAIN trials 1-10 all precede GCM trials 11-20; mode is confounded with time/order and radio variability.
- The reported approximately 24-inch separation is operator-reported. This review does not independently validate antenna placement, RF environment, board revision, power, or firmware provenance.
- No microphone capture, speaker playback, or PTT was tested; the transferred content was a prerecorded 3-second PCM source.
- Device-local intervals include scheduling/interrupt overhead; groups are not randomized or paired and this sample does not isolate encryption causally.
- Saved evidence supports this archived run only; it does not establish current firmware behavior or procedure-level physical qualification.
- No independent offline AES recomputation is attempted because the session key is intentionally absent; only exported ciphertext hashes/equalities and saved authentication result fields are used.
- The script deliberately excludes WAV audio, ciphertext bytes, key material, nonce values, and key fingerprints from generated files.

The generated CSV contains run/trial IDs, device and boot identities, byte counts, hashes, recomputed comparisons, observed timing/accounting, and summary-reported errors. It contains no audio, ciphertext, key, nonce, or key fingerprint.
