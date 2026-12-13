# SEC-04 matched heap recovery study

**Objective / distinct task:** Study the memory-recovery obligation attached to SEC-04 timed crypto; cases are the matched pre-active, active, post-cleanup and idle observations for the same node/boot/configuration.

**Case and evidence scope:** The December 12 matched SEC-04 run `bf53e897-0218-41d2-a90a-0129a6cf0b3f` stopped at B second 16-byte repetition when drops changed 0→1, preserving 13 completed cases and 14 diagnostic exports. Execution is failed, assessment inconclusive, hardware validation false, and clean timely USB release did not clear quarantine because the closeout assertion remained unconfirmed. A did not recover to the sealed pre-active heap envelope. The earlier 96,000 timed operations and original source evidence are preserved; do not collapse them with the later failed matched run. Full SEC-04 qualification remains open.

**Hardware, instruments and dependencies:** Use the exact matching devices, boots, firmware/configuration, instrument IDs and procedure-specific controls recorded in private evidence. Never invent missing settings or infer an instrument value. Follow the applicable normative manual: [SEC-04](../test_procedures.md).

**Dashboard route and execution/review:** Open **Experiments → SEC-04**, review its physical preflight, and use the **SEC-04 campaign plan** only for timed cases when the physical node is eligible. The matched heap recovery review is separate and requires original run ID and same-boot memory evidence; do not rerun or mutate the original case to recreate its baseline. Inspect/export via **Results & exports**. If a physical stage is unavailable, record that exact gate as blocked. Do not treat a plan or review widget as a physical run.

**Steps:**

1. Acquire matched observations on the same boot and configuration; keep timed-operation source/export hashes and case/run IDs; verify each cleanup and post-idle sampling; reconcile all drop/errors; report the residual delta and allocator attribution as open if unresolved. Do not replace the original timed runs.
2. Audit saved original bytes and immutable source/export hashes; reconcile run/case IDs, device and boot identities, configuration, timestamps/clock domains, errors/drop counters and cleanup against the applicable procedure.
3. Keep execution status, assessment, and physical qualification as separate conclusions. Record any missing evidence, skipped checks or fixture-only results explicitly.

**Acceptance / current state:** Apply the normative procedure's acceptance criteria only. The evidence stated above supports no broader qualification claim. Preserve failures and partial observations; do not overwrite them with later reruns.

**Evidence custody and cleanup:** Keep raw evidence, private runtime data and any audio only in the approved local evidence store. Do not track keys, secrets, audio or raw runtime exports. Follow the authorized HIL access and cleanup procedure; no device access is authorized by this guide itself.
