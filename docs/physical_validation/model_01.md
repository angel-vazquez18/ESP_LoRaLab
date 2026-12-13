# MODEL-01 — Airtime and delivery model validation

**Objective and case IDs:** Execute Airtime and delivery model validation under the normative case ledger MODEL-01 / C1–C4. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. Both directions; supported profiles, isolated frames and message/retry cases. Required bench setup: Identified SX1262 radios, applied modem and frame lengths, TX markers/logic analyzer or bounded timing method, independent worksheet/vector source. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). Do not connect/change wiring without following the authorized HIL transaction.

**C5 playback preflight:** For cases using the speaker, power the node through USB-C and keep the battery disconnected. The default C5 image requires an enumerated USB host. The USB-power-only image can also use a charger. Follow the [C5 power and wiring limits](../../hardware/README.md) before changing connections.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#137](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/137); required families: C1, C2, C3; software-complete families: C1, C2, C3; remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1 | Independent numerical vectors: SF7/9/12 × BW125/250/500 kHz × CR denominators 5/8, supported LDRO and none/protected frame lengths; ten isolated frames per supported vector. | Independent worksheet agreement and exact frame accounting; record unsupported vectors as blocked. |
| C2 | Isolated frame comparison: ten observed frames for each supported C1 vector/profile, using RF markers and a declared instrument/software uncertainty. | Compare predicted vs observed airtime with timing uncertainty and residuals; do not substitute command duration for on-air time. |
| C3 | Delivery-duration comparison: 64/160/1200-byte messages, ACK off/on and one controlled retry; 10 messages × three repetitions × A→B and B→A. | Compare predicted/observed transfer and whole-transaction duration with identical phases; preserve retries, matched controls and budget containment. |

### Procedure-specific action sequence

1. Freeze model_version sx126x_lora_v1, units, valid profile domain and independent calculation source [6]. Verify exact quarter-symbol arithmetic and final microsecond ceiling against the worksheet. The attached board must match the model's radio domain.
2. Derive actual body/40-byte-header/16-byte-tag lengths and final-fragment remainder. Count DATA, ACK, retry and injected frames separately. Do not use raw PCM size as encoded voice size.
3. Compute finite message predictions including all airtimes, ACK turnaround/waits, guard/pacing, processing, faults and drain. Save nominal prediction and expanded worst-case budget separately.
4. Compare isolated frame predictions with measured on-air markers where available. Compare tx_command-to-tx_done only with its additional command/ramp/ISR contributions recorded; it is not automatically exact airtime.
5. Execute message cases and compare predicted versus observed transfer and whole-transaction durations with identical timestamp definitions. For retries compare actual observed attempts and separately assess worst-case budget containment.
6. Plot predicted versus observed values and residuals by configuration/frame type. Declare numerical rounding tolerance and the instrument/software capture uncertainty before assessment; investigate systematic offsets rather than silently tuning constants.

**Acceptance:** Golden-vector agreement is a correctness assertion. Hardware agreement uses predeclared timing uncertainty/tolerance. Whole-message predictions are exploratory where processing bounds are provisional. A disagreement blocks model-qualified previews until reconciled; retain the failed vector or case.

**Dashboard workflow:**

1. Open **Experiments → MODEL-01**. For C3, set **Delivery payload size** to each required value (64, 160 and 1200 bytes) and **Case group** to C3 before preview; retain **all** only when the authored whole series is intended. C1 numerical vectors use the available C1 plan; a saved plan is not measured RF evidence.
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

**Current software and physical status:** Numerical model plan exists; hardware marker comparison and matched physical controls remain open. C1 software vectors are not hardware qualification. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
