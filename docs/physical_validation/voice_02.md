# VOICE-02 — Voice RF transfer and data comparison

**Objective and case IDs:** Execute Voice RF transfer and data comparison under the normative case ledger VOICE-02 / C1–C4. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. A→B and B→A; microphone and receiver speaker routes. Required bench setup: Qualified VOICE-01 nodes, radio/security/reassembly/artifact path, source and recovered audio hashes, listening rubric. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). For V4.2 the documented audio assignment is INMP441 GPIO4/5/6 and MAX98357A GPIO38/39/40 at 3.3 V/6 dB; PTT GPIO47 and GPIO7 is reserved. The Homar C5 profile assigns microphone GPIO4/6/38; amplifier BCLK/LRC/DIN/SD_MODE GPIO40/41/47/48, VUSB-before-F1 5 V with external 1 kΩ SD pulldown and 12 dB GAIN to GND; PTT GPIO39. Confirm the wiring against the selected assembly. Do not connect/change wiring without following the authorized HIL transaction.

**C5 playback preflight:** For cases using the speaker, power the node through USB-C and keep the battery disconnected. The default C5 image requires an enumerated USB host. The USB-power-only image can also use a charger. Follow the [C5 power and wiring limits](../../hardware/README.md) before changing connections.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#104](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/104); required families: C1, C2; software-complete families: C1, C2; remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1 | Fixed references: three 24,000-sample/8 kHz clips; three repetitions in each direction (18 cases). Each encoded workload paired with equal-useful-byte known data and the standard 64-byte workload. | Retain reference ID/hash, 1200-byte expected encoded output (verify actual), exact RF delivery, receiver playback, and comparison basis. |
| C2 | Attended microphone source: matching utterance prompts for three clips × three repetitions × both directions (18 cases); same fixed radio/security/ACK settings and matched data controls. | Retain source capture and encoded hashes, playback, observed settings and same comparison measurements; missing saved source blocks the case. |

### Procedure-specific action sequence

1. Upload/commit references outside the measurement window and save hashes/codec provenance. Preflight buffers and all stage/transfer budgets. For microphone cases capture begins at run start; reference preparation remains outside timing.
2. Encode the source and save actual encoded length, frame/sample counts and digest. For the baseline expect 1200 bytes and eight 160-byte DATA fragments; verify the library/output rather than assuming size from raw PCM.
3. Transmit, authenticate and reassemble. Compare complete encoded-message SHA-256 at both ends before decoding or playback. No partial/unverified message reaches audio output.
4. Decode, play on the receiver speaker and retrieve the encoded/recovered artifacts after the timed RF window. Listen and record output/errors. Repeat with both nodes serving as microphone source and speaker destination.
5. Run the equal-useful-byte known-data comparison with the actual encoded size and matched message count. Separately compare the three-second application with the declared standard data workload. Label the comparison basis; do not hide codec work or change useful-byte counts implicitly.
6. Collect stage timestamps and memory throughout. Use calibrated one-way time only when TIME-02 is valid; retain host transaction time separately. Analyze feasibility/intelligibility further in VOICE-03/04.

**Acceptance:** Require encoded content equality after transport, valid codec metadata, complete-message delivery and observed physical playback for the claimed delivered cases. Delayed store-and-forward success is valid but does not establish sustained voice. Missing source/speaker hardware blocks those cases.

**Dashboard workflow:**

1. Open **Experiments → VOICE-02**. Upload the fixed 24,000-sample reference in **Voice workspace** first. In the procedure matrix select the authored case group, **Direction**, **Security**, and up to three **Three-second reference clips**. Keep all three clips, both directions and three repetitions for the full series; use the radio/link and artifact evidence controls that appear in the selected case preview.
2. Set **Case group** to the authored C group (or **Default groups** only when running the complete authored plan). Set **Workload** to **Procedure defaults**; never use **Quick check** to claim full coverage. Where shown, choose **Node** (**A**, **B**, or **A and B** as required), **Direction** (**A → B**, **B → A**, or **Both directions**), **Transport**, and **Security** from this guide. The matrix owns authored sizes/repetitions; do not lower them. Use **Preview cases**, then **Select exact cases** and **Preview selected cases** when attending a bounded subset. Check every readiness blocker. Run only with **Run ready cases** or **Run ready selected cases** after exact physical prerequisites are satisfied.
3. Inspect the result in **Results & exports**. Retain the raw export SHA-256 and linked source, configuration, build, device/boot identities, errors, timestamps and artifact hashes. If the required control is absent or blocked, stop and record the missing UI/capability.

**Physical execution steps:**

1. Check current case readiness and equipment against the dependencies above. Record unmet items as blocked with the exact reason; do not omit them from the planned case count.
2. Create/run one case at a time using the procedure manual's numbered setup, controls, direction, repetitions, measurement points and acceptance assertions. Save source bytes or immutable source hash, exact run/campaign IDs and before/after evidence.
3. Compare requested and applied configuration. Record actual node/device and boot identity, raw event/telemetry counts, errors, drop/gap counters and local clock domain for each measurement. Do not compare timestamps across boots or nodes without valid calibration.
4. After terminal status, verify stop/idle/resource/USB ownership cleanup as required. Preserve failed run evidence before recovery or rerun. A successful execution does not by itself pass the assessment; an assessment pass does not by itself establish hardware qualification.

**Expected acceptance:** Apply only the acceptance criteria in the linked procedure. For physical acceptance, all required repetitions/controls must be represented with internally consistent raw records and exports. Missing required stage observations are inconclusive; unavailable controls/capabilities are blocked; unfavorable measured performance remains a valid result and is not rewritten as success.

**Measurements and retained evidence:** Save source and recovered bytes/hashes where applicable; run/campaign/case IDs; per-node device and boot IDs; build/profile/configuration hashes; requested/applied settings; instrument model/serial/calibration and raw trace/hash; command/reply or event timestamps with clock domain; raw event counts; drop/error counters; execution status, assessment and qualification separately; operator notes and cleanup. Keep private recordings/runtime artifacts in the approved local evidence store, not tracked guides. Keep keys out of logs and exports.

**Failure, recovery and cleanup:** Preserve the original failed/partial record and exact error. Follow the manual's bounded stop/recovery section and current USB ownership policy; do not reset, flash, erase, or open a physical port outside the authorized HIL transaction. Verify idle and released ownership before any authorized repeat. Never silently resume a new boot under an old run identity.

**Current software and physical status:** No qualified full voice RF path evidenced. Must separately compare useful-byte and actual voice workloads. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
