# ESP_LoRaLab

ESP_LoRaLab is a bench for measuring how reliably two ESP32-S3 nodes exchange data and voice over LoRa, and what encryption, retries, and the choice of radio settings cost in airtime, latency, and memory. A macOS host controls the nodes over USB. The test traffic travels over the radio link.

For a data experiment, the host can send known bytes and compare them with the bytes recovered at the receiver. For a voice experiment, one node captures a short microphone clip, encodes it with Codec 2, and sends it over a protected link. The other node decodes the clip and plays it through its speaker. The dashboard records the settings, observations, and assessment for each run. An operator records what was audible.

## Start the host

You'll need macOS, Make, Python 3.12 or later, `uv`, and Node.js with npm. ESP-IDF is only needed for firmware builds. Run these commands from the repository root.

```sh
make setup       # Install the locked Python and frontend dependencies
make frontend    # Build the dashboard
make serve       # Start the backend and serve the dashboard
```

Open [the local dashboard](http://127.0.0.1:8000). On later starts, run `make serve`. Rebuild with `make frontend` after changing dashboard code. For live frontend development, keep the backend running and run `make frontend-dev` in a second terminal, then open the URL it prints.

### Run a bench check

1. In **Bench overview**, select the USB port for a physical node and connect it as **A**. For an RF experiment, connect a second, distinct node as **B**. One node is sufficient for local diagnostics and audio checks.
2. Open **Experiments**, choose a procedure and preview its cases. Check the required hardware, firmware capabilities, settings, and operator actions before starting the selected cases. For a first USB check, **Start diagnostic check** in **Bench overview** exercises identity, ownership, and status.
3. Open **Results & exports** to inspect the observations and download the evidence. Finish the run and disconnect the nodes in **Bench overview** to release their ports. Stop the host with `Ctrl-C`.

The CLI uses the same backend. With the host running, `uv run --project testbed lora-testbed status` checks its status. The host stores its database and artifacts under `testbed/data/`. Use one backend per data directory. See the [host guide](testbed/README.md) and [physical procedure guides](docs/physical_validation/README.md).

## Project structure

| Path | What lives there |
| --- | --- |
| [firmware/lora_node/](firmware/lora_node/) | Main ESP-IDF application shared by nodes A and B. Implements radio transport, security, audio, and USB control. |
| [firmware/diagnostic/](firmware/diagnostic/) | Standalone serial and health diagnostic firmware. |
| [testbed/src/lora_testbed/](testbed/src/lora_testbed/) | Python backend and CLI. Owns USB sessions, procedure and campaign execution, assessments, and exports. |
| [testbed/frontend/](testbed/frontend/) | React and TypeScript dashboard for operating the bench. |
| [contracts/v2/](contracts/v2/) | Versioned command and evidence schemas, profiles, and conformance vectors shared by host and firmware. |
| [hardware/](hardware/README.md) | Board profiles, pin assignments, wiring diagrams, and power requirements. |
| [local-node-homar/](local-node-homar/) and [local-node-lora-test-homar/](local-node-lora-test-homar/) | Homar’s hardware designs, standalone implementations, and earlier radio experiments. |
| [testbed/tests/](testbed/tests/) and [scripts/](scripts/) | Software tests, contract generation, repository checks, and managed hardware tooling. |
| [docs/](docs/) | Design, experiment procedures, acceptance criteria, and engineering status. |

The ignored `local/` directory holds private bench evidence and engineering records. Keep recordings, flash backups, and credentials out of Git.

## Build firmware

For two USB-powered walkie-talkies, follow the [integrated build and first exchange](Documentation/Final_Report/README.md#bench-commands). It enables the display, push-to-talk and direct voice service on both radios. The USB audio example below uses a smaller feature set.

Use **ESP-IDF v6.0.2** for the **ESP32-S3**. Activate your installation in the current shell. For example, if you installed it under `~/.espressif/v6.0.2/`, run the following from the repository root.

```sh
source "$HOME/.espressif/v6.0.2/esp-idf/export.sh"
idf.py --version
make firmware-build       # Main application with its current SDK configuration
make diagnostic-build     # Standalone serial diagnostic
```

The active bench uses Heltec HTIT-WB32LAF V4.3 R2 boards on Homar's C5 carriers. The legacy V4.2 boards have different microphone, amplifier, and RF connections. For a **C5 USB bench build**, use a dedicated build directory and SDK configuration so existing V4.2 settings cannot carry over.

```sh
node_dir="$PWD/firmware/lora_node"
idf.py -C "$node_dir" -B "$node_dir/build-c5-usb" \
  -DSDKCONFIG="$node_dir/build-c5-usb/sdkconfig" \
  -DSDKCONFIG_DEFAULTS="$node_dir/sdkconfig.defaults;$node_dir/sdkconfig.homar-c5-usb-bench.defaults" \
  build
```

This produces `firmware/lora_node/build-c5-usb/lora_node.bin` for the C5 USB audio profile. Flashing is a separate, attended operation. Match the board and power configuration before deployment. See the [firmware guide](firmware/README.md), [wiring table](hardware/README.md), and [C5 deployment guide](docs/physical_validation/homar_c5_acceptance.md). The optional [paired walkie mode](docs/walkie.md) uses its own build settings.

## Verify the project

After `make setup`, run the software checks from the repository root.

```sh
make check
```

This runs the host and script tests, Python lint, the production dashboard build, generated-contract checks, and repository and pinned Codec 2 checks. The normal test suite uses isolated fixtures and can run with both nodes disconnected. Build the affected ESP-IDF target separately to verify firmware compilation. For a shorter iteration, run `make test`, `make lint`, `make frontend`, `make contracts-check`, or `make repo-check` individually. See the [development guide](docs/development.md).

## Experiment coverage

The [procedure book](docs/test_procedures.md) defines settings, controls, repetitions, and acceptance criteria. Of its 23 catalog entries, **22 procedures and all 76 in-scope case families are implemented in software**. TIME-01 round-trip timing remains active. TIME-02 calibrated one-way timing is retained for saved-evidence review. **Full physical qualification is 0/22** in the current ledger. Use the [qualification checklist](docs/experiment_implementation_checklist.md) and [engineering status](docs/status.md) for bench results and outstanding evidence.

## Final report

The [final report](Documentation/Final_Report/ESP_LoRaLab_Final_Report.pdf) covers the controlled testbed, direct push-to-talk operation and the earlier prototype. [Section 7](Documentation/Final_Report/ESP_LoRaLab_Final_Report.pdf#page=35) separates measured delivery and local playback from the operator's microphone observations. The [editing and verification guide](Documentation/Final_Report/README.md) links the source files and offline checks.
