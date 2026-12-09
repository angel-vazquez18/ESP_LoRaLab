# Coordinated sprint baseline and execution order

## Synchronization

December 9, 2026. The development branch is
`dev/coordinated-implementation` in `~/Documents/ESP_LoRaLab-milestones`.
Its local checkpoint at `17da7b1c466bf25af296e6e51e76e595ffeffae1` preserves the
native agent, HIL, and pilot changes. The local reference
`checkpoint/architecture-pilot-20261209` preserves that checkpoint.
The lead fetched `origin` and rebased the local development branch onto
`584d84dfdca97dc4370d397e87e19078cb7cde5a`. That remote main was already an
ancestor of the integration branch, so the rebase replayed no commits.
PR #274 and its published head `47776604ec5f6342b338b145c9541de59a75f451`
provide the two additional SPI and evidence commits. Preserve that separate PR
history. The primary audio-qualification checkout retains its independent work.

The role config, HIL build, and task workflow pilot worktrees were reconciled
against the checkpoint. Each modified or new pilot file exists in the
integration checkout either byte-for-byte or with the later reviewed changes.
Keep the temporary worktrees as inactive records of the pilot. New workers
derive from the verified development tip, with the exact SHA recorded in
their handoffs. The lead records the exact tested tip, test log and build
provenance in the ignored local verification directory `local/sync-20261209/`.

## Homar's integrated contributions

| Upstream work | Effect on the sprint |
| --- | --- |
| PR #272, `584d84d` | The merged profile, SX1262 startup checks and dashboard readiness already expose the V4.3 radio state and preserve speaker playback workload. The later full-frame DMA fix is present through PR #274. Skip duplicate bring-up implementation. Keep PCB identification, full IF-02, finite TX/recovery and sweep qualification open. |
| PR #271, `a8f84fe`, and cancellation fix `8531d09` | Protected numbered messages and the PKT-02 single-session matrix are already integrated with retry, recovery and cancellation fixtures. Global Stop cancels the owning procedure before its nested trial. Use the shared runner. Verify actual damaged/replayed packets, repeated cases, cleanup and stop behavior on the approved lab profile. |
| PRs #198, #204, #207 and #212 | The KiCad carrier and C5, R4 and R7 development history are present. R7 is the active enclosure. Avoid redoing enclosure design or treating archived revisions as release candidates. Keep PCB/connector fit and fabrication inspection separate from the current two-node USB bench. |
| PRs #177, #184, #185, #190 and #191 | The local audio and isolated LoRa voice snapshots, comparison visuals and diagnostic notes can support methods and provenance. Keep the branch’s ESP-IDF and host procedure evidence distinct from those historical experiments. |
| PR #273, `e71768a` | Homar's open report PR already contains the LaTeX draft and R7/C5 figures. Coordinate evidence additions with the draft owner. Reserve work for checking claims and collecting synchronized-release evidence. |

No newer merged commits arrived after the approved SPI base at the initial
fetch. Keep PR #273 separate pending normal review. The software and wiring
requirements remain those in the project brief, contract and procedure book.

## Requirements traceability

The procedure book and [qualification checklist](../experiment_implementation_checklist.md)
remain authoritative for exact cases, repetitions and acceptance. This table
only routes remaining implementation or evidence work.

