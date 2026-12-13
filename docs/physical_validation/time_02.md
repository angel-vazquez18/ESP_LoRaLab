# TIME-02 — Calibrated one-way delay

**Descoped (December 13, operator decision):** this bench has no shared-pulse wiring or timing instrument, so TIME-02 is out of scope. Preview shows every case as blocked with the scope reason. Live start and reset recovery are disabled. Saved timing evidence remains available for review. TIME-01 round-trip timing stays in scope. The text below is retained for reference.

**Objective and case IDs:** Execute Calibrated one-way delay under the normative case ledger TIME-02 / C1–C5; timed RF cases. This guide is an operator route; [the procedure manual](../test_procedures.md) and [coverage checklist](../experiment_implementation_checklist.md) remain the requirements/qualification authorities. Keep every failed, blocked, skipped and inconclusive case in the ledger.

**Hardware and instruments:** Select exactly one matched hardware profile per run. The existing bench profile is Heltec WiFi LoRa 32 V4, operator-confirmed V4.2, ESP32-S3/SX1262 at 915 MHz. Homar’s separate C5 carrier candidate is a distinct Heltec V4.3 R2 / C5 design profile with unverified assembly and printed revision; see its profile and the pending [hardware compatibility handoff](../tasks/final-hardware-compatibility.md). Do not combine the profiles, transplant pin assignments, or infer compatibility. Confirm each actual device/profile/build binding in the authorized HIL record. Both directions after calibration, repetitions; invalidate after reset/expiry. Required bench setup: Two nodes, shared 3.3 V pulse/common ground, capture inputs and source output, logic analyzer/oscilloscope with trace, matched edge mapping and uncertainty <=1000 us. **C5 timing pins are unassigned in the reviewed C5 profile. GPIO41 is amplifier word-select; do not wire a timing input there. C5 timing remains blocked until a reviewed non-conflicting board preset and approved wiring exist.** Profile and wiring authority: [hardware README](../../hardware/README.md), [existing V4.2 bench profile](../../hardware/boards/heltec_wifi_lora32_v4.json), and [Homar C5 candidate profile](../../hardware/boards/heltec_wifi_lora32_v43_homar_c5.json). The V4.2 machine-readable audio profile and C5 CAD profile have not been physically validated; reported wiring is not an independent measurement. Do not connect/change wiring without following the authorized HIL transaction.

**C5 playback preflight:** Playback requires native USB power and the battery DISCONNECTED. The amplifier is supplied from USB VBUS before F1; do not use battery power or treat USB removal/hot-unplug as safe. This is a profile limitation, not a qualified power condition; assembly and rail behavior remain unverified.

**Dependencies:** Follow the procedure manual's ordering and prerequisite gates. Where two radios are required, verify distinct persistent device identities and current boot identities for A and B. Freeze firmware/build/profile/configuration hashes, requested and applied settings, case/repetition IDs, source bytes/hash, error counters and timestamp domains before execution. Use fresh per-source/run session keys where protected sessions are authorized; never retain key material. Fixture-only results cannot satisfy physical cases.

