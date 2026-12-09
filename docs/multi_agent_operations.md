# Multi-agent development and managed bench

## Baseline and launch

Use `dev/coordinated-implementation` in `~/Documents/ESP_LoRaLab-milestones`
after the lead verifies its synchronized tip. The original integration input
was PR #274 at `47776604ec5f6342b338b145c9541de59a75f451`. The December 9
[synchronization handoff](tasks/synchronized-sprint-baseline.md) records the
upstream and architecture checkpoint. The primary checkout,
`~/Documents/ESP_LoRaLab`, contains independent work. Preserve it. Record the
source commit, actual build artifact, deployed firmware, review status,
integration status and physical qualification separately.
The host dependencies can be prepared with `make setup` in a new worktree.
For the initial implementation configuration, run from the integration checkout:

```sh
cd ~/Documents/ESP_LoRaLab-milestones
git status --short --branch
git rev-parse --verify dev/coordinated-implementation
codex -m gpt-6.2-sol -c 'model_reasoning_effort="xhigh"'
```

For routine coordination, launch `codex` from the trusted integration checkout.
`.codex/config.toml` sets Sol high for the lead and four worker threads per session.
Use the project's native roles when the runtime exposes them. Instruct a worker
to use its assigned worktree and stop at its acceptance criteria or time limit.
A worker must check `pwd`, `git rev-parse HEAD`, and the scoped `AGENTS.md` before
editing. Native delegation and Git worktree creation are separate operations.

| Role | Initial model and reasoning | Scope |
| --- | --- | --- |
| Lead | Sol high | Dependencies, task ownership, integration, context and approvals |
| `firmware` | Astra xhigh | Target firmware and embedded validation |
| `timing` | Astra xhigh | Acquisition, clock domains, uncertainty and timing validation |
| `host` | Sol high | Backend, CLI, dashboard and integration fixtures |
| `hil` | Sol high | Deterministic bench requests and physical qualification |
| `evidence` | Sol medium | Reports, traceability, experiment evidence and demonstration |
| `review` | Astra high | Independent scoped review |
| `debug` | Astra xhigh | Difficult root-cause and cross-component investigation |

CLI 0.175.0 recognizes the project settings. The project enables the native
`multi_agent_v2` feature, which passed a read-only CLI spawn-and-wait smoke.
The CLI spawn surface exposed a task name but no custom role selector in that
pilot. When name-based role selection is unavailable, pass the role's scoped
instructions in the task and use an isolated session with explicit model
selection for specialist work, for example:

```sh
codex -C "$worktree" -m gpt-6.2-astra -c 'model_reasoning_effort="xhigh"'
```

