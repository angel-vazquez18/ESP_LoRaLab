# Release evidence and demonstration

Status as of December 9, 2026. The software evidence index and demo plan are ready
for review. Issue [#108](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/108)
remains open. An attended bench window, physical demo evidence and complete
qualification are pending.

## Ownership and traceability

`release-editor` owns this handoff in the `release-evidence` worktree at
`0b4201bb7c1dc5b46649a5c4291876baf628a696`. The lead owns the issue ledger,
integration and release decisions. Angel owns host setup, analysis and exports.
Homar owns embedded and hardware evidence and the draft report at
[PR #273](https://github.com/angel-vazquez18/ESP_LoRaLab/pull/273). Its recorded
draft head is `e71768acee2c48a85378738cc664896a7c61c605`. The synchronized
source includes the SPI change from separately reviewed
[PR #274](https://github.com/angel-vazquez18/ESP_LoRaLab/pull/274), which was
open and unmerged at readiness. Use the lead's current checkpoint for any later
change in status.

For each result, record implementation, software verification, code review,
integration or merge, physical evidence, and full qualification independently.
Use the observed execution outcome, assessment and cleanup for each case.
The [procedure book](../test_procedures.md#evidence-package-and-recovery-checklist)
and [qualification checklist](../experiment_implementation_checklist.md)
define acceptance. The release index inherits status from the lead's 149-row
issue ledger. It leaves all 23 full procedure qualifications open.

## Saved evidence index

Paths beginning with `local/` identify ignored records in the lead checkout.
Give reviewers controlled access as approved. Keep raw recordings, device
backups and local runtime data outside tracked artifacts. Preserve the unedited
original with its hash and create separate, separately hashed report extracts.

| Evidence or provenance | Verified scope | Remaining limit |
| --- | --- | --- |
| Synchronized checkout, `local/sync-20261209/make-check.log` and `execution-readiness/focused-verification.log` in the same directory | Saved logs report 1,291 suite passes and 66 focused passes. The suite log includes lint, frontend build, contract and repository checks. Both logs report the existing Starlette deprecation warning. | Historical software verification. Run the applicable checks again against the final candidate and record the new SHA and results. |
| USB-only pilot, `local/hil/usb-pilot-20261209T233233Z/summary.json` and `if01-evidence.zip` | Archive SHA-256 and all four members checked. Run `ea9a4f3d-7a02-42a3-aeb5-e633cc65ecb7` completed with a passing three-cycle partial assessment. Each enrolled boot stayed stable through the check. The saved run records idle and release. | Enrollment coincided with reported USB resets. Boot-preserving open and the USB/UART, role, ownership and recovery matrix remain pending. |
| V4.2 GC1109 bundle, `local/sync-20261209/v42-audio/manifest.json`, and deployment `local/hil/v42-deploy-radio-20261210T000923Z/summary.json` | Independently checked all six build lengths and SHA-256 values. Both deployment records match the checked manifest and app digests and report verified writes. ESP-IDF v6.0.2, source SHA above, build `cb18b0f4e9c1382901fa6326766bc7d7ce63f39659773a33dc0ba3df1cf9f887`. Post-deployment serial run `3fc11327-128a-452a-9c1c-e6069ed061a1` completed and passed its partial assessment. | The earlier app-only writes and backup checks describe that session. Record printed revision photos, pin confirmation and current live identity for the release. Keep full backups private. |
| V4.2 DATA, four deployment exports, eight exports under `local/hil/v42-radio-audio-session-20261209/{baseline,swapped}/`, and four under `local/hil/v42-logical-role-swap-20261209/role-swap/` | All 16 ZIP hashes and exact member inventories validated. Each hardware record used one clear DATA original at 915 MHz and +2 dBm, with a verified boot/build binding, independently reproduced source and recovered bytes, one delivery, and idle cleanup. Deployment used 64/215-byte payloads in both directions. The 77–78 dB gap remained in the same physical direction after logical role reversal. | Clear DATA smoke and diagnostic observations. Keep native/earlier protected runs on their own provenance. This evidence leaves protected V4.2 delivery and all prescribed boundary/control repetitions pending. |
| Local V4.2 audio, `local/hil/v42-radio-audio-session-20261209/session-summary.json` | For each node, reviewed the saved heard-tone observation, nonzero 24,000-sample capture, zero clipped samples and verified local 48,000 → 1,200 → 48,000-byte Codec 2 round trip. The summary records both ports released. | Summary metadata reviewed. Local voice output controls, sample clock, physical remote playback and authenticated RF delivery still need their own records. |

## Qualification still required

The issue numbers route the remaining evidence. Use each procedure's prescribed
case matrix, repetitions, directions and stop/recovery assertions for sign-off.

| Procedure | Qualification issue and required evidence |
| --- | --- |
| IF-01 | #31. Perform the real USB/UART C1–C6 matrix, both role and required transport assignments, competing ownership, malformed input, lease and fresh recovery, with boot attribution. |
| IF-02 | #61. Complete bidirectional 1/64/159/160-byte boundaries and repetitions, controlled mismatch, receive timeout, stop and fresh follow-up. |
| IF-03 | #133. Finish a physical campaign including reload, interruption, restart, selected reruns, export and recovery. |
| RF-01 | #139. Measure full SF7–12 supported cohorts in both directions with paired baselines, applied settings, loss and receive observations. |
| RF-02 | #140. Measure 125/250/500 kHz supported cohorts, baseline drift and both directions. |
| RF-03 | #141. Complete the 4/5–4/8 matched cohorts, receive records and baseline drift checks on the release setup. |
| RF-04 | #142. Approve and run the supported-power sweep with applied settings, measured receive evidence and baseline controls. |
| SEC-01 | #78. Match protected and clear cohorts, sizes, applied settings and processing/airtime evidence. Show wrong-key and mismatch rejection, fresh recovery and key lifecycle. |
| SEC-02 | #111. Establish physical, CRC-valid arrival after the declared post-protection alteration, authentication rejection, zero delivery and a successful following control. |
| SEC-03 | #112, pending #101. Exercise exact same-session immediate and long-window replays, with the 132-original C2 runner, retained bytes, same-session fresh controls and all repetitions. |
| SEC-04 | #66. Collect both nodes' first/warm/1,000-operation timing, tag and copy controls at 16/64/160/199 bytes, raw distributions and timer metadata. |
| PKT-01 | #86. Measure physical fragment boundaries, large and negotiated limits, oversize refusal, repeated reconstruction and cleanup. |
| PKT-02 | #110. Use approved matching lab images and numbered intact/drop/duplicate/reordered cases for four fragment capacities, both directions and all repeats. |
| PKT-03 | #131, pending #96. Complete the invalid and wrong-reference ACK runner and measure physical policy baselines, loss, retry, suppression, exhaustion and recovery. |
| TIME-01 | #113. Collect requester-local RTT and timeout distributions in both directions. Leave absent RTT null with a reason. |
| TIME-02 | #138, pending #46/#49/#103/#134. Verify approved live pulse and capture, instrumented skew, calibration freshness/invalidation and recovered valid RF timestamps in both directions. |
| MEM-01 | #109. Measure both nodes' stage/buffer timelines, configured bounds, failed cases and memory recovery. |
| VOICE-01 | #59. Record prescribed local clips and utterances on both nodes, quiet control, audible speech, sample clock and recovery. |
| VOICE-02 | #104. Obtain live and reference clip delivery in both directions, encoded equality, physical receiver listening, both matched data controls and repetitions. |
| VOICE-03 | #136. Run the 60-second encoded-source cases per profile and direction. Preserve accounted backlogs, losses, drain and measured capacity shortfalls. |
| VOICE-04 | #114, pending #106 and TIME-02. Complete the three-clip runner, valid stage timing ledger, physical playback and coded listener ratings. |
| MODEL-01 | #137. Compare qualified measured airtime or instrument traces with matching model settings and retries, with residuals, tolerance and exclusions. |
| OPS-01 | #135. Exercise physical USB/reset/restart/gaps, cleanup, stable idle and loaded windows, and the 100-case linked physical campaign required by the procedure revision. Preserve the fixture run independently. |

For [#108](https://github.com/angel-vazquez18/ESP_LoRaLab/issues/108), also
track #89 and the readiness ledger's 14 open physical validation or integration
issues. Several cover prerequisite evidence shared by the rows above, such as
board/pin provenance, stable control and recovery, requested hardware fault
cases and measured capture skew.

## Attended demonstration checklist

This is a planned delivery smoke, with protected known DATA first and live
microphone capture second. The designated operator must have explicit approval
and live prerequisites for any physical action. Obtain the exact allowed window,
one operator/backend, USB lifecycle and recovery bounds, fixed setup, RF budget,
listener/capture consent and retention terms from the lead's private
`initial-attended-bench-request.md` and any later approval record. Software
preparation is independent of bench approval.

1. **Preflight.** Record the host commit, installed app build, exact schema
   digests and radio, GCM, artifact, codec, capture and playback capabilities
   from two distinct identified V4.2 GC1109 boards. Confirm board markings,
   speaker and microphone wiring, 915 MHz antennas and stable physical placement.
   Verify released USB/backend ownership and use one attended loopback backend
   on port 8000 with a private data directory. Only under the approved USB
   lifecycle, enroll both endpoints and retain the 30-second idle observation
   and partial three-cycle serial check. Check stable post-enrollment boot IDs
   and record any allowed transition. See the
   [operator runbook](../multi_agent_operations.md#managed-physical-bench).
2. **DATA-AB, then DATA-BA.** Run one 64-byte seed-743 message (message ID 1)
   using `radio-start --direction DIRECTION --security aes128_gcm --message-bytes 64
   --timeout-ms 10000`. Add `--preview` first. Use `A_TO_B`, then `B_TO_A`.
   Confirm applied modem/link settings (915 MHz, SF7, 125 kHz, CR 4/5, +2 dBm,
   160-byte fragment capacity, 50 ms guard, no ACK or retries). Check one
   authenticated original and one delivery, exact original/recovered bytes and
   SHA-256 `23ba5aff34305fd81aea721044b5f208bbd49b1f6b87f4a73598046d8672de82`.
   Require both directions and cleanup before continuing. Save the run status
   and `radio-export` ZIP for each. See the [DATA workflow](../physical_radio_runs.md).
3. **VOICE-AB, then VOICE-BA.** On the same settings and direction order use
   `voice-start --source microphone --direction DIRECTION --samples 24000
   --timeout-ms 30000 --no-comparisons --sf 7 --bandwidth 125000 --coding-rate 5
   --power 2 --ack none --retries 0 --guard-us 50000` after `--check`.
   Capture a fresh, nonsensitive phrase each way and listen at the actual
   remote speaker after capture ends. Record hearing and intelligibility as a
   separate listener observation via `voice-listening`. Check the non-silent
   48,000-byte PCM capture, 150 Codec 2 frames yielding 1,200 encoded bytes,
   authenticated exact sent/recovered encoded equality before decode, receiver
   PCM sample count and playback completion. Save the voice status, its linked
   RF export, the separate source/encoded/recovered/decoded artifacts via
   `voice-save` and receiver listening notes. See the
   [voice workflow](../secure_voice_workflows.md#api-and-cli).
4. **Bounds and cleanup.** Under the current proposal, use four starts, 18
   modeled original frames and no repeats, with a 6,000 ms aggregate modeled
   RF ceiling (5,657.088 ms planned) and 80,000 ms aggregate RF deadline
   reservations. Consult the actual approval for authoritative limits. Stop
   using the exact `radio-stop` or `voice-stop` run ID if identity, ownership,
   requested/applied settings, required evidence, budget or delivery diverges.
   Preserve partial results and both initiating and cleanup errors. Verify
   physical cessation against the approved cutoff, both nodes idle, sessions
   closed, owned resources released, then close both USB endpoints and end the
   attended backend. Uncertain idle or release keeps the bench reserved pending
   separately approved operator recovery.
5. **Evidence verification.** For each case retain settings, boot/build/schema
   identities, timestamp domains, original/attempt/delivery counts, antenna
   placement, RSSI/SNR when observed, assessment and cleanup. Compare SHA-256
   for each ZIP member to its manifest and verify exact member coverage before
   recording the outer ZIP hash. Hash the separate voice files, inspection,
   listening record and final case ledger in the private archive. Recompute the
   known DATA hash from its recipe and compare both exported byte sequences.
   Compare voice encoded bytes as bytes and hash the decoded file on its own.
   Keep the approved retention terms with the evidence receipt and restrict raw
   audio access. Keep session key material out of all records.
6. **Interpretation.** Record each direction independently. Attribute software
   stage times to their own clocks. Report physical hearing separately from
   successful RF reassembly and playback driver completion. Sustained voice,
   calibrated one-way or acoustic delay, missed-packet controls and complete
   procedure coverage require the qualified evidence above.

## Report and release handoff

- Give Homar a provenance sheet for the draft report with CDR requirement,
  procedure and case/repetition, observed claim, run and export IDs, raw hashes,
  workload/sample count, settings, clock domain, analysis method, exclusions,
  cleanup, and whether supporting evidence is fixture, physical smoke or full
  qualification. Keep the source commit, firmware build and measured bench
  assembly attached to every claim. Distinguish archived prototype CAD from
  the assembly on which measurements were made.
- Package macOS host/setup and verification instructions, approved app-only
  build/deploy and attended restore procedures, actual wiring and board photos,
  UI and log screenshots, reproducible tables and plots, non-secret evidence
  references and hashes, known limitations, dependency/license citations, final
  slides and demo steps. Reuse [development](../development.md),
  [hardware wiring](../../hardware/README.md) and the
  [operator runbook](../multi_agent_operations.md).
- Have an independent reviewer regenerate representative counts/plots and
  hashes from the release candidate's artifacts and check every attempted case,
  interruption, exclusion and cleanup. Record missing prerequisites and
  review, integration and qualification dispositions independently. Confirm
  the course schedule, locate the PDR source and resolve the CDR settings
  persistence interpretation before final sign-off. Report only evidence
  cleared for disclosure.

This checkout's review was software-only. Verified local CSV and ZIP
inventories, selected metadata, within-archive hashes, known DATA source and
recovered bytes, build bundle lengths and hashes, and procedure/issue
traceability. The previously saved suite checks were read from logs. No fresh
test suite, device operation, audio recording or listening session was
performed. Next, review the evidence crosswalk for #273 and prepare a private
receipt for the first approved demo results.

## December 10 completion sprint release evidence

The current sprint scope is engineering verification and release readiness.
The independent release delta binds the completed audit to the exact
source-pinned integration checkpoint and distinguishes fixture, build,
physical smoke and qualification records. Keep historical measurements on
their original firmware, host, settings and device identities.
[Private release delta and checksums](../../local/sync-20261209/execution-readiness/experiment-completion-20261210/verification/delta.json)

Retain formal readiness counts only with the exact procedure workload and
assertions. The IF-03 six-session and OPS-01 C7 four-batch software fixtures
demonstrate their authored workload boundaries. No bench gate was
exercised. VOICE-04 JSON may include transcripts, utterance instructions
and listening notes. Audio and these metadata stay in private evidence.
Session keys, credentials and private flash backups stay outside the
release package.

The [completion release manifest](../../local/sync-20261209/execution-readiness/experiment-completion-20261210/release-manifest.json)
binds the broad check and the later scoped verification to their source
inventories. The [procedure progress ledger](../../local/sync-20261209/execution-readiness/experiment-completion-20261210/procedure-progress.json)
records the exact completed case families, remaining coverage, and
separate dashboard and physical qualification fields. VOICE-01 C3
exports a separate case-bound listening record, preserving the
original procedure assessment.

## December 11 software closure evidence

The follow-up [release readiness record](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/release-readiness.md)
links the current 23-procedure ledger, source, software results and attended
qualification queue. The [integrity verifier](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/closure-release-integrity/reproducibility.md)
reconstructs the source overlays and rehashes eligible previously compiled
firmware. Source snapshots distinguish the full regression from the later
RF and packet checks. The designated bench approvals and qualification
records remain separate.

The subsequent engineering delta verifies trusted TIME-02 C1 admission,
VOICE-04 saved timing and listening custody, VOICE-03 offline window
provenance, and MODEL-01 C3 predeclared host timing. It preserves the sealed
2,154-test candidate and its 223 release checksums. Use the scoped software
checks and native/browser fixtures as evidence for this delta. Complete
procedure, live path, dashboard, campaign and physical qualification counts
remain at the prior checkpoint. [Engineering delta readiness](../../local/sync-20261209/execution-readiness/procedure-closure-20261211/followup-readiness.md)
