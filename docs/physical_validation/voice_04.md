# VOICE-04 — Voice delay and intelligibility

**Objective and case IDs:** Execute Voice delay and intelligibility under the normative case ledger VOICE-04 / C1–C3. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. Three clips, repetitions, both directions; timed path requires TIME-02. Required bench setup: Capture/codec/RF/reassembly/playback stages, recovered audio, paired calibrated clock provider, blinded/randomized listener rubric. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). For V4.2 the documented audio assignment is INMP441 GPIO4/5/6 and MAX98357A GPIO38/39/40 at 3.3 V/6 dB; PTT GPIO47 and GPIO7 is reserved. The Homar C5 profile assigns microphone GPIO4/6/38; amplifier BCLK/LRC/DIN/SD_MODE GPIO40/41/47/48, VUSB-before-F1 5 V with external 1 kΩ SD pulldown and 12 dB GAIN to GND; PTT GPIO39. Confirm the wiring against the selected assembly. Do not connect/change wiring without following the authorized HIL transaction.

**C5 playback preflight:** For cases using the speaker, power the node through USB-C and keep the battery disconnected. The default C5 image requires an enumerated USB host. The USB-power-only image can also use a charger. Follow the [C5 power and wiring limits](../../hardware/README.md) before changing connections.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#114](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/114); required families: C1, C2, C3; software-complete families: C1, C2, C3; remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1–C3 | For each of three fixed clips, retain three repetitions in A→B and B→A for both source kinds: uploaded reference and attended microphone utterance (36 slots total, 18 per source kind). Upload/reference cases retain the fixed reference ID and have no capture-start latency; microphone slots use the matching utterance instruction and attended start. Keep each slot’s case/attempt/run ID distinct. | Recovered speech artifacts and physical playback are available for each claimed result. Stage timings retain clock validity and listening scores remain linked to clips, listeners and configurations. Required observations: Local stage durations, valid cross-node capture-start to playback-completion with uncertainty, matched RTT, transcript/listening ratings, listener/clip counts, truncation/clipping and artifact integrity. |

### Procedure-specific action sequence

1. Save source hashes/transcripts or intended phrases, codec/build, clip order and environment. Use randomized coded playback order where practical and retain the ordering key. Obtain independent source/reference and recovered listening observations.
2. Execute the complete capture/encode/queue/transmit/reassemble/decode/play path. Verify encoded transport integrity before evaluating intelligibility; record truncation, concealment, clipping and audio errors.
3. Measure each stage on its local clock. With valid mapping, compute capture-start to receiver playback-completion and report uncertainty and timestamp phase. This is the declared software/I2S transaction interval; an acoustic mouth-to-ear claim requires separate acoustic instrumentation.
4. Without valid synchronization leave cross-node one-way latency unavailable and retain local stage durations, matched message RTT where supported, and host whole-transaction duration under their own labels.
5. Listen to corresponding source/recovered clips with the fixed five-point rubric: 1 unintelligible, 2 occasional words, 3 meaning with effort, 4 mostly clear, 5 clear. Save ratings, listener IDs, clip order and free-text observations per clip/configuration.
6. Plot stage-duration distributions and display source/recovered waveforms. Report individual ratings and sample counts before aggregates. Separate microphone, codec and RF impairments using the qualified local controls.

**Acceptance:** Correctness requires artifact identity/transport validity, observed physical playback and honest timing validity. No universal listening pass score is assumed. Poor intelligibility or high delay can be a valid measured finding; missing recovered audio makes that claim incomplete.

**Dashboard workflow:**

1. Open **Experiments → VOICE-04** and use the study’s **Study case** selector. Select each of the 18 reference-source slots (reference ID, direction, repetition) and use **Check case readiness**, then **Start fixed-reference case** when ready. Preserve case ID, source/reference ID and linked run. Capture-start one-way latency is not applicable to uploaded audio.
2. Select each of the 18 microphone-source slots and use its matching utterance instruction. Check **Require calibrated timing for this microphone case** when the timed claim is required, select **Check case readiness**, and confirm **Source operator is at the microphone and ready for this utterance** before **Start attended microphone case**. Use **Stop active study run** only for a bounded stop. Record the listener rating after physical playback; timeout/expired listening is unrated.
3. For repeat attempts, retain each run ID and select the intended run for review. Use **Review saved case evidence** and **Export study evidence**; retain case/attempt/run links, source/recovered hashes, pairing, mapping revisions and uncertainty. An expired listening window is not a rating.

**Physical execution steps:**

1. Check current case readiness and equipment against the dependencies above. Record unmet items as blocked with the exact reason; do not omit them from the planned case count.
2. Create/run one case at a time using the procedure manual's numbered setup, controls, direction, repetitions, measurement points and acceptance assertions. Save source bytes or immutable source hash, exact run/campaign IDs and before/after evidence.
3. Compare requested and applied configuration. Record actual node/device and boot identity, raw event/telemetry counts, errors, drop/gap counters and local clock domain for each measurement. Do not compare timestamps across boots or nodes without valid calibration.
4. After terminal status, verify stop/idle/resource/USB ownership cleanup as required. Preserve failed run evidence before recovery or rerun. A successful execution does not by itself pass the assessment; an assessment pass does not by itself establish hardware qualification.

**Expected acceptance:** Apply only the acceptance criteria in the linked procedure. For physical acceptance, all required repetitions/controls must be represented with internally consistent raw records and exports. Missing required stage observations are inconclusive; unavailable controls/capabilities are blocked; unfavorable measured performance remains a valid result and is not rewritten as success.

**Measurements and retained evidence:** Save source and recovered bytes/hashes where applicable; run/campaign/case IDs; per-node device and boot IDs; build/profile/configuration hashes; requested/applied settings; instrument model/serial/calibration and raw trace/hash; command/reply or event timestamps with clock domain; raw event counts; drop/error counters; execution status, assessment and qualification separately; operator notes and cleanup. Keep private recordings/runtime artifacts in the approved local evidence store, not tracked guides. Keep keys out of logs and exports.

**Failure, recovery and cleanup:** Preserve the original failed/partial record and exact error. Follow the manual's bounded stop/recovery section and current USB ownership policy; do not reset, flash, erase, or open a physical port outside the authorized HIL transaction. Verify idle and released ownership before any authorized repeat. Never silently resume a new boot under an old run identity.

**Current software and physical status:** All required software families have independently reviewed execution and export coverage; final combined regression is a separate release gate.  Dashboard voice study support does not substitute for paired calibrated physical mapping, installed provider, recovered artifacts and actual listening evidence. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
