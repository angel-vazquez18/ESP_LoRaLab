# Experiment implementation and host controllability audit

December 10, 2026 engineering review of the integrated dirty checkout at
`0b4201bb7c1dc5b46649a5c4291876baf628a696`. The inventory binds 1,496 exact input
paths. Implementation and qualification remain independent. The manual, catalog,
contract and qualification checklist retain authority for their requirements.

## Readiness counts

| Question | Result |
| --- | --- |
| Fully implemented core procedure workflows | **3 of 23** — IF-01, SEC-04 and VOICE-01. IF-01 and VOICE-01 include prescribed attended phases through the existing host. |
| Complete live host execution paths | **3** including attended host workflows. **1**, SEC-04, has a single complete procedure workflow without separate attended acquisition or evidence binding. |
| Entire procedure controllable through the dashboard | **1**, SEC-04. **21** show live matrix controls, and **12** expose all fixed controls for their current runner scope. |
| Entire procedure controllable through the CLI | **0** at full start-to-evidence scope. **21** have matrix preview/start/status and supported control commands. Dedicated procedure export and guarded matrix start/stop are gaps. |
| Partial and offline-only | **18 partial**, **2 offline only** for the prescribed study, TIME-02 and VOICE-04. |
| Generic automated campaigns | **17** contribute currently supported child workloads, **6** lack a qualifying generic child path, **0** can execute as a complete named procedure. IF-03 and OPS-01 C7 have their own partial inner-campaign paths. |
| Additional firmware work | **3 direct** — SEC-03 C2, PKT-03 invalid-ACK coverage and TIME-02 live timing. **5** when VOICE-03 and VOICE-04's inherited timing dependencies are included. |
| Additional backend or procedure-runner work | **20** — nine substantive execution/assessment/instrumentation gaps and eleven additional exact-profile or duration gaps. The shared campaign adapter and CLI parity are measured separately. |
| Additional dashboard work | **12** have public procedure-specific controls or presentation gaps. Common exact-case/campaign and settings provenance changes will affect shared views. |
| Blocked exclusively by hardware or human prerequisites | **3** at core procedure-runner scope. **0** across every requested dashboard, CLI and campaign capability. |
| Full physical qualification | **0 of 23**. All 23 qualification issues remain open. |

The readiness matrix distinguishes **COMPLETE**, **PARTIAL**, **OFFLINE ONLY**,
**MANUAL DEPENDENCY**, **BLOCKED**, **NOT IMPLEMENTED** and **UNKNOWN** where
applicable. COMPLETE requires the prescribed software chain and verification.
A documented manual case input can coexist with complete implementation.
Dashboard/CLI completeness additionally requires the entire procedure's
configuration, start, stop, result and evidence workflow through that interface.
SEC-04 exposes the numeric distribution and terminal evidence ZIP. Cross-case
crypto charts can be derived from that data.

## Findings that control release readiness

- The pinned backend exposes 21 native procedure registrations. TIME-02
  imports saved paired-pulse evidence. VOICE-04 reviews saved stage/artifact and
  listening evidence, including 18 fixed-reference study slots. Neither offers
  its prescribed live acquisition runner.
- The generic campaign planner accepts all 23 procedure references and preflight
  blocks all 23. IF-03 currently expands six authored 100-message cases into
  600 one-message sessions. OPS-01 C7 checks the 100-child plan and nominal split
  but lacks verified runtime enforcement of the linked 30-minute batch bounds
  and the required observed navigation and Stop sequence.
- The common procedure calls for 14 dBm unless overridden. RF-01–03
  use it, and RF-04 intentionally compares seven requested levels with a low
  control and fixed receiver. Other matrix builders hardcode 2 dBm or a shorter
  child deadline. The earlier 2 dBm delivery smoke is a separately scoped
  test. Before accepting full coverage, align the profile and clarify which
  nominal limits apply to explicitly split child windows.
- The audit reproduced a VOICE-02 case that passed using a historical hearing
  note after saved voice inspection correctly rejected the linked playback boot.
  The shared inspected playback evidence must drive assessment. VOICE-03 can
  generate and measure finite source behavior, with verified eventual delivery
  evidence. Receiver timing for the required sender's 3–60 s window remains
  unavailable.
- Native defensive ACK and long-window replay checks, offline C2 verification,
  and compiled timing capture are evidence of supported components. The missing
  live contracts, orchestration and evidence gates still prevent those required
  cases from being completed.
- Source audit and verification used isolated fixtures. The lead's targeted
  run passed 77 tests, and the firmware reviewer passed 33 timing checks and
  verified six retained builds. The surface review passed offline CLI,
  TypeScript and server-rendering probes. Its headless browser exited before
  rendering. Browser interactions remain unverified in this audit. The prior
  full software run retained 1,418 passing cases and one MEM-01 fixture failure
  on its own source. The later paced-fixture correction has a separate 31-test
  result. Historical physical run and artifact provenance remains intact.

## Evidence and next gate

- [23-procedure readiness matrix](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/readiness-matrix.md) and [machine-readable audit](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/audit-matrix.json).
- [81-family case assessment](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/case-coverage.md), [2,904 concrete compiled plan rows](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/compiled-plan-rows.jsonl), and [explicit missing live slots](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/missing-live-case-slots.json).
- [Dashboard and CLI matrices](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/host-controls.md) and [measurement and evidence assessment](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/measurement-and-evidence.md).
- [Campaign readiness, physical queue and human interventions](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/campaign-and-physical.md).
- [Prioritized implementation backlog](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/gap-backlog.md) and [independent reconciliation](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/adjudication-review/report.json).
- [Source manifest](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/source-manifest.json) and [artifact checksums](../../local/sync-20261209/execution-readiness/experiment-host-audit-20261210/SHA256SUMS).

Comprehensive qualification is blocked on exact workload/profile alignment,
the VOICE-02 evidence correction, the remaining live security and clock
capabilities, and correct campaign boundaries. The separately bounded
bidirectional protected DATA and voice smoke can proceed once the operator,
approved window and live prerequisites are established. No physical operation,
implementation change or GitHub write occurred in this audit. The GitHub review
confirmed all 23 dedicated issues open in M8 and read the eight milestone
records. [M8 — Timing and complete validation](https://github.com/angel-vazquez18/ESP_LoRaLab/milestone/8)
