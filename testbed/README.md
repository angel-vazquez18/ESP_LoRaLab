# macOS physical LoRa testbed

The dashboard and CLI use one Python backend. There is no simulation mode.
Connect one physical ESP32 as A or B for local checks; connect two distinct
boards only for RF/link cases. Firmware/schema, ownership, freshness and
capabilities are checked before execution.

From the repository root:

```sh
make setup
make frontend
make serve
```

Open http://127.0.0.1:8000. In **Bench overview**, select the actual USB port for
A or B and connect that role. Neither startup nor listing ports opens hardware.
Connections happen only through an explicit connect action.

**Start diagnostic check** records hello, keepalive and status exchanges with
one connected node by default. Select A, B or A then B explicitly if needed.
This is partial IF-01 coverage: full framing, lease, fault and recovery
qualification still requires additional work. Stop retains partial evidence.
Bench connections stay owned after the check; disconnect releases control.

**Experiments** lists 23 catalog entries. Select one of the 22 in-scope procedures, choose its cases, directions and repetitions, and preview the requirements. The shared backend checks the selected workload against the enrolled nodes and their capabilities. Use **Run ready selected cases** where offered. Follow the [physical validation guide](../docs/physical_validation/README.md) for any operator actions and required observations.

- **SEC-02** offers live C1 and C2 on a compatible lab pair. Both cases have native two-node verification. Physical acquisition still needs an authorized bench window.
- **TIME-01** measures round-trip delay. **TIME-02** shows its descope reason in the catalog and preview. Live start and reset recovery are disabled; saved timing evidence remains readable.
- **Voice workspace** supports reference files, microphone-to-peer transfers and optional [paired walkie operation](../docs/walkie.md). Record operator listening separately from successful transport or playback completion.
- **Campaigns** runs supported workloads through the same backend. **Results & exports** retains original run conditions, observations and assessments. See the [campaign controls](../docs/campaign_dashboard.md).

CLI examples from repository root:

```sh
uv run --project testbed lora-testbed ports
uv run --project testbed lora-testbed node A --port /dev/cu.YOUR_DEVICE
uv run --project testbed lora-testbed serial-check
uv run --project testbed lora-testbed serial-check --role B --cycles 3
uv run --project testbed lora-testbed preflight MEM-01 --workload local
uv run --project testbed lora-testbed preflight MEM-01 --workload rf
uv run --project testbed lora-testbed stop
uv run --project testbed lora-testbed node A
```

Omitting `--role` uses one connected node; it does not require B. No command
flashes hardware. Unit tests use isolated serial peers and never physical ports.
Run `make check` for tests, lint, frontend build, contracts and repository checks.
See [status](../docs/status.md), [procedures](../docs/test_procedures.md) and
[development commands](../docs/development.md).
