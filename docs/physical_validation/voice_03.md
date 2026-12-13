# VOICE-03 — Sustained encoded-source feasibility

**Objective and case IDs:** Execute Sustained encoded-source feasibility under the normative case ledger VOICE-03 / C1–C4. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. Both directions; declared profiles/duration and repetitions. Required bench setup: Qualified voice/RF path, fixed-rate source and bounded queue, occupancy/underflow telemetry and source/delivery audit. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). For V4.2 the documented audio assignment is INMP441 GPIO4/5/6 and MAX98357A GPIO38/39/40 at 3.3 V/6 dB; PTT GPIO47 and GPIO7 is reserved. The Homar C5 profile assigns microphone GPIO4/6/38; amplifier BCLK/LRC/DIN/SD_MODE GPIO40/41/47/48, VUSB-before-F1 5 V with external 1 kΩ SD pulldown and 12 dB GAIN to GND; PTT GPIO39. Confirm the wiring against the selected assembly. Do not connect/change wiring without following the authorized HIL transaction.

**C5 playback preflight:** For cases using the speaker, power the node through USB-C and keep the battery disconnected. The default C5 image requires an enumerated USB host. The USB-power-only image can also use a charger. Follow the [C5 power and wiring limits](../../hardware/README.md) before changing connections.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#136](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/136); required families: C1, C2; software-complete families: C1, C2; remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1 | Wide-band unacknowledged: fixed 8 encoded bytes/20 ms for 60 s (3200 bit/s), 1200-byte messages every 3 s, 4800-byte queue; three repetitions per direction. | Assess the 3–60 s interval, preserve startup/drain, source/delivery totals, occupancy, loss and underflow. |
| C2 | Wide-band stop-and-wait: same fixed producer rate, duration, queue and workload; ACK/retry policy enabled, three repetitions per direction. | Compare to C1 with source unchanged; retain retry/ACK cost and queue/delivery evidence. |
| C3 (additional runner profile, outside the two ledger families) | Slow-profile overload check: declared slower radio profile with the same producer/queue, duration and rate; three repetitions per direction. | Expose backlog, overflow or delay without slowing source; label profile and keep in-window vs eventual delivery distinct. |

### Procedure-specific action sequence

1. Independently validate source frame rate and total produced bytes/counts. Compute RF/processing/drain budgets without slowing the producer to fit the link. Save exact queue accounting and overflow policy.
2. Start the finite encoded source and RF consumption together. Sample queue occupancy at 5 Hz and emit source/consumer totals and whole-message overflow drops. Retain actual producer timestamps and message IDs.
3. Stop source generation at 60 seconds. Preserve generated, admitted, dropped, transmitted and delivered counts. Allow the declared bounded drain, recording all completion times and residual backlog.
4. Compute production rate and complete verified useful delivery rate during the declared assessment interval. Separately report eventual delivery after drain. Inspect queue trend, overflows, source-byte drops and consumer underflows.
5. Repeat profiles/directions without moving the bench. A matched reliable/unreliable series keeps source production fixed and counts retries/ACK costs separately. Do not present eventual queued delivery as in-window sustained throughput.

**Acceptance:** A feasible observation requires delivery keeping pace with the 3200 bit/s source, no growing backlog hidden by drops, and no overflow/source-loss condition during the assessed interval. Report the actual finite observation length. An infeasible finding can be a valid completed experiment; incomplete rate/queue telemetry makes the conclusion inconclusive.

**Dashboard workflow:**

1. Open **Experiments** and select **VOICE-03** from the catalog. The selected procedure matrix is the actual case entry point when shown; inspect the catalog preflight and its blocker list.
2. Set **Case group** to the authored C group (or **Default groups** only when running the complete authored plan). Set **Workload** to **Procedure defaults**; never use **Quick check** to claim full coverage. Where shown, choose **Node** (**A**, **B**, or **A and B** as required), **Direction** (**A → B**, **B → A**, or **Both directions**), **Transport**, and **Security** from this guide. The matrix owns authored sizes/repetitions; do not lower them. Use **Preview cases**, then **Select exact cases** and **Preview selected cases** when attending a bounded subset. Check every readiness blocker. Run only with **Run ready cases** or **Run ready selected cases** after exact physical prerequisites are satisfied.
3. Use **Review trusted saved window** to inspect the receiver-window receipt hash where available. If independent receiver demand/underflow observations are absent, preserve that explicit gap; the view cannot turn it into a physical pass. Retain the run/export hash and source, config, build, device/boot identities, errors, timestamps and artifact hashes.

**Physical execution steps:**

1. Check current case readiness and equipment against the dependencies above. Record unmet items as blocked with the exact reason; do not omit them from the planned case count.
2. Create/run one case at a time using the procedure manual's numbered setup, controls, direction, repetitions, measurement points and acceptance assertions. Save source bytes or immutable source hash, exact run/campaign IDs and before/after evidence.
3. Compare requested and applied configuration. Record actual node/device and boot identity, raw event/telemetry counts, errors, drop/gap counters and local clock domain for each measurement. Do not compare timestamps across boots or nodes without valid calibration.
4. After terminal status, verify stop/idle/resource/USB ownership cleanup as required. Preserve failed run evidence before recovery or rerun. A successful execution does not by itself pass the assessment; an assessment pass does not by itself establish hardware qualification.

**Expected acceptance:** Apply only the acceptance criteria in the linked procedure. For physical acceptance, all required repetitions/controls must be represented with internally consistent raw records and exports. Missing required stage observations are inconclusive; unavailable controls/capabilities are blocked; unfavorable measured performance remains a valid result and is not rewritten as success.

**Measurements and retained evidence:** Save source and recovered bytes/hashes where applicable; run/campaign/case IDs; per-node device and boot IDs; build/profile/configuration hashes; requested/applied settings; instrument model/serial/calibration and raw trace/hash; command/reply or event timestamps with clock domain; raw event counts; drop/error counters; execution status, assessment and qualification separately; operator notes and cleanup. Keep private recordings/runtime artifacts in the approved local evidence store, not tracked guides. Keep keys out of logs and exports.

**Failure, recovery and cleanup:** Preserve the original failed/partial record and exact error. Follow the manual's bounded stop/recovery section and current USB ownership policy; do not reset, flash, erase, or open a physical port outside the authorized HIL transaction. Verify idle and released ownership before any authorized repeat. Never silently resume a new boot under an old run identity.

**Current software and physical status:** Full sustained 60-second physical procedure is not qualified. Delayed store-and-forward does not establish sustained feasibility. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
