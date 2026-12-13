# TIME-01 — Round-trip delay

**Objective and case IDs:** Execute Round-trip delay under the normative case ledger TIME-01 / 16, 64, 160-byte workloads. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Use the profile matching the actual assembly. The active pair uses the Homar C5 carrier with Heltec V4.3 R2. Record each device, boot, board profile and installed build at enrollment. Earlier V4.2 measurements retain their original provenance. Both directions and repetitions. Required bench setup: Two nodes, verified echo, node-local timestamp phase evidence, finite timeout and signal/content records. Profile and wiring authority: [hardware README](../../hardware/README.md), [legacy V4.2 profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). Do not connect/change wiring without following the authorized HIL transaction.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#113](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/113); required families: C1, C2; software-complete families: C1, C2; remaining software families: none. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.

## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1 | Matched echoes: 16, 64 and 160-byte single-fragment payloads, each with no security and AES-GCM after SEC-01 qualification; 100 requests × three repetitions × both directions. | Echo matches exactly one request/reference and yields sender-local RTT. Retain successful/invalid/late counts, contents, settings and timestamp phase. |
| C2 | Controlled missing reply: 64-byte unprotected request, one bounded missing-reply case per repetition × both directions; the host stops the responder and confirms it is idle before starting the requester. | Require requester timeout and responder operator-stop records under the ten-second bound; keep C1 matched-echo results as the independent positive series. Retain request/deadline timestamps, stop/readback and timeout reason. |

### Procedure-specific action sequence

1. Verify both nodes' clock resolution and timestamp definitions. The requester records tx_command_us immediately before the radio command; the same node records echo_reply_accepted after validation. This interval includes radio/peer turnaround and both airtimes.
2. Prepare the exact request count, interval/timeout and source hashes. Arm the responder before starting the requester. Require each reply to echo the original bytes, reference the request frame and use the responder's own fresh frame sequence.
3. Match successful replies by session/source/reference and verify contents. Compute RTT only from the requester's local timestamps. Exclude unrelated, duplicate, invalid or late replies from success samples while retaining their outcomes.
4. Record timed-out requests separately. Run a controlled missing-reply case to verify bounded timeout and no fabricated zero-delay sample. Do not calculate delay from USB receive-time differences.
5. Repeat directions and matched profiles/settings. Plot individual observations and an ECDF/histogram with n, median and nearest-rank p95. Keep failed requests visible and annotate low sample counts.

**Acceptance:** Correct matching, verified echo contents, valid local timing and bounded timeout are correctness assertions. Delay is exploratory unless a target was agreed. A no-reply condition is not a zero RTT; its latency is unavailable. One-way claims require TIME-02.

**Dashboard workflow:**

1. Open **Experiments** and select **TIME-01** from the catalog. The selected procedure matrix is the actual case entry point when shown; inspect the catalog preflight and its blocker list.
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

**Current software and physical status:** Physical echo timing matrix remains open. RTT is local elapsed timing; no cross-node sync claim. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
