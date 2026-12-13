# Task: final-node software integration and release evidence

Historical candidate handoff. The coverage and blockers below refer to its recorded source. For the December 13 scope and current regression disposition, see [engineering status](../status.md).

## Ownership

Lead worktree: `/Users/anken18/Documents/ESP_LoRaLab-milestones`, branch `dev/coordinated-implementation`, base `0b4201bb7c1dc5b46649a5c4291876baf628a696`. Existing uncommitted changes are retained. No commit, push, merge, tag or release publication is authorized or performed.

Workers used explicitly assigned Luna medium for guide/evidence work, Sol medium for dashboard and ordinary host work, and Sol high for firmware, trusted timing/integration and independent review. Every assignment used an isolated detached linked worktree, the existing `scripts/task_claims.py` and the single `local/sync-20261209/execution-readiness/cli-claims` state directory. Initial leases were 60 minutes with 25-minute checkpoints. All implementation/review claims have been released after sealed handoffs. Shared contracts, generated artifacts, integrated status and GitHub reconciliation remained lead-owned.

## Context

The procedure manual, catalog, CDR and qualification checklist remain acceptance authorities. The current derived progress ledger is [procedure-progress.json](../../local/sync-20261209/execution-readiness/final-node-integration/procedure-progress.json), alongside the [historical release-readiness assessment](../../local/sync-20261209/execution-readiness/final-node-integration/release-readiness.md). Historical ledgers and original evidence indices remain unchanged.

## Scope and acceptance

- Accepted software coverage: **21/23 complete implementations, live host paths and dashboard workflows; 78/81 required families; three generic campaign workflows**. This includes required attended workflows where implemented. Procedure matrices preserve their authored session, message and repetition boundaries; they do not make wiring/listening unattended.
- Physical qualification: **0/23**. No physical operations were performed in this software-only final-node sprint. All earlier board measurements keep their original device, boot, build and source identities.
- Homar C5 compatibility is an opt-in CAD-derived profile. See [hardware comparison and unresolved confirmations](final-hardware-compatibility.md), [hardware references](../../hardware/README.md) and [final-node acceptance](../physical_validation/homar_c5_acceptance.md). The existing V4.2 profile is preserved.
- SEC-02 C1/C2 live acquisition remains unavailable after an execution safeguard. The supported attended sealed-bundle review/export is implemented. TIME-02 C3 lacks an independent production pulse-intervention controller for an identified instrument. Final C5 timing pins and measured bounds also require human/instrument review. Supplemental loaded invalidity variants are unsupported and receive no credit.

## Decisions

C5 microphone pins are SCK4/WS6/SD38. Amplifier BCLK40/LRCLK41/DIN47 and active-high SD48 replace the older audio wiring; PTT39 and OLED17/18/21 are optional. Playback is USB-powered with the battery disconnected. GPIO41 cannot serve as a timing pin. No compile-only clock preset is approved as physical wiring or a deployment candidate.

The integrated finite RF, security and voice architecture is retained. Homar's standalone implementations are references, not replacements. Compact C5 enrollment preserves the known fingerprint and typed fixed electrical constants; actual operation results retain their observations. All-enabled enrollment measured 3,944 bytes under the unchanged 4,096-byte limit.

The independent receiver reader records its own scheduled reads and original slot hashes. Retained archive occupancy includes expired unconsumed slots; it is not future-playout queue occupancy. The fixed native schedule produced 19 observed underflows and 20 eventual deliveries per direction, alongside a separate 3,200 bit/s application-delivery window. These are software fixture findings, not hardware performance.

## Work and verification

The accepted increments include complete PKT-02 C3/C4 custody/exports, PKT-03 C3, SEC-03 C1/C2, TIME-02 C2 processing, VOICE-04 calibrated capture-to-playback handoffs, VOICE-03 independent receiver demand and MODEL-01 original bracketing controls/trusted timing. The dashboard uses the existing authoritative backend for execution, assessment and export.

Independent review packets are [first closure](../../local/sync-20261209/execution-readiness/final-node-integration/review-final/REVIEW.md) and [consumer/MODEL closure](../../local/sync-20261209/execution-readiness/final-node-integration/closure-review/REVIEW.md). They include actual native serial paths, original artifact byte/hash checks, all 18 timed VOICE-04 microphone slots, receiver journal failure custody, signed MODEL bindings, and browser/download verification. ESP-IDF 6.0.2 C5 and legacy builds passed; exact artifacts/configurations are retained in the local evidence packet.

The applicable frozen regression is recorded in `local/sync-20261209/execution-readiness/final-node-integration/final-regression/`. It selects 2,513 tests and enforces the unchanged 138-ID exclusion inventory, exact repository-root node IDs and per-process source imports. The initial run found one C5 test expecting fixed electrical fields in raw compact enrollment. The corrected test checks the exact fingerprinted typed profile and retains every electrical/completion assertion; its whole 44-test module passed. Initial failures and successful rechecks remain separate evidence. Final shard completion is recorded in the release assessment rather than presumed here.

Reproducible engineering preparation uses the existing commands:

```sh
uv sync --project testbed --locked
npm --prefix testbed/frontend ci
testbed/.venv/bin/ruff check testbed/src testbed/tests scripts
testbed/.venv/bin/python scripts/generate_contract.py --check
python3 scripts/check_repository.py
python3 scripts/vendor_codec2.py --check
npm --prefix testbed/frontend run build
npm --prefix testbed/frontend run format:check
```

Use the retained guarded regression driver and frozen inventory to reproduce this sprint's applicable test scope; `make check` without those exclusions is a different scope. Missing/excluded checks are not passed checks. Build ordinary C5 USB firmware with the existing managed builder. For a reviewed clock-enabled candidate, call the existing `scripts/hil_firmware.py` Python API `build_firmware(..., reviewed_clock_preset=Path(...))` with the actual approved five-field preset; it captures original bytes, binds the input digest and verifies the embedded fingerprint. Firmware build and fixture checks never authorize physical deployment. The managed deployment policy separately requires an approved clean candidate, exact device/build/manifest and carrier fingerprint, verified backup and exclusive ownership.

## Handoff

Outstanding physical instructions are indexed under [physical validation](../physical_validation/README.md), including all 23 procedures, C5 acceptance, SEC-04 matched recovery, MEM-01 codec and remaining cases, calibrated timing, secure voice/listening, MODEL controls and the 86 dB RF investigation. Require renewed bounded authorization when Homar's actual nodes are available. Keep private recordings, backups and keys out of published artifacts.

GitHub implementation issues #49, #96, #101 and #106 and their cards are completed with software provenance and physical references. SEC-02 #100 was reopened because the actual live runner is incomplete; TIME-02 #103 remains open. The package issue #108 is a separate evidence disposition. Physical qualification issues remain open.

Known evidence limitations: the failed exploratory native consumer attempt retains only its failure log and readback hashes; its transient raw directory is unavailable and excluded from acceptance. Successful native originals are sealed. The interrupted matched SEC-04 packet's 25 other indexed files match, but `independent-assessment.json` differs from its historical digest. Preserve both hashes and the old index; do not promote that study to qualification or silently replace history.

Next concrete actions are to complete final regression/integrity closeout, obtain Homar's as-built timing/interface decisions and an identified intervention fixture for TIME-02 C3, then perform separately authorized physical qualification. SEC-02 live acquisition remains explicitly gated; supported attended evidence review is available. No remaining unknown is represented as a successful-looking stub.
