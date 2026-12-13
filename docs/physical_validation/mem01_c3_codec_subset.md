# MEM-01 C3 codec subset

**Objective / distinct task:** Reconcile the attended local C3 encode/decode subset; its result is not full MEM-01 closure.

**Case and evidence scope:** The private acquisition is run `8e711491-d4c5-4dad-822d-e27444e1301d`, procedure status completed/assessment pass for 12 planned cases, hardware_qualified=false. Independent readback records 12 encode and 6 decode operations, 7,953 observations (from the retained raw case evidence), zero acquisition mismatches and zero allocation failures. It binds A `esp-a4cb8fa21878` boot `:71` and B `esp-f85b1ba27744` boot `:144`, both Heltec V4.2 GC1109 and build `cb18b0f4…f887`; boot IDs are local to this retained record. The independent readback itself has SHA-256 `e6a758d1eca9bd0ba0618556753dfb9af8c315713ec589fca4e1b760e8575ee1`. The export index records 79 files and procedure ZIP SHA-256 `3b48a364aa21a6b5c98f9b879956c8d38763155a5143c93adf7686f210f60602`. Cleanup at 2026-12-12 16:59:58.583763 UTC verified idle, USB release, port 8000 release and deadline. Fixture limitation: six decode clips are near-silence; no speech quality, audio I/O or RF was evaluated. These checks support only partial C3 evidence, not full MEM-01 qualification.

**Hardware, instruments and dependencies:** Use the exact matching devices, boots, firmware/configuration, instrument IDs and procedure-specific controls recorded in private evidence. Never invent missing settings or infer an instrument value. Follow the applicable normative manual: [MEM-01](../test_procedures.md).

**Dashboard route and execution/review:** Open **Experiments → MEM-01**, choose C3 and Node A and B, then **Preview cases**. The local subset has 12 cases (six encode and six decode authored procedure cases); pair-run transfer/reassembly/integrated_voice cases must also be present for full C3, with both directions and three repetitions. In the **Campaigns** view select the recorded MEM-01 plan only if its exact case IDs and physical readiness match. Use **Results & exports** to reopen the saved procedure record; do not recreate its plan to replace saved evidence. Inspect/export via **Results & exports**. If a physical stage is unavailable, record that exact gate as blocked. Do not treat a plan or review widget as a physical run.

**Steps:**

1. The available independent readback already reports run ID, node/device/boot/build/schema identities, exact case status, 79 indexed acquisition files, zero hash mismatches, 12 passes, zero allocation failures, operation counts (12 encode/6 decode), 7,953 observations, and a hashed procedure ZIP. It did not read `backend.log` or private `data/`; independent review is bounded to the enumerated source/readback set. Preserve the remaining integrity limitation explicitly. Full MEM-01 remains open.
2. Audit saved original bytes and immutable source/export hashes; reconcile run/case IDs, device and boot identities, configuration, timestamps/clock domains, errors/drop counters and cleanup against the applicable procedure.
3. Keep execution status, assessment, and physical qualification as separate conclusions. Record any missing evidence, skipped checks or fixture-only results explicitly.

**Acceptance / current state:** Apply the normative procedure's acceptance criteria only. The evidence stated above supports no broader qualification claim. Preserve failures and partial observations; do not overwrite them with later reruns.

**Evidence custody and cleanup:** Keep raw evidence, private runtime data and any audio only in the approved local evidence store. Do not track keys, secrets, audio or raw runtime exports. Follow the authorized HIL access and cleanup procedure; no device access is authorized by this guide itself.
