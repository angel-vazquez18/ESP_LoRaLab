# PKT-01 — Message size and reconstruction

**Objective and case IDs:** Execute Message size and reconstruction under the normative case ledger PKT-01 / C1–C5. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. A↔B; unprotected then protected after SEC-01. Required bench setup: Two nodes, bounded fragmentation/reassembly, negotiated buffer limits, independent end-to-end bytes/hash. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). Do not connect/change wiring without following the authorized HIL transaction.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#86](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/86); required families: C1, C2, C3; software-complete families: C1, C2, C3; remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1 | Fragment boundaries: lengths 1,159,160,161,319,320,321,1200,48000 bytes at 160-byte fragments; 100 messages × three repetitions × both directions, or declare budgeted linked subruns. | Exact reconstructed length/hash once; expected fragment/remainder counts; retain per-fragment and message result evidence. |
| C2 | Advertised limits: each node’s negotiated maximum−1 and maximum, deduplicating lengths already in C1; 100 messages × three repetitions × both directions. | Apply each node’s actual advertised bound and verify exact reconstruction/reassembly with matched settings. |
| C3 | Oversize rejection: negotiated maximum+1 without arming, three refusals per node; then a valid small recovery control. | Deterministic refusal, unchanged idle/buffer state and successful recovery; do not send an oversized RF workload. |

### Procedure-specific action sequence

1. Confirm resource limits and required buffers before opening a session. Use fixed radio/security/ACK settings and deterministic source generation. Save expected message hash and ceil(length/160) fragment count for each message.
2. Preview each size's complete worst-case time/memory budget. Declare linked subruns if needed to preserve the designed total; do not shorten workloads silently.
3. Execute common finite runs. Collect per-fragment identity/length/acceptance and message.result, including missing-range parts and summary totals. Require exact final-fragment remainder and consistent metadata.
4. Compare reconstructed bytes/SHA-256 and exact message length against the source. Verify one application delivery per complete message and no delivery of a partial message. Record reassembly latency with its local phase definition.
5. Request the negotiated maximum plus one without arming. Require a deterministic resource/argument rejection and unchanged idle/buffer state. Return to a valid baseline and demonstrate recovery.

**Acceptance:** Every delivered message must have exact length/content and no duplicate delivery. An unsupported required size stays blocked. A supported allocation failure is a retained measured failure with cleanup evidence; it is not successful reconstruction. Unexpected metadata/length acceptance fails correctness.

**Dashboard workflow:**

1. Open **Experiments** and select **PKT-01** from the catalog. The selected procedure matrix is the actual case entry point when shown; inspect the catalog preflight and its blocker list.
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

**Current software and physical status:** Complete bounded reconstruction and physical size/boundary coverage remains open. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