The bundled model catalog lists `gpt-6.2-sol` and `gpt-6.2-astra` with these
reasoning levels. Actual model use depends on account and runtime availability.
Fall back to Sol
xhigh if Astra is unavailable for a specialist. Give routine collation low or
medium reasoning and use shell/Python for checks, hashes, builds and measurements.
Budget two distinct failed attempts before the lead changes the evidence,
approach, model or assignment. Record the attempts in the task handoff.
[Native subagents](https://learn.chatgpt.com/docs/agent-configuration/subagents)

## Own and hand off each task

The lead selects ready work from GitHub Project 3 and the procedure checklist.
Create a clean detached worktree before assigning it. Use an existing parent
directory and an unused worktree path. Desktop can create the same linked worktree
through its Worktrees interface. The CLI sequence is:

```sh
base="$(git rev-parse --verify dev/coordinated-implementation)"
worktree="$HOME/Documents/lora-worktrees/audio-proposal"
mkdir -p "$(dirname "$worktree")"
git worktree add --detach "$worktree" "$base"
python3 scripts/task_claims.py claim audio-proposal --owner firmware-audio \
  --worktree "$worktree" --base "$base" --scope docs/tasks/audio-proposal.md --minutes 60
python3 scripts/task_claims.py list
git worktree list
```

Use [the task template](task_template.md). When a dependency, Git base, shared
contract or file ownership changes, the lead coordinates the change before work
continues. The lead assigns one writer for shared schemas, generated bindings,
board profiles, context indexes and `docs/status.md`. Run `make contracts-check`
after any relevant change. Consult both affected scoped instructions. Submit
diffs and test output for independent review when changing contracts,
concurrency, timing, deployment or evidence. The lead applies reviewed changes
and runs combined verification. Commit, publish and merge only with applicable
authorization. See [project workflow](github_workflow.md).

Use `Ctrl-C` to stop interactive work. Inspect `git status`, the task handoff,
and the recorded claim before resuming. Renew or release as the recorded owner:

```sh
python3 scripts/task_claims.py resume audio-proposal --owner firmware-audio --minutes 60
python3 scripts/task_claims.py release audio-proposal --owner firmware-audio
codex resume --last
```

A stale claim keeps the scope reserved. Confirm that the earlier worker stopped
before renewing it. Resume in the original worktree or use the handoff to start
a new session after releasing and reassigning the scope. Desktop and CLI can read
the same repository context. Use the handoff when moving between interfaces or
after context compaction. `codex resume SESSION_ID` requires a session ID
available to that local CLI. Release leaves edits intact.

For bounded unattended software review, use a read-only invocation with approval
requests disabled and a wall-clock limit. This example uses the macOS
`caffeinate` executable and Python's timeout. Save output to a private directory.

```sh
umask 077
log_dir="$(mktemp -d)"
caffeinate -i python3 - "$log_dir/agent.jsonl" <<'PY'
import subprocess
import sys

with open(sys.argv[1], "w") as log:
    try:
        subprocess.run(
            [
                "codex", "-a", "never", "-s", "read-only", "exec", "--json",
                "Review the assigned task handoff and current working diff. "
                "Report findings and stop. No hardware access.",
            ],
            stdout=log,
            timeout=1500,
            check=True,
        )
    except subprocess.TimeoutExpired:
        sys.exit("Review reached its 25-minute time limit. Check the handoff before resuming.")
PY
```

For authorized implementation use an isolated worktree and the managed
workspace-write sandbox with explicit scope. Log build failures and
verification commands in the task handoff. Avoid sharing the physical operator
credential with workers. A timer for a local software invocation does not
authorize a physical transaction.

## Keep the lead baseline synchronized

Before assigning work and after reviewed upstream merges, the lead fetches
`origin`, inspects commits newly reachable from `origin/main` and compares affected
file scopes, schemas, hardware profiles and task dependencies. Checkpoint active
worker changes before moving an affected task to a new base. Keep published PR
history intact. Rebase the local development branch centrally and verify
affected components before approving a new base. Use the same verified SHA for
all new workers and record it in each handoff. Existing tasks whose scope is
unaffected can remain on their recorded base until integration review.

## Build and inspect firmware

From the integration checkout, use a fresh output directory with an existing
parent. The default SDK is ESP-IDF v6.0.2 and the installed Python 3.14 IDF
environment. `--checkout` selects the exact source worktree. `--idf-path` and
`--idf-python-env` can select another installed copy of that toolchain.

```sh
mkdir -p local/hil/builds
bundle="$PWD/local/hil/builds/$(date -u +%Y%m%dT%H%M%SZ)-v43"
uv run --project testbed --no-sync python scripts/hil.py build \
  --profile v43-playback --output "$bundle" --timeout 600
uv run --project testbed --no-sync python scripts/hil.py verify-build "$bundle/manifest.json"
```

A build snapshots the source, generates separate `sdkconfig` and logs, records
the revision and dirty status, verifies image structure and hashes the bundle.
Builds from dirty worktrees are useful for software verification. For deployment,
use a clean approved source checkout. The V4.3 playback profile deliberately
leaves capture disabled. `v42-audio` and `v43-lab` are accepted build choices.
Each needs exact hardware matching and explicit physical approval. The worker
tested real compilation only for `v43-playback`. If the Desktop sandbox denies
ESP-IDF process inspection, use a narrowly approved software-only build context
with network and serial blocked, or an authorized local terminal. Use the pinned
IDF environment before considering dependency changes.

The previously tested `30717ed` application is preserved under
`local/hil/known-good-30717ed/` (ignored, private). Its image, partition table and
configuration were verified offline, and its embedded build ID matches cached
device identity from the December 9 bench. This historical archive lacks the
new build-bundle manifest and remains a reference for attended recovery. The
managed restore command requires a pinned, verified bundle and an attended
restore validation before operational use. Historical per-device full backups
remain private. Preserve them at their original paths.

## Managed physical bench

Software work can proceed without a hardware policy. Before an attended pilot,
obtain explicit approval for the bench, both identified boards and profiles,
antennas and RF settings, permitted operations and cases, limits, recovery and
evidence retention. Use a single operator-controlled backend at loopback port
8000. Stop the old manual backend and any monitor gracefully, then explicitly
launch managed mode from the agreed checkout. Use one private terminal or
supervisor environment for both the server and HIL commands. This starts the
server only after an approved pilot is scheduled.

```sh
umask 077
export LORALAB_HIL_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run --project testbed --no-sync lora-testbed serve --hil-managed \
  --data-dir "$PWD/testbed/data"
```

Use the existing dashboard for observation and the HIL runner for mutations.
The production CLI holds a host-wide backend lock and the runner holds a separate
host-wide transaction lock through cleanup. Managed HTTP mutations require a
live executor plus a one-use grant bound to the exact method, path and body.
The radio runner checks the deadline and lease before it starts TX and during
the RF wait. The same existing host, node sessions, radio runner, IF-01 runner and
SQLite evidence store do the work. Both roles form one bench.

Keep `~/.local/state/esp-loralab/` mode 0700 and its operator-approved
`policy.json` mode 0600. There is no checked-in live policy or credential.
The runner validates this policy shape:

| Field | Value |
| --- | --- |
| `policy_id`, `operator`, `task_ids` | Unique policy ID, designated operator, approved task IDs |
| `approved_workspace`, `expires_at` | Absolute integration path and ISO timestamp with timezone |
| `actions` | Approved subset of `enroll`, `serial-check`, `smoke`, `deploy`, `restore`, `reconcile` |
| `devices.A`, `devices.B` | Distinct `esp-` device IDs, exact `variant` and allowed `build_ids` |
| Per-device deployment | `verified_backup_sha256` plus separate `deploy_manifest_sha256` and `restore_manifest_sha256` arrays |
| `max_operation_s`, `cleanup_s`, `flash_connect_attempts` | Finite wall limits and 1–3 bounded connection attempts |
| `max_rf_budget_ms`, `approved_smokes` | Shared cumulative budget and exact named `RadioRunRequest` bodies |

For the first USB-only pilot, allow `enroll` and `serial-check` with zero RF
budget and no approved smoke bodies. This example is expired, uses the cached
December 9 build IDs, and needs operator confirmation before use.

```json
{
  "policy_id": "usb-pilot-01",
  "operator": "bench-operator",
  "task_ids": ["usb-pilot"],
  "approved_workspace": "/Users/anken18/Documents/ESP_LoRaLab-milestones",
  "expires_at": "2000-01-01T00:00:00Z",
  "actions": ["enroll", "serial-check"],
  "devices": {
    "A": {
      "device_id": "esp-a4cb8fa21878",
      "variant": "heltec_v4_3_kct8103l",
      "build_ids": ["5d0bc22b631fa70577379cf99b3d4b19c243599f5047cdbbb9a440915fc705c8"]
    },
    "B": {
      "device_id": "esp-f85b1ba27744",
      "variant": "heltec_v4_3_kct8103l",
      "build_ids": ["5d0bc22b631fa70577379cf99b3d4b19c243599f5047cdbbb9a440915fc705c8"]
    }
  },
  "max_operation_s": 120,
  "cleanup_s": 30,
  "max_rf_budget_ms": 0,
  "approved_smokes": {}
}
```

Separately authorize attended reconciliation if needed. For an RF pilot,
explicitly approve the entire request, including
frequency, power, SF, BW, CR, packet size/direction, security and timeouts. Each
named smoke permits a single DATA frame with ACK disabled. The ledger charges the
full requested timeout before starting a run as a conservative RF reservation.
A new policy ID requires an explicitly renewed budget. Arbitrary procedure
matrices, fault injection, sustained RF operation, voice recordings and physical
reset are outside this initial managed interface. The existing application
retains the broader procedures for separately authorized attended operation.

Send a hardware request via the task handoff, with task ID, requested command,
roles, exact case or manifest SHA, success criteria, limits and evidence expected.
The operator runs the following commands from the managed environment. Substitute
values previously approved in the policy.

```sh
hil() { uv run --project testbed --no-sync python scripts/hil.py "$@"; }
hil status
hil enroll --actor "$operator" --task "$task"
hil serial-check --actor "$operator" --task "$task"
hil smoke "$case" --actor "$operator" --task "$task"
hil result "$run_id" --kind radio
hil result "$procedure_id" --kind procedure
```

For a single-node IF-01 check add `--role A` or `--role B`. The command runs the
existing three-cycle partial serial check and reports its assessment. During the
[first attended pilot](tasks/multi-agent-pilot.md#attended-usb-pilot), both nodes
reported USB resets by the time enrollment returned. The serial check passed on
the new boots. Treat boot preservation across USB enrollment as unverified.
A smoke returns the applied modem settings, exact-byte verification, saved
run ID and cleanup outcome. Use the returned evidence endpoint or dashboard to
export the original record. A smoke never closes a complete procedure.

The coordinated deploy/restore commands accept the same flags:

```sh
hil deploy A --actor "$operator" --task "$task" \
  --manifest "$bundle/manifest.json" --verified-backup "$private_backup" \
  --evidence-dir "$fresh_private_evidence_dir"
hil restore A --actor "$operator" --task "$task" \
  --manifest "$approved_restore_bundle/manifest.json" --verified-backup "$private_backup" \
  --evidence-dir "$another_fresh_private_evidence_dir"
```

Stages require matching identity, clean manifest, pinned per-device full-backup
digest, matching partition layout, released USB ownership and bounded ROM reads.
Write verification, a changed boot and re-enrollment with the exact build are
required. Inspect deployment logs in the new private evidence directory. Keep
full backups, ROM captures and recordings outside Git and external handoffs.

If an executor is interrupted, stop and inspect `hil status`. The cleanup path
stops a known run by its ID and verifies idle. If the result, cleanup or prior
boot is uncertain, the journal keeps the bench quarantined after the OS lock is
released. For a separately approved attended recovery:

```sh
hil status
hil reconcile --actor "$operator" --task "$task"
```

Reconciliation requires the earlier executor to be gone. It reconnects only
approved endpoints as necessary, then verifies both allowed build identities
and fresh idle health. A missing USB/ROM interface, an unknown build or incomplete
cleanup requires human intervention. Resume with a new approved operation and a
fresh session. Never reuse RF session keys. During a managed pilot, keep
standalone serial tools and older/manual service builds off the bench. The
operator token and OS locks coordinate supported entry points within one local
OS account. They cannot isolate arbitrary same-user programs or old checkouts
that bypass the managed interface. Use restrictive worker environments and
preserve the existing sandbox.

## Completion sequence

The lead should track implementation, software verification, physical execution,
assessment, full procedure qualification and delivery independently in the
existing checklist and GitHub project.

| Order | Ready work and dependency | Owner |
| --- | --- | --- |
| A01–A02 | Confirm the release baseline and restore mutually exclusive ownership. Verify identities, board/profile, deployed builds and an attended USB check before queued physical work. | Lead and HIL, Homar for hardware |
| A03 and A13 | Prepare a pin proposal to move mic WS off V4.3 RF control GPIO5 and a live shared-pulse timing proposal in parallel. Both need wiring/instrument approval and physical observations. Evaluate persistent-settings CDR wording as a separate decision. | Firmware and timing |
| A04–A07, A10–A12 | Preserve prior four unprotected and twelve protected transfers. Execute full IF-02, modem sweeps, transport/security controls, physical RTT, memory, loaded recovery and campaign/endurance from the same verified baseline. Schedule the single bench by compatible setup. | HIL and host, with independent review |
| A08–A09 | After local audio and wiring qualify, test actual secure Codec 2 capture-to-playback and sustained encoded-source feasibility. Record intelligibility and actual timing with the applicable instruments and operator. | Firmware, timing and HIL |
| A14 | Draft report, traceability, wiring and demo using existing evidence in parallel. Add measured results after qualification and verify the release and presentation. | Evidence, Angel and Homar |

December 13, 2026 is a planning target. A December 9–10 attended pilot and board
decisions would leave December 10–12 for bench batches and Dec 13 for final
integration and delivery. The required one-hour observation per direction,
100-case fixture campaign, prescribed repetitions, voice/timing rewiring and
listening limit how much can be qualified on the single bench. Report and
presentation drafting can continue while hardware work is blocked. Exact course
submission and demonstration dates, formats and grading criteria still need
confirmation. The PDR remains unavailable. Use the CDR and approved decisions
for requirements and retain all 23 procedures.