| Procedure | Existing capability and evidence | Work remaining |
| --- | --- | --- |
| IF-01 | Shared USB and UART protocol cases. Attended USB health run passed after enrollment. | Understand unexpected USB resets, confirm same-board role reversal for #13, and collect full framing, ownership, recovery and transport evidence on the reviewed image. |
| IF-02 and IF-03 | Bounded verified DATA runner, campaigns, restart persistence and paired source/recovered evidence. Four full-frame baseline checks passed. | Complete the 1/64/159/160-byte controls and repeats. Qualify host restart, refresh, selected reruns and linked campaign execution. |
| RF-01 through RF-04 | Applied setting readback, finite RF runners and sweep comparisons. Prior CR quick run has twelve protected transfers. | Complete paired SF, BW, CR and power matrices under a verified configuration and retain losses, baselines and recovery records. |
| SEC-01 through SEC-04 | AES-128-GCM source/session controls, native vectors and physical protected smoke evidence. Existing fault and timing machinery. | Complete matched profiles, alteration/replay and expected rejection, key-mismatch/recovery and per-node crypto timing cases. Check exact replay runner gaps in #101 rather than recreating the window. |
| PKT-01 through PKT-03 | Finite fragment/reassembly, shared protected numbered cases and bounded ACK/recovery paths. | Reuse #92–#95 for lab-profile matrix validation. Finish remaining #96 integration/evidence gaps and qualify both directions, duplicate recovery and exhausted retries. |
| TIME-01 and TIME-02 | Echo RTT and saved/rolling clock fits are implemented. | Measure physical RTT. Implement and verify the live shared-pulse generator/capture and then validate #49, #84 and #103 with instrument traces. |
| MEM-01 | Sampled stage/buffer observations and bounded recovery runner. | Collect the full per-node measurements and repeat all applicable audio, RF and failure cases. |
| VOICE-01 through VOICE-04 | Local PCM/Codec 2, staged protected clip handling and sustained-source machinery have software coverage. V4.3 playback image disables capture because the original mic WS collides with RF control GPIO5. | Approve compatible wiring, verify local capture and listening, then measure protected voice, sustained feasibility, delay and intelligibility. Do not substitute reference playback for working live capture. |
| MODEL-01 and OPS-01 | Numerical budget comparisons plus physical lifecycle and operations runners. | Verify measured airtime against the model. Collect disconnect, reset, host restart, fault and telemetry-gap evidence, two 60-minute physical observations and the separate 100-case fixture campaign. |

The GitHub readback showed 149 issues and eight milestones, with 34 issues
closed as completed and 115 open. Use issue closure reasons and the shared
procedure evidence to reconcile Project fields. Preserve open issues whose
physical acceptance criteria remain outstanding. In particular the attended
USB pilot used two distinct nodes in their assigned roles, while #13 requires
the same board tested as both A and B after #10. Milestones remain open until
their own acceptance criteria are satisfied.

## Firmware compatibility and physical gate

The firmware, board manifest and contract trees match the previously deployed
`30717ed` source. The last attended run recognized matching device IDs,
board-manifest SHA `1da5acc7fab4a506a8957507fd9dd32f83fc7fc1ff3c203d20402f0ff633878a`
and generated control digest
`ea836540f956cd4c6748453aaa0dd94d76b6d151166c53a42c570842db5a5cbd`.
The V4.3 playback and lab build bundles are new software artifacts with their
own build identities; the USB pilot did not validate a deployment of either
bundle. Preserve the known-good image and attended evidence. The expiring
USB-only pilot policy ended after cleanup. New USB, RF, flash, reset, and
instrumented operations need the corresponding operator-approved policy.
A new physical smoke run is reserved for an authorized change of the deployed
firmware, profile, hardware setup or behavior under test.

The enrollment reboot is a prerequisite for any workflow that requires boot
continuity. The boards reported ESP-IDF USB reset at enrollment and held stable
for the subsequent health cycles. See the [USB pilot evidence](multi-agent-pilot.md#attended-usb-pilot).

## Initial assignments and schedule

| Workstream | Initial owner | First scope and dependency |
| --- | --- | --- |
| USB ownership and HIL | Host/HIL, with Homar for bench observations | Investigate boot preservation in the existing serial opener and control lifecycle. Preserve raw evidence and use isolated software fixtures. Attach physical troubleshooting only under a renewed approved policy. |
| V4.3 audio integration | Firmware and Homar | Review active carrier/pin profiles and propose a safe mic WS reassignment. Coordinate any shared board-profile or wiring update with the lead before edits and get operator approval before changing hardware. |
| Live timing | Timing and Homar | Define the shared-pulse generator/capture and measurement uncertainty against #49/#84/#103. Reserve separate task scope until GPIO/profile ownership is settled with firmware. |
| Release evidence and report | Evidence, Angel and Homar | Reconcile existing physical exports and requirements. Coordinate with Homar's PR #273 for report sections. Record prototype CAD and early trial provenance separately. |

Start with boot-preserving enrollment, then run safe RF/link and transport
evidence batches while the audio and timing setups are being resolved. Secure
voice and calibrated one-way measurements depend on those setups. Report and
demo preparation can proceed in parallel once the execution gate is met.
December 13 is a planning target. Bench authorization, wiring and available
instruments, the two-hour physical observations and remaining repetitions
determine whether the target is feasible. The course submission and demo
deadlines still need confirmation. See [operating instructions](../multi_agent_operations.md).
