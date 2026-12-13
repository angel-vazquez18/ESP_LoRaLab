# SEC-02 — Altered protected packet rejection

**Objective and case IDs:** Execute Altered protected packet rejection under the normative case ledger SEC-02 / mutation cases. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. Both directions; ciphertext and tag mutations with legitimate controls. Required bench setup: Two nodes, observable post-protection mutation hook, RF CRC-valid transmission, receiver authentication-stage event and delivery counter. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). Do not connect/change wiring without following the authorized HIL transaction.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#111](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/111); required families: C1, C2; software-complete families: C1, C2 (December 13); remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1 | flip one ciphertext bit | Each mutation is observed at its intended authentication stage and rejected, with zero altered application deliveries. Legitimate before/after controls deliver correct contents. Required observations: Planned, applied, TX-confirmed and receiver-observed stimuli; authentication rejections; unexpected accepted/delivered counts; legitimate-control outcomes and telemetry completeness. RF or serial loss is a separate outcome. |
| C2 | flip one tag bit. Select a valid offset in each actual frame, use xor_mask 1, ACK disabled and a 64-byte known message. Run each case three times in both directions with legitimate controls immediately before and after | Each mutation is observed at its intended authentication stage and rejected, with zero altered application deliveries. Legitimate before/after controls deliver correct contents. Required observations: Planned, applied, TX-confirmed and receiver-observed stimuli; authentication rejections; unexpected accepted/delivered counts; legitimate-control outcomes and telemetry completeness. RF or serial loss is a separate outcome. |

### Procedure-specific action sequence

1. Save the exact build, declared fault hook, injection UUID, node, target message/fragment/attempt, frame length and byte offset. Use a new run/session and reserve fault/drain airtime.
2. Establish a positive control under the same radio/security settings and verify its complete application payload.
3. Arm tx_after_protect plus xor_byte on the sender for the chosen frame. Protect normally, mutate only the declared ciphertext or tag byte, and transmit without re-encrypting. The radio must calculate its CRC over the mutated bytes.
4. Capture fault.applied, confirmed target TX and receiver rx.frame with a valid RF CRC. Require rx.rejected at the authentication stage for the target, and no new accepted fragment or application message from it.
5. Clear the injection and complete the legitimate after-control. Repeat independently for the tag/ciphertext variants and reverse direction; keep each observation linked to its injection identity.

**Acceptance:** Pass requires both valid controls, confirmed intended receiver-stage arrival, authentication rejection and zero altered application delivery. An RF CRC rejection does not satisfy this test. An unobserved target or missing rejection event is inconclusive. Any altered application delivery is a correctness failure.

**Dashboard workflow:**

1. Connect two nodes whose image enables `CONFIG_LORALAB_LAB_FAULTS` (the current C5 images do). Open **Experiments → SEC-02**, select C1 and/or C2, directions and repetitions, preview, then **Run ready selected cases**. Each case runs a before control, the mutated case and an after control. The mutated case uses its own fresh session, `tx_after_protect` + `xor_byte` (mask 1) on the declared ciphertext or tag byte, and ACK disabled.
2. The case passes only with both matched controls, the confirmed mutated TX, a CRC-valid arrival matching the mutated wire digest, and an `authentication`-stage `rx.rejected` (`authentication_failed`). The changed digest and zero altered delivery are also required. A CRC rejection or missing receiver event is inconclusive.
3. Export the case evidence ZIP. **Review saved rejection evidence** and the attended bundle review remain available for retained records. Live acquisition needs the separately authorized HIL window; software fixtures never qualify hardware.

**Physical execution steps:**

1. Check current case readiness and equipment against the dependencies above. Record unmet items as blocked with the exact reason; do not omit them from the planned case count.
2. Create/run one case at a time using the procedure manual's numbered setup, controls, direction, repetitions, measurement points and acceptance assertions. Save source bytes or immutable source hash, exact run/campaign IDs and before/after evidence.
3. Compare requested and applied configuration. Record actual node/device and boot identity, raw event/telemetry counts, errors, drop/gap counters and local clock domain for each measurement. Do not compare timestamps across boots or nodes without valid calibration.
4. After terminal status, verify stop/idle/resource/USB ownership cleanup as required. Preserve failed run evidence before recovery or rerun. A successful execution does not by itself pass the assessment; an assessment pass does not by itself establish hardware qualification.

**Expected acceptance:** Apply only the acceptance criteria in the linked procedure. For physical acceptance, all required repetitions/controls must be represented with internally consistent raw records and exports. Missing required stage observations are inconclusive; unavailable controls/capabilities are blocked; unfavorable measured performance remains a valid result and is not rewritten as success.

**Measurements and retained evidence:** Save source and recovered bytes/hashes where applicable; run/campaign/case IDs; per-node device and boot IDs; build/profile/configuration hashes; requested/applied settings; instrument model/serial/calibration and raw trace/hash; command/reply or event timestamps with clock domain; raw event counts; drop/error counters; execution status, assessment and qualification separately; operator notes and cleanup. Keep private recordings/runtime artifacts in the approved local evidence store, not tracked guides. Keep keys out of logs and exports.

**Failure, recovery and cleanup:** Preserve the original failed/partial record and exact error. Follow the manual's bounded stop/recovery section and current USB ownership policy; do not reset, flash, erase, or open a physical port outside the authorized HIL transaction. Verify idle and released ownership before any authorized repeat. Never silently resume a new boot under an old run identity.

**Current software and physical status:** Live C1/C2 execution is restored (December 13) and verified in native two-node checks in both directions; saved-case review remains available. RF CRC rejection is inconclusive. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
