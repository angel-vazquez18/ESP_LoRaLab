# Physical validation guide index

These operator guides translate the current dashboard and saved software evidence into bounded physical tasks. The normative acceptance criteria remain in [test procedures](../test_procedures.md); required coverage and qualification remain in the [implementation checklist](../experiment_implementation_checklist.md). A guide's existence does not mean a case is executable or qualified.

## In-scope CDR procedures

These 22 procedures cover 76 implemented case families. Each still requires its full physical evidence and acceptance assessment.

- [IF-01 — Serial interface validation](if_01.md)
- [IF-02 — Verified known-data exchange](if_02.md)
- [IF-03 — Automated campaign and persistence](if_03.md)
- [RF-01 — Spreading factor sweep](rf_01.md)
- [RF-02 — Bandwidth sweep](rf_02.md)
- [RF-03 — Coding rate sweep](rf_03.md)
- [RF-04 — Transmit power sweep](rf_04.md)
- [SEC-01 — Protected and unprotected comparison](sec_01.md)
- [SEC-02 — Altered protected packet rejection](sec_02.md)
- [SEC-03 — Replay rejection](sec_03.md)
- [SEC-04 — Cryptographic processing overhead](sec_04.md)
- [PKT-01 — Message size and reconstruction](pkt_01.md)
- [PKT-02 — Fragment loss duplication and ordering](pkt_02.md)
- [PKT-03 — ACK and retry behavior](pkt_03.md)
- [TIME-01 — Round-trip delay](time_01.md)
- [MEM-01 — Stage and buffer memory behavior](mem_01.md)
- [VOICE-01 — Local capture codec and playback](voice_01.md)
- [VOICE-02 — Voice RF transfer and data comparison](voice_02.md)
- [VOICE-03 — Sustained encoded-source feasibility](voice_03.md)
- [VOICE-04 — Voice delay and intelligibility](voice_04.md)
- [MODEL-01 — Airtime and delivery model validation](model_01.md)
- [OPS-01 — Disconnect reset and recovery](ops_01.md)

## Distinct follow-up investigations and partial-evidence reviews

- [SEC-04 matched heap recovery study](sec04_heap_recovery.md)
- [MEM-01 C3 codec subset](mem01_c3_codec_subset.md)
- [MODEL-01 matched control series](model01_matched_controls.md)
- [RF 86 dB reference equipment investigation](rf86db_directional_investigation.md)
- [VOICE listening A→B follow-up](voice_ab_listening_followup.md)

## Descoped timing reference

TIME-02 live acquisition and reset recovery are disabled. Saved calibration evidence remains available for review. Its five families are excluded from qualification totals. See the [retained procedure](time_02.md) and [instrumentation reference](time02_calibrated_timing.md).

## Hardware profile selection

Keep these physical targets separate per run and campaign. Use the profile that matches the exact assembly and board identity, and record its SHA-256 in the run. The legacy bench used Heltec WiFi LoRa 32 V4.2 / GC1109. Its documented audio map is INMP441 SCK/WS/SD GPIO4/5/6, MAX98357A BCLK/LRC/DIN GPIO38/39/40 at 3.3 V with 6 dB gain, PTT GPIO47, and RF-front-end control GPIO7 reserved. See [V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json).

Homar's separate [C5 CAD profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json) targets Heltec WiFi LoRa 32 V4.3 R2 with a C5 carrier. It assigns INMP441 GPIO4/6/38; MAX98357A BCLK/LRC/DIN/SD_MODE GPIO40/41/47/48, amplifier supply from VUSB before F1 (5 V), external 1 kΩ SD pulldown and 12 dB GAIN to GND; PTT GPIO39. The current pair uses C5 carriers. The operator reports both nodes working. Select the profile from the identified assembly and enrollment for each run. Keep the C5 and V4.2 evidence bound to their original devices and builds.

**C5 playback preflight:** Before any C5 playback enrollment, require native USB power and keep the battery DISCONNECTED. The amplifier draws from VUSB before F1; battery operation and safe USB removal/hot-unplug are not supported or qualified. The firmware USB-link guard does not establish rail safety. Assembly and rail behavior remain unverified.

- [Homar C5 final-node acceptance and deployment prerequisites](homar_c5_acceptance.md)

## Dashboard navigation and evidence rules

The current navigation labels are **Experiments**, **Campaigns**, **Results & exports**, and **Voice workspace**. Procedure cases are selected from the **Experiment catalog** using **Find a test**. Preview the selected cases and resolve each displayed prerequisite before starting a run. Campaign plan creation, imported settings, and software fixtures do not prove physical execution.

For every physical case preserve immutable run/campaign/case IDs, source bytes or source hash, device and boot IDs, requested/applied configuration, firmware/profile hashes, errors/drop counters, timestamp domains, raw export hashes and artifact hashes. Keep execution outcome, assessment and hardware qualification separate. Record skips, missing evidence and fixture limits. Keep keys, audio and private runtime exports in approved local evidence storage only.

## Historical guide snapshot (before C5 deployment)

Assigned source snapshot: `lead/local/sync-20261209/execution-readiness/final-node-integration/integrated-02/source.json`, SHA-256 `b72c3c03bf852f46141dd9f1be62a29c68fb631424f5f474cb26eefc9e7f1c4a`; captured source head `0b4201bb7c1dc5b46649a5c4291876baf628a696`; inventory contains 1,691 paths. In this worktree, HEAD matches that full base. Before editing, the inventory file hash and all 1,691 listed file hashes were checked against this worktree with zero missing paths or mismatches. Subsequent guide edits are the scoped changes described in the worker handoff; the inventory is the pre-edit baseline.

The supplied `procedure-progress.json` associates qualification issues #31, #61, #133, #139–142, #78, #111–113, #66, #86, #110, #131, #138, #109, #59, #104, #136, #114, #137 and #135 with the 23 catalog rows; individual IDs and family state are recorded in each guide. These IDs are copied from the local ledger and linked using the canonical repository path supplied by the lead; issue metadata was not re-read in this documentation-only audit. At the time of that snapshot, saved evidence was partial: 15/23 procedures have implementation progress; 69/81 associated requirements are mapped/implemented; three campaigns are reported; and 0/23 procedures are physically qualified. These are separate progress counters, not a computed pass rate. The 86 dB RF reference equipment is absent. Physical activity was deferred in that snapshot.


The lead subsequently integrated reviewed procedure closures, receiver-demand firmware and preset-bound build provenance. The original guide snapshot above remains its source-specific history; current software counts and open dependencies are maintained in the existing procedure ledger and `docs/status.md`. No physical qualification was added.