**Lead reconciliation:** Qualification issue [#138](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/138); required families: C1, C2, C3, C4, C5; software-complete families: C1, C2, C4, C5; remaining software families: C3. Physical qualification remains open. This is the current engineering ledger disposition, not a hardware result; original evidence and source-specific earlier dispositions remain retained.




## Case matrix and execution criteria

| Case group | Exact authored condition, settings, direction and repetitions | Expected assertion and required measurements |
| --- | --- | --- |
| C1 | calibration and RF under normal load | Valid mappings use matched pulse edges, documented capture bounds and uncertainty <=1000 us. Expired, reset or malformed calibration invalidates dependent one-way samples; fresh calibration restores eligibility. Required observations: Paired pulse count/indexes, fitted scale/offset, residuals, capture skew, quantization/drift bounds, mapping age, total uncertainty, valid/invalid sample counts and each named one-way interval. |
| C2 | representative audio/processing load when included in the declared case | Valid mappings use matched pulse edges, documented capture bounds and uncertainty <=1000 us. Expired, reset or malformed calibration invalidates dependent one-way samples; fresh calibration restores eligibility. Required observations: Paired pulse count/indexes, fitted scale/offset, residuals, capture skew, quantization/drift bounds, mapping age, total uncertainty, valid/invalid sample counts and each named one-way interval. |
| C3 | missing/extra pulse | Valid mappings use matched pulse edges, documented capture bounds and uncertainty <=1000 us. Expired, reset or malformed calibration invalidates dependent one-way samples; fresh calibration restores eligibility. Required observations: Paired pulse count/indexes, fitted scale/offset, residuals, capture skew, quantization/drift bounds, mapping age, total uncertainty, valid/invalid sample counts and each named one-way interval. |
| C4 | expired calibration | Valid mappings use matched pulse edges, documented capture bounds and uncertainty <=1000 us. Expired, reset or malformed calibration invalidates dependent one-way samples; fresh calibration restores eligibility. Required observations: Paired pulse count/indexes, fitted scale/offset, residuals, capture skew, quantization/drift bounds, mapping age, total uncertainty, valid/invalid sample counts and each named one-way interval. |
| C5 | either node reset. Three repetitions per supported condition and both directions for delay samples | Valid mappings use matched pulse edges, documented capture bounds and uncertainty <=1000 us. Expired, reset or malformed calibration invalidates dependent one-way samples; fresh calibration restores eligibility. Required observations: Paired pulse count/indexes, fitted scale/offset, residuals, capture skew, quantization/drift bounds, mapping age, total uncertainty, valid/invalid sample counts and each named one-way interval. |



### Clock firmware enrollment and installation

The firmware clock source is opt-in. The checked-in V4.2 and C5 defaults do not assign clock pins; the C5 timing mapping is explicitly unavailable because GPIO41 is amplifier WS and C5 has no approved capture/source pins. Do not invent a preset or build C5 timing with generic V4.3 wiring.

For a board with a separately reviewed pin map, prepare a five-field JSON preset containing `profile_version: 1`, the exact `board_manifest_sha256`, distinct `input_gpio` and `source_gpio`, and `pulse_interval_tolerance_us` (positive and below 50000). The CMake configuration verifies the profile hash, field set, GPIO range and collision list, then embeds the preset hash. After starting ESP-IDF’s exported environment (`source /Users/anken18/.espressif/v6.0.2/esp-idf/export.sh`), build from the repository root with `idf.py -C firmware/lora_node -D LORALAB_REVIEWED_CLOCK_PRESET=/absolute/path/to/reviewed-preset.json build`; use the board’s matching ESP-IDF defaults and verify the resulting sdkconfig selects ESP32-S3 and the exact board. The CMake check requires exactly five JSON fields: a numeric profile version, exact board-manifest SHA-256, distinct in-range input/source GPIOs, and numeric pulse-interval tolerance, with no reserved-pin collision. A normal build without the preset has no firmware capture/source provider. No preset means no firmware capture/source provider; host acquisition controls remain unavailable.

Installation requires the built firmware to advertise the exact bootstrap, load and owned-clock profiles and hashes. Enroll/review the paired node capability and identities in the dashboard, select only an authorized same-run owner, configure the external 3.3 V pulse source and instrument, and acquire trace-backed edges before installing a mapping. A firmware capability or preset is not proof that pins are physically wired, safe or calibrated.

### Procedure-specific action sequence

1. Verify the board manifest: one 3.3 V source from A drives capture inputs on both A and B, with common ground and no pin conflicts. Capture A's physical edge too. Record instrument resolution, wiring and marker behavior.
2. Arm both continuous captures, then start 10 Hz pulses. Collect 32 paired rising edges and check pulse indexes/counts/intervals. Fit time_A = scale * time_B + offset_us. A missing/extra edge invalidates the batch; never shift indexes to hide it.
3. Validate capture latency/skew using instrument traces and capture markers under normal and representative load. Combine that bound, fit residual, quantization and drift extrapolation. Fit residual alone is insufficient.
4. Install mapping metadata and keep 10 Hz pulses running. Refit the latest 32 paired edges. Require total uncertainty <=1000 us and an update no older than 2 seconds, with unchanged boot/capture identities.
5. Run 100 matched RF observations x three repetitions x both directions. Report command-to-RX-done and command-to-application-acceptance separately, mapping both to the common domain and retaining uncertainty.
6. Exercise C3/C4/C5. Require dependent samples to become invalid/null with a reason; recalibrate before further valid one-way results. C5 reset-A and reset-B are distinct cases. RTT may remain separately available.

**Acceptance:** Calibration/invalidity assertions pass only with saved instrument evidence and correct rejection of invalid mappings. One-way performance remains exploratory. Do not label software-command time as exact on-air start or use USB arrival-time subtraction.

**Dashboard workflow:**

1. Open **Experiments → TIME-02**. Set **Timing repetitions**, **Direction**, and the **Representative load** declaration (profile ID/SHA). Use **Preview cases**; to narrow the run use **Select exact cases**, then **Preview selected cases**.
2. The backend explicitly gates C2 on trusted active-load overlap and C3 on a trusted pulse provider. If either gate is unmet, retain the blocked case. For ready cases use **Run ready selected cases** and **Stop matrix** for the bounded stop path; preserve stop/errors.
3. For a saved run, enter **Saved matrix run ID**, choose **Open saved run**, then use **Export run evidence ZIP** or **Export case evidence ZIP**. Retain pulse trace hashes, mapping IDs/revisions, boot IDs, time domains and uncertainty. No trace means no calibrated result.

**Physical execution steps:**

1. Check current case readiness and equipment against the dependencies above. Record unmet items as blocked with the exact reason; do not omit them from the planned case count.
2. Create/run one case at a time using the procedure manual's numbered setup, controls, direction, repetitions, measurement points and acceptance assertions. Save source bytes or immutable source hash, exact run/campaign IDs and before/after evidence.
3. Compare requested and applied configuration. Record actual node/device and boot identity, raw event/telemetry counts, errors, drop/gap counters and local clock domain for each measurement. Do not compare timestamps across boots or nodes without valid calibration.
4. After terminal status, verify stop/idle/resource/USB ownership cleanup as required. Preserve failed run evidence before recovery or rerun. A successful execution does not by itself pass the assessment; an assessment pass does not by itself establish hardware qualification.

**Expected acceptance:** Apply only the acceptance criteria in the linked procedure. For physical acceptance, all required repetitions/controls must be represented with internally consistent raw records and exports. Missing required stage observations are inconclusive; unavailable controls/capabilities are blocked; unfavorable measured performance remains a valid result and is not rewritten as success.

**Measurements and retained evidence:** Save source and recovered bytes/hashes where applicable; run/campaign/case IDs; per-node device and boot IDs; build/profile/configuration hashes; requested/applied settings; instrument model/serial/calibration and raw trace/hash; command/reply or event timestamps with clock domain; raw event counts; drop/error counters; execution status, assessment and qualification separately; operator notes and cleanup. Keep private recordings/runtime artifacts in the approved local evidence store, not tracked guides. Keep keys out of logs and exports.

**Failure, recovery and cleanup:** Preserve the original failed/partial record and exact error. Follow the manual's bounded stop/recovery section and current USB ownership policy; do not reset, flash, erase, or open a physical port outside the authorized HIL transaction. Verify idle and released ownership before any authorized repeat. Never silently resume a new boot under an old run identity.

**Current software and physical status:** Software acquisition/review path exists. Actual wiring/instrument traces and physical paired calibration are absent. Current calibrated one-way timing remains unqualified. Physical qualification remains **open** until the required physical case evidence is reviewed. Current overall dashboard/checklist counts are reported separately by the lead; no per-guide completion is implied.

**Evidence custody:** Detailed raw/private artifacts belong in the lead's local evidence store at `lead/local/hil`, with keys excluded. Preserve the approved run/export hash and access-controlled source path there; do not copy audio or private runtime data into this repository.
