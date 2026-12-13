# TIME-02 calibrated timing readiness

**Descoped (December 13, operator decision):** this bench has no shared-pulse wiring or timing instrument, so TIME-02 is out of scope. Preview shows every case as blocked with the scope reason. Live start and reset recovery are disabled. Saved timing evidence remains available for review. TIME-01 round-trip timing stays in scope. The text below is retained for reference.

**Objective / distinct task:** Resolve actual paired physical calibration and RF timing evidence for TIME-02.

**Case and evidence scope:** Current software includes acquisition and review workflows, but no saved instrument trace or physical paired calibration is supplied in the assigned source snapshot. Current status remains unqualified.

**Hardware, instruments and dependencies:** Use the exact matching devices, boots, firmware/configuration, instrument IDs and procedure-specific controls recorded in private evidence. Never invent missing settings or infer an instrument value. Follow the applicable normative manual: [TIME-02](../test_procedures.md).

**Dashboard route and execution/review:** Open **Experiments**, select the matching procedure, and inspect its preflight/case review. For TIME-02, use **Clock evidence review** and **TIME-02 acquisition review**; for MODEL-01 use **Save MODEL-01 C1 plan** only for numerical cases; for other cases use the visible matching procedure matrix or saved evidence view. Inspect/export via **Results & exports**. If a physical stage is unavailable, record that exact gate as blocked. Do not treat a plan or review widget as a physical run.

**Steps:**

1. Before any timed RF case, document shared 3.3 V pulse/common ground and both capture paths, instrument identity/calibration, raw matched edges, mapping revisions, capture/skew uncertainty, total uncertainty and expiry/reset invalidation. Require <=1000 us uncertainty as the procedure specifies. Dashboard route is Experiments → TIME-02 → Clock evidence review / TIME-02 acquisition review. Without raw trace and valid mapping, mark dependent one-way measurements unavailable.
2. Audit saved original bytes and immutable source/export hashes; reconcile run/case IDs, device and boot identities, configuration, timestamps/clock domains, errors/drop counters and cleanup against the applicable procedure.
3. Keep execution status, assessment, and physical qualification as separate conclusions. Record any missing evidence, skipped checks or fixture-only results explicitly.

**Acceptance / current state:** Apply the normative procedure's acceptance criteria only. The evidence stated above supports no broader qualification claim. Preserve failures and partial observations; do not overwrite them with later reruns.

**Evidence custody and cleanup:** Keep raw evidence, private runtime data and any audio only in the approved local evidence store. Do not track keys, secrets, audio or raw runtime exports. Follow the authorized HIL access and cleanup procedure; no device access is authorized by this guide itself.
