# PKT-03 — ACK and retry behavior

**Objective and case IDs:** Execute ACK and retry behavior under the normative case ledger PKT-03 / retry policy cases. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. Both directions; no ACK and 0/1/2 retry policies. Required bench setup: Two nodes, stop-and-wait, ACK suppression/fault hook, exact original/attempt/accept/delivery reconciliation. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). Do not connect/change wiring without following the authorized HIL transaction.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#131](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/131); required families: C1, C2, C3, C4; software-complete families: C1, C2, C3, C4; remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1 | Intact positive control across no-ACK/no-retry and stop-and-wait policies (0, 1, 2 retries): 321-byte messages, 160-byte fragments, 10 messages × three repetitions × both directions. | Match source/settings and verify delivery, protected bytes, ACK/retry counts and no duplicate application delivery. |
| C2 | First-attempt receiver pre-reassembly drop of message 3 fragment 1 across no-ACK/no-retry and stop-and-wait 0/1/2-retry policies; 321-byte messages, 160-byte fragments, 10 × three × both directions. | Retain applied fault, exact attempt identities and eventual result; no-retry remains a bounded failure. |
| C3 | Suppress a valid ACK after insertion, and separately test `ack_bad_tag` and `ack_wrong_reference`; use the 1/2-retry policies, 321-byte workload, 10 × three × both directions, with positive controls. | Repeated DATA is retry_duplicate, valid re-ACK occurs, and application delivery remains exactly once. |
| C4 | Drop every allowed attempt for one target across no-ACK/no-retry and stop-and-wait 0/1/2-retry policies; same workload, three repetitions per direction. | Bounded retry exhaustion with explicit failure; preserve attempts, errors and successful follow-up recovery. |

### Procedure-specific action sequence

1. Save each policy's timeout: ACK turnaround 20000 us plus ACK airtime plus margin 80000 us. Preview the total budget and retain source/fragment hashes. Apply receiver-side drops or ACK suppression on the correct node.
2. Run matched no-fault baselines. Drop message 3's fragment 1 before reassembly on its first attempt. Verify no-ACK behavior, then repeat under each reliable policy without changing useful bytes or placement.
3. On retries require byte-identical DATA frame digest, unchanged original sequence/nonce and increasing attempt index. Count a retry as an attempt, not another original packet. Require eventual delivery only when an allowed attempt actually reaches acceptance.
4. Suppress one receiver ACK after successful DATA insertion. Require a repeated DATA classification of retry_duplicate, a new valid ACK and no second application delivery. Invalid/wrong-reference ACK fixtures must not acknowledge the DATA.
5. Drop every permitted attempt for one target. Require timeout/retry exhaustion within its budget, explicit message failure and bounded continuation/stop according to the declared case. Clear hooks and show successful recovery.

**Acceptance:** Pass policy assertions when attempts never exceed 1 + max_retries, correct retries recover when observed, exhaustion is bounded and application delivery stays unique. Unobserved or unexplained stimuli are inconclusive. Compare performance without inventing a required improvement.

**Dashboard workflow:**

1. Open **Experiments → PKT-03 → Procedure matrix**. **Lab Trials** is a separate ad hoc workflow; its single trial does not execute the authored case set. Use the matrix for prescribed coverage.
2. Select the required **Case group**, **Both directions**, and **Procedure defaults**. The matrix fixes the case sizes, policies and three repetitions. Use **Preview cases** and inspect every generated slot, capability blocker and airtime/deadline budget. For an attended bounded subset use **Select exact cases** and **Preview selected cases**; retain the selected plan hash and acquire authorization for that exact scope before running.
3. Both devices must advertise the exact bounded laboratory producer capability and compatible execution schemas. For Homar C5 this requires the independently approved `homar-c5-lab` firmware manifest; a generic V4.3 label or the ordinary C5 USB image is insufficient. Verify each actual device/build/carrier binding and current clean health in **Bench**. Software fixtures and earlier V4.2 builds do not establish this prerequisite.
4. Select **Run ready selected cases** (or **Run ready cases** only for the approved complete plan). The backend owns sequencing and controls; do not manually send legacy fault commands alongside it. Monitor the active case and use **Stop procedure** for a bounded cancellation. Do not resume a changed boot under the old run.
5. Inspect each terminal case's observed assertions, controls, exact original byte hashes, attempts, errors and cleanup. Download the selected case ZIP and original linked radio ZIPs in **Results & exports**. SEC-03's case index records the child run IDs; retrieve those original radio exports separately when they are not nested. Saved evidence review is supplementary and does not acquire a new physical case.

**Physical execution steps:**

1. Check current case readiness and equipment against the dependencies above. Record unmet items as blocked with the exact reason; do not omit them from the planned case count.
2. Create/run one case at a time using the procedure manual's numbered setup, controls, direction, repetitions, measurement points and acceptance assertions. Save source bytes or immutable source hash, exact run/campaign IDs and before/after evidence.
3. Compare requested and applied configuration. Record actual node/device and boot identity, raw event/telemetry counts, errors, drop/gap counters and local clock domain for each measurement. Do not compare timestamps across boots or nodes without valid calibration.
4. After terminal status, verify stop/idle/resource/USB ownership cleanup as required. Preserve failed run evidence before recovery or rerun. A successful execution does not by itself pass the assessment; an assessment pass does not by itself establish hardware qualification.

**Expected acceptance:** Apply only the acceptance criteria in the linked procedure. For physical acceptance, all required repetitions/controls must be represented with internally consistent raw records and exports. Missing required stage observations are inconclusive; unavailable controls/capabilities are blocked; unfavorable measured performance remains a valid result and is not rewritten as success.

**Measurements and retained evidence:** Save source and recovered bytes/hashes where applicable; run/campaign/case IDs; per-node device and boot IDs; build/profile/configuration hashes; requested/applied settings; instrument model/serial/calibration and raw trace/hash; command/reply or event timestamps with clock domain; raw event counts; drop/error counters; execution status, assessment and qualification separately; operator notes and cleanup. Keep private recordings/runtime artifacts in the approved local evidence store, not tracked guides. Keep keys out of logs and exports.

**Failure, recovery and cleanup:** Preserve the original failed/partial record and exact error. Follow the manual's bounded stop/recovery section and current USB ownership policy; do not reset, flash, erase, or open a physical port outside the authorized HIL transaction. Verify idle and released ownership before any authorized repeat. Never silently resume a new boot under an old run identity.

**Current software and physical status:** All required software families have independently reviewed execution and export coverage; final combined regression is a separate release gate.  Required physical delivery, ACK-loss, exhaustion and recovery cases are not evidenced. Never weaken replay protection to make retries pass. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
