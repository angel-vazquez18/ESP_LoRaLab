# ESP_LoraLab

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
│   ├── lora_node/             Main node control, health and finite memory diagnostics
│   ├── diagnostic/            Working serial/health diagnostic target
│   └── components/            Planned shared firmware module locations
├── testbed/
│   ├── src/lora_testbed/       Python backend, CLI, physical sessions and analysis
│   ├── frontend/              React/TypeScript dashboard
│   ├── tests/                 Host, procedure and adapter regression checks
│   └── pyproject.toml         Python project and dependency lock beside it
├── hardware/                  Planned wiring, board profile and reference diagram
├── docs/                      Architecture, status, CDR, contracts and procedures
├── scripts/                   Shared generation and verification tools
└── local/                     Ignored local migration artifacts, if present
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

The host has no simulation mode. Connect each node from Bench overview. The
physical diagnostic check covers only part of IF-01; other experiment runners
remain blocked pending firmware and physical execution support. Historical
records retain their original provenance and exports.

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
- [Early final report and VS Code/LaTeX editing guide](Documentation/Final_Report/README.md)
- [Project brief and confirmed decisions](docs/project_brief.md)
- [Current status](docs/status.md) and [23-experiment implementation checklist](docs/experiment_implementation_checklist.md)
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

Optional [host-armed PTT capture](docs/host_armed_ptt.md) defaults off. Confirm the
printed board revision and GPIO47-to-GND wiring before enabling a physical image.

Optional [OLED status](docs/oled_status.md) shows real node phases through an
isolated worker. It defaults off and requires a verified standard V4 R2
OLED/power map; its USB observation does not qualify physical screen output.

Data and committed encoded voice share the [reserved run lifecycle](docs/run_lifecycle.md):
prepare reserves working memory, both roles arm, sender start has a five-second
window, and cleanup preserves original errors and committed evidence. New RF work
requires matching `finite_message_execution_v3` host/firmware profiles.

Optional [named memory observations](docs/memory_observations.md) collect bounded
10 Hz and stage samples with separate observed minima, requested buffer ownership
and explicit missed/dropped/untracked limits. Physical memory acceptance is pending.

The [fixed-rate encoded source](docs/fixed_rate_source.md) independently produces
8 bytes per 20 ms, bounds all encoded queue content to 4,800 bytes and preserves
actual pacing/drop/drain evidence. It reuses protected multi-message transport;
host procedure controls and sustained-link qualification follow separately.

The [common physical lifecycle](docs/common_physical_lifecycle.md) binds data,
audio/files and diagnostic jobs to an exact USB connection as well as device/boot.
It retains primary versus cleanup failures, committed captures after readback
failure, and durable diagnostic summaries/evidence without automatic resume.

[Physical campaign plans](docs/physical_campaign_plans.md) save typed settings,
repetitions, directions and seeded order with linked batches bounded to 64 cases
and 30 minutes. Preview/save/list/reload work through the API and CLI; campaign
execution and its dashboard remain separate following work.
