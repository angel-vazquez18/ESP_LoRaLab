# Task: Establish the multi-agent pilot

Status: software checks and the attended USB health run passed. Both boards
reported USB resets during enrollment. Boot-preserving enrollment and physical
deployment remain open.

## Ownership and scope

The lead holds integration for PR #274 head
`47776604ec5f6342b338b145c9541de59a75f451` in
`~/Documents/ESP_LoRaLab-milestones`. Parallel native workers used separate
linked worktrees for role configuration, temporary task ownership, and build
and deployment tooling. Independent review covered the HIL guard, recovery and
firmware backup checks. The original primary checkout is separate and retains
its existing work. GitHub Project 3 remained authoritative. The eight milestone
counts totaled 149 issues, 34 closed and 115 open during the audit.

## Verification

- Desktop agents implemented three disjoint slices in linked worktrees. Codex
  CLI 0.175.0, with `multi_agent_v2` enabled for the pilot, spawned a worker,
  waited, and received `ROLE_OK`. Named role selection itself was unavailable
  on that CLI spawn surface. The runbook records explicit CLI model selection.
  Sol was used in the CLI delegation check. Astra xhigh returned the expected
  result in a separate read-only availability check.
- Focused software checks
  `uv run --project testbed --no-sync pytest scripts/tests testbed/tests/test_hil_coordination.py testbed/tests/test_run_lifecycle_host.py -q`
  passed 52 cases. Covered concurrent task claims, worker limits, stale claims,
  exact HTTP grants, interprocess bench exclusion, lease checks before transmit,
  persisted RF budget, and app/backup validation
  with fixture ROM responses. The full host suite passed 1,247 tests. The separate
  tooling suite passed 44 tests. Ruff, dashboard build and formatting, generated
  contracts, repository invariants and pinned Codec 2 resources all passed. The
  test client emitted one Starlette dependency deprecation warning.
- `hil.py build --profile v43-playback` compiled under ESP-IDF v6.0.2. The
  verified software bundle from the integrated worktree recorded dirty status,
  firmware build ID `ad7d820fbe14d0e0ff0f9ac0d0b860fec891bcb1f386e127a8e317727f49c8ef`
  and app SHA-256 `b653ca4fa833d65edbe73d191bbd21b92ad6e3f4e60b6ec70337d063c159bd24`.
  `hil.py verify-build` independently rehashed it. Its provenance marks it
  ineligible for managed deployment.
- Archived prior firmware `30717ed` is preserved privately in ignored
  `local/hil/known-good-30717ed/`. The app SHA-256 is
  `ba1444cddd9536637a762e583bceaf9abd52e0799531fb7577fbdc7488b1a5fa`.
  The archive is marked for reference. It has no approved deployment manifest.

## Physical boundary

The read-only status check found both native USB endpoints. The existing
dashboard reported both disconnected after ownership errors. Its cached
identity records show the V4.3 KCT8103L profile and firmware `30717ed`.
Node A is `esp-a4cb8fa21878` and B is `esp-f85b1ba27744`. Cached identity and
USB enumeration do not certify board revision, fresh health, matching loaded
firmware or readiness for a new run.

The earlier RF evidence includes four unprotected and twelve protected
single-frame transfers. Full IF-02 and RF-03 remain open. The software pilot
sent no RF, opened no serial port, flashed no device, and changed no wiring.
RF, flash and recovery qualification each require explicit operating policy scope
and later observations.

## Attended USB pilot

December 9, 2026, 6:32 p.m. EST. The approved policy was limited to enrollment
and three serial health cycles per node, with zero RF budget, a 15-minute
window, 120 seconds per operation and 30 seconds for cleanup.

- Managed enrollment verified both hardware IDs, build `30717ed` and control
  schema. The partial IF-01 run `ea9a4f3d-7a02-42a3-aeb5-e633cc65ecb7`
  completed with a passing assessment for both nodes. The exported wire
  record contains three `control.keepalive` and three `status.get` requests per
  node. Uptime advanced, and both cases retained ownership and their enrolled
  boot without new framing errors, event gaps or telemetry drops.
- A's boot counter changed from the cached 49 to 50 and B's from 123 to 124.
  Both first health snapshots reported about 1.09 seconds uptime and
  `esp_reset_reason_11`, which the installed ESP-IDF v6.0.2
  `components/esp_system/include/esp_system.h` identifies as a USB reset. The
  workflow issued only enrollment and serial health requests. This establishes
  that the health checks ran successfully after the new boots. The exact
  trigger within the USB handoff remains unresolved.
- The managed service stopped cleanly, both physical ports were released, the
  temporary policy was removed and the normal dashboard was restored idle.
  The SQLite run and private evidence export were retained under
  `local/hil/usb-pilot-20261209T233233Z/`. All four ZIP members listed in the
  manifest rehashed successfully. The ZIP SHA-256 is
  `c7be19c74cf04a3528d063ee74b3a2ea381a8570e0fa1222076e626569de2686`.

Full IF-01 qualification remains open. Resolve the USB reset behavior before
relying on enrollment to preserve a running boot. The attended pilot covered no
RF operation, app installation, rollback or wiring change.

## Next handoff

Use [the runbook](../multi_agent_operations.md) and
[the procedure checklist](../experiment_implementation_checklist.md).
Investigate boot-preserving USB enrollment, then prioritize the V4.3 microphone
WS conflict, live one-way timing fixture, remaining physical qualifications and
academic delivery. Preserve all 23
procedures. Record exact course deadlines and scope once confirmed.
