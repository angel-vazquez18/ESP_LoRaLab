# RF 86 dB reference equipment investigation

**Objective / distinct task:** Determine whether the cited 86 dB attenuation/reference condition can be reproduced with available calibrated equipment; this is an investigation task, not an added CDR procedure.

**Case and evidence scope:** The required reference equipment is absent from the evidence inventory. No 86 dB measurement is established. Do not infer attenuation from node RSSI/SNR.

**Hardware, instruments and dependencies:** Use the exact matching devices, boots, firmware/configuration, instrument IDs and procedure-specific controls recorded in private evidence. Never invent missing settings or infer an instrument value. Follow the applicable normative manual: [RF procedures](../test_procedures.md).

**Dashboard route and execution/review:** Open **Experiments**, select the matching procedure, and inspect its preflight/case review. For TIME-02, use **Clock evidence review** and **TIME-02 acquisition review**; for MODEL-01 use **Save MODEL-01 C1 plan** only for numerical cases; for other cases use the visible matching procedure matrix or saved evidence view. Inspect/export via **Results & exports**. If a physical stage is unavailable, record that exact gate as blocked. Do not treat a plan or review widget as a physical run.

**Steps:**

1. Inventory available attenuators, cables, connectors, power ratings and calibration certificates locally. If the chain cannot be assembled and independently verified, retain the reference condition as blocked and ask the lead to assign acquisition/alternate-study disposition. Do not substitute a guessed placement or claim the CDR procedures are physically qualified.
2. Audit saved original bytes and immutable source/export hashes; reconcile run/case IDs, device and boot identities, configuration, timestamps/clock domains, errors/drop counters and cleanup against the applicable procedure.
3. Keep execution status, assessment, and physical qualification as separate conclusions. Record any missing evidence, skipped checks or fixture-only results explicitly.

**Acceptance / current state:** Apply the normative procedure's acceptance criteria only. The evidence stated above supports no broader qualification claim. Preserve failures and partial observations; do not overwrite them with later reruns.

**Evidence custody and cleanup:** Keep raw evidence, private runtime data and any audio only in the approved local evidence store. Do not track keys, secrets, audio or raw runtime exports. Follow the authorized HIL access and cleanup procedure; no device access is authorized by this guide itself.
