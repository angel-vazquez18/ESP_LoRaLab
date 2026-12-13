# PKT-02 — Fragment loss duplication and ordering

**Objective and case IDs:** Execute Fragment loss duplication and ordering under the normative case ledger PKT-02 / fault variants. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. Both directions; intact/drop/duplicate/reordered cases with repetitions. Required bench setup: Two nodes, controlled logical fault hook with recorded injection location, receiver missing-index reports, reassembly cleanup evidence. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). Do not connect/change wiring without following the authorized HIL transaction.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#110](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/110); required families: C1, C2, C3, C4; software-complete families: C1, C2, C3, C4; remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| Authored case plan | A 1200-byte deterministic message; useful fragment sizes 16, 64, 160 and protected maximum 199 where supported. ACK disabled, fixed qualified security/radio. C1 intact | Intact, duplicated and reordered series reconstruct exactly once. A controlled missing fragment yields an explicit bounded incomplete result with correct missing indexes and no partial application delivery. Required observations: Expected/accepted/missing indexes, injected versus natural loss, arrival order, duplicates/rejections, content hash, completion/timeout, duration and memory recovery. Do not combine deliberate drops with natural RF-loss estimates. |
| C2 | drop one middle fragment | Intact, duplicated and reordered series reconstruct exactly once. A controlled missing fragment yields an explicit bounded incomplete result with correct missing indexes and no partial application delivery. Required observations: Expected/accepted/missing indexes, injected versus natural loss, arrival order, duplicates/rejections, content hash, completion/timeout, duration and memory recovery. Do not combine deliberate drops with natural RF-loss estimates. |
| C3 | duplicate one fragment | Intact, duplicated and reordered series reconstruct exactly once. A controlled missing fragment yields an explicit bounded incomplete result with correct missing indexes and no partial application delivery. Required observations: Expected/accepted/missing indexes, injected versus natural loss, arrival order, duplicates/rejections, content hash, completion/timeout, duration and memory recovery. Do not combine deliberate drops with natural RF-loss estimates. |
| C4 | reverse a four-fragment block within one message. Use 10 messages x three repetitions x both directions for each combination | Intact, duplicated and reordered series reconstruct exactly once. A controlled missing fragment yields an explicit bounded incomplete result with correct missing indexes and no partial application delivery. Required observations: Expected/accepted/missing indexes, injected versus natural loss, arrival order, duplicates/rejections, content hash, completion/timeout, duration and memory recovery. Do not combine deliberate drops with natural RF-loss estimates. |

### Procedure-specific action sequence

1. Compute fragment counts and exact index/last-fragment lengths. Select a middle target in message 3 and a four-fragment reorder block. Retain the expected byte/hash result and reassembly deadline.
2. Run intact controls. For C2 install receiver rx_before_reassembly plus drop on the named target. Confirm the fragment passed validation before the controlled drop and was not marked accepted/replay-consumed for insertion.
3. After the declared deadline, require a failed/incomplete message and exact missing-index evidence. Confirm no partial application delivery; a later independent message must still reconstruct normally.
4. For C3 use tx_schedule duplicate to transmit exact retained bytes. Require one unique insertion and at most one application delivery, with a separate duplicate/replay event. For C4 reverse a block of at most 32 fragments, staying inside one message and the replay window.
5. Require unseen authenticated reordered fragments to be accepted and complete the correct message. Repeat at each fragment size and direction with new sessions. Clear injections and finish a final intact control.

**Acceptance:** Intact/duplicate/reordered cases require exact reconstruction and no extra delivery. The missing-fragment case passes its negative assertion through bounded failure and zero partial delivery. Missing fault arrival or incomplete missing-range telemetry is inconclusive. Reassembly timeout must not become an unbounded wait.

**Dashboard workflow:**

1. Open **Experiments → PKT-02** and use **Procedure matrix** to select the authored case family, fragment size, direction, repetition and its matched intact control. Keep the procedure matrix selection tied to the exact case and run.
2. **Lab Trials** is a separate ad hoc route; use it only for a separately labeled exploratory trial, not as a substitute for the authored PKT-02 matrix. If the selected authored fault or evidence field is unavailable, record blocked/inconclusive rather than using software fixture evidence as hardware proof.
3. Inspect saved records in **Results & exports**; preserve original frames/hashes, receiver observation stage, delivery counters, errors and cleanup.

**Physical execution steps:**

1. Check current case readiness and equipment against the dependencies above. Record unmet items as blocked with the exact reason; do not omit them from the planned case count.
2. Create/run one case at a time using the procedure manual's numbered setup, controls, direction, repetitions, measurement points and acceptance assertions. Save source bytes or immutable source hash, exact run/campaign IDs and before/after evidence.
3. Compare requested and applied configuration. Record actual node/device and boot identity, raw event/telemetry counts, errors, drop/gap counters and local clock domain for each measurement. Do not compare timestamps across boots or nodes without valid calibration.
4. After terminal status, verify stop/idle/resource/USB ownership cleanup as required. Preserve failed run evidence before recovery or rerun. A successful execution does not by itself pass the assessment; an assessment pass does not by itself establish hardware qualification.

**Expected acceptance:** Apply only the acceptance criteria in the linked procedure. For physical acceptance, all required repetitions/controls must be represented with internally consistent raw records and exports. Missing required stage observations are inconclusive; unavailable controls/capabilities are blocked; unfavorable measured performance remains a valid result and is not rewritten as success.

**Measurements and retained evidence:** Save source and recovered bytes/hashes where applicable; run/campaign/case IDs; per-node device and boot IDs; build/profile/configuration hashes; requested/applied settings; instrument model/serial/calibration and raw trace/hash; command/reply or event timestamps with clock domain; raw event counts; drop/error counters; execution status, assessment and qualification separately; operator notes and cleanup. Keep private recordings/runtime artifacts in the approved local evidence store, not tracked guides. Keep keys out of logs and exports.

**Failure, recovery and cleanup:** Preserve the original failed/partial record and exact error. Follow the manual's bounded stop/recovery section and current USB ownership policy; do not reset, flash, erase, or open a physical port outside the authorized HIL transaction. Verify idle and released ownership before any authorized repeat. Never silently resume a new boot under an old run identity.

**Current software and physical status:** All required software families have independently reviewed execution and export coverage; final combined regression is a separate release gate.  Native software support exists, but physical fault-hook coverage/recovery remains open. Label logical injected loss; do not call it natural RF loss. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
