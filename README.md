# ESP_LoraLab

## Current scope

The catalog retains 23 CDR entries. Software implementation covers **22 of 22 in-scope procedures and 76 of 76 case families**. TIME-01 round-trip timing remains active. TIME-02 calibrated one-way timing is descoped and available for saved-evidence review. **Full physical qualification is 0/22**. Both Homar C5 nodes are working according to the bench operator. Individual runs and listening observations are recorded in the [engineering status](docs/status.md).

Start with the [host guide](testbed/README.md) to run a procedure, the [procedure book](docs/test_procedures.md) for its controls and acceptance criteria, and the [physical validation index](docs/physical_validation/README.md) for bench instructions.

One repository for the ESP-IDF node firmware and the macOS LoRa laboratory testbed.
One or two physical nodes share one firmware codebase; the host assigns roles A/B.
Local checks work with either node alone. RF tests require two distinct devices.
The dashboard and CLI use the same Python backend and experiment lifecycle.

```text
ESP_LoraLab/
├── AGENTS.md                  Start here for agent-assisted work
├── CONTEXT.md                 Shared domain vocabulary
├── contracts/v2/              Shared defaults, vectors and generated wire schemas
├── firmware/
│   ├── lora_node/             Main node control, radio, security, audio and diagnostics
│   ├── diagnostic/            Working serial/health diagnostic target
│   └── components/            Planned shared firmware module locations
├── testbed/
│   ├── src/lora_testbed/       Python backend, CLI, physical sessions and analysis
│   ├── frontend/              React/TypeScript dashboard
│   ├── tests/                 Host, procedure and adapter regression checks
│   └── pyproject.toml         Python project and dependency lock beside it
├── hardware/                  Board profiles, wiring diagrams and electrical references
├── docs/                      Architecture, status, CDR, contracts and procedures
├── scripts/                   Shared generation and verification tools
└── local/                     Private local evidence, engineering ledgers and migration artifacts
```

## Start the host

From this repository root:

```sh
make setup
make frontend
make serve
```

Open http://127.0.0.1:8000. For dashboard development use `make frontend-dev`
in another terminal while the backend runs. Requires Python 3.12+, uv and Node/npm.
The host's ignored data directory is `testbed/data/` when started with `make serve`.
Use one backend per data directory and release serial ports before IDF Monitor.

Individual commands from the repository root:

```sh
uv run --project testbed lora-testbed status
uv run --project testbed lora-testbed serial-check --preview
uv run --project testbed lora-testbed preflight IF-02
uv run --project testbed lora-testbed serial-check --role A
```

Connect the required nodes in **Bench overview**, then open **Experiments**. Select a procedure, preview its authored cases and check each readiness reason before starting an authorized run. The serial diagnostic exercises a subset of IF-01. **Results & exports** retains the observations, assessments and cleanup for each run.

## Build firmware

ESP-IDF v6.0.2, target ESP32-S3. Activate your local installation first:

```sh
source /Users/anken18/.espressif/v6.0.2/esp-idf/export.sh
make firmware-build
```

`make diagnostic-build` builds the existing diagnostic target. These targets only
build; flashing is a separate operator action. Main firmware includes strict serial
control, finite diagnostics, artifact/audio/codec operations and protected finite
radio messages. Board selections and exact live capabilities gate their use;
physical acceptance is still required. See [Milestone 1 review](docs/milestone_1_review.md) and the
[firmware guide](firmware/README.md).

## Verify

```sh
make check
```

This runs all host tests, Ruff, the dashboard production build, generated-contract
consistency and the repository checks. Firmware builds are separate toolchain
checks. See [development workflow](docs/development.md) for exact commands.

## Read next

- [Agent instructions and task routing](AGENTS.md) and [document ownership](docs/agent_workflow.md)
- [Architecture](docs/architecture.md) and [shared vocabulary](CONTEXT.md)
- [GitHub board, issues and acceptance workflow](docs/github_workflow.md)
- [Node development plan](docs/node_development_plan.md): capabilities, milestones and completion evidence
- [Project brief and confirmed decisions](docs/project_brief.md)
- [Current status](docs/status.md) and [implementation and qualification checklist](docs/experiment_implementation_checklist.md)
- [Hardware wiring](hardware/README.md)
- [Migration and retained local artifacts](docs/migration.md)

The shared local codec API/CLI now preserves source, encoded and decoded files
with independent verification and playback provenance. See
[local codec workflow](docs/codec_provenance.md) for commands and physical checks.

Secure finite voice from a reference or microphone is now available through the
shared Voice dashboard, API and CLI, with labelled equal-encoded-size and
standard64 comparisons.
See [secure voice workflows](docs/secure_voice_workflows.md) for readiness,
commands, retained files and remaining physical acceptance.

On Homar’s C5 carrier the optional PTT button uses GPIO39. The legacy V4.2 profile uses GPIO47. Use the [wiring table](hardware/README.md) for the installed profile. The paired C5 image also supports [standalone walkie-talkie mode](docs/walkie.md) on USB power with the battery disconnected.

Optional [OLED status](docs/oled_status.md) shows real node phases through an
isolated worker. It defaults off and requires a verified standard V4 R2
OLED/power map; its USB observation does not qualify physical screen output.

Data and committed encoded voice share the [reserved run lifecycle](docs/run_lifecycle.md):
prepare reserves working memory, both roles arm, sender start has a five-second
window, and cleanup preserves original errors and committed evidence. New RF work
requires the matching execution profile and capabilities for the chosen case.

Optional [named memory observations](docs/memory_observations.md) collect bounded
10 Hz and stage samples with separate observed minima, requested buffer ownership
and explicit missed/dropped/untracked limits. Physical memory acceptance is pending.

The [fixed-rate encoded source](docs/fixed_rate_source.md) independently produces
8 bytes per 20 ms, bounds all encoded queue content to 4,800 bytes and preserves
actual pacing/drop/drain evidence. It reuses protected multi-message transport;
VOICE-03 collects the evidence for the sustained workload. Physical qualification remains pending.

The [common physical lifecycle](docs/common_physical_lifecycle.md) binds data,
audio/files and diagnostic jobs to an exact USB connection as well as device/boot.
It retains primary versus cleanup failures, committed captures after readback
failure, and durable diagnostic summaries/evidence without automatic resume.

[Physical campaign plans](docs/physical_campaign_plans.md) save typed settings,
repetitions, directions and seeded order with linked batches bounded to 64 cases
and 30 minutes. Use the [Campaigns dashboard](docs/campaign_dashboard.md) to preview readiness, run supported cases and inspect their evidence. Dedicated experiment matrices retain their prescribed workload boundaries.
