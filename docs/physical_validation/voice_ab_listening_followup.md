# VOICE listening A→B follow-up

**Objective / distinct task:** Preserve and resolve the two listening attempts as distinct physical observations; do not merge them into a passing trial.

**Case and evidence scope:** The first attended A→B run `3938acc3-88ac-4e3f-9141-2d32bc0f765a` completed capture, encode, protected RF delivery, receiver decode and playback on A `esp-a4cb8fa21878` boot `:72` and B `esp-f85b1ba27744` boot `:145` (same recorded build `cb18b0f4…f887`, board-manifest hash `1da5acc7…878a`, and schema hash `ea836540…5cbd`). Its exact profile was 24,000 microphone samples at 8 kHz, AES-128-GCM, 915 MHz/SF7/BW125 kHz/CR 4/5/+2 dBm, 160-byte fragments, ACK/retries disabled. Execution completed, but the operator heard playback and did not confirm intelligible speech; independent assessment failed intelligibility. Its one-way latency is invalid because there is no valid cross-node clock calibration. The second A→B run `ec465eab-c2b3-4ea9-b92d-13756e68770f` used A boot `:73` and B boot `:146`, and completed its software-controlled voice path but the attended listening gate expired; closeout verified idle, backend/listener release, USB release and clean cleanup before deadline. Neither is a passing intelligibility assessment, and the expired rating is not a zero score.

**Hardware, instruments and dependencies:** Use the exact matching devices, boots, firmware/configuration, instrument IDs and procedure-specific controls recorded in private evidence. Never invent missing settings or infer an instrument value. Follow the applicable normative manual: [VOICE-04](../test_procedures.md).

**Dashboard route and execution/review:** Open **Experiments → VOICE-04** and inspect the saved microphone case review. A fresh attended case requires **Require calibrated timing for this microphone case**, **Check case readiness**, operator readiness, **Start attended microphone case**, and a physical listening response after playback. The second case is an expired listening gate and must stay unrated; do not recreate that response in the UI. Inspect/export via **Results & exports**. If a physical stage is unavailable, record that exact gate as blocked. Do not treat a plan or review widget as a physical run.

**Steps:**

1. For a new authorized listening case, reference the original private evidence by run ID and its saved source/receiver artifact hashes; use randomized clip/listener identifiers and the required five-point rubric; record actual playback route, listener, rating and notes. Keep the first result as its own qualitative unfavorable observation; second remains expired/unrated. Retain clean cleanup as execution evidence only. Do not copy audio into the guide or tracked repository.
2. Audit saved original bytes and immutable source/export hashes; reconcile run/case IDs, device and boot identities, configuration, timestamps/clock domains, errors/drop counters and cleanup against the applicable procedure.
3. Keep execution status, assessment, and physical qualification as separate conclusions. Record any missing evidence, skipped checks or fixture-only results explicitly.

**Acceptance / current state:** Apply the normative procedure's acceptance criteria only. The evidence stated above supports no broader qualification claim. Preserve failures and partial observations; do not overwrite them with later reruns.

**Evidence custody and cleanup:** Keep raw evidence, private runtime data and any audio only in the approved local evidence store. Do not track keys, secrets, audio or raw runtime exports. Follow the authorized HIL access and cleanup procedure; no device access is authorized by this guide itself.
