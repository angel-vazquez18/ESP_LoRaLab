# Firmware

Two standalone ESP-IDF v6.0.2 projects live here:

| Project | Current behavior | Purpose |
| --- | --- | --- |
| `lora_node/` | Main control, artifacts/audio, selected-board finite RF/security and codec dependency | Main node development, one image for A/B |
| `diagnostic/` | v2 diagnostic serial/health subset | Existing hardware diagnostic reference |

The original scaffold was relocated from root `lora_node/` without replacing its C source.
Old build output and sdkconfig were preserved under ignored `local/migration/`.
The old sdkconfig selected only 2 MiB flash; the new tracked defaults select the
confirmed ESP32-S3 / 16 MiB flash, 2 MiB PSRAM and USB Serial/JTAG. The main
target now uses one NDJSON writer and suppresses ordinary application logs after
initialization. Audio and RF initialization follow explicit wiring/board settings;
RF stays untouched when no variant is selected. Current capability and physical
acceptance limits are recorded in [status](../docs/status.md). The main target now
has a pinned [Codec 2 component](../docs/codec2_dependency.md); the encoder and decoder both operate on bounded artifacts. See
[encoding behavior and checks](../docs/codec_encoding.md).

From repository root, activate ESP-IDF then build either target:

```sh
source /Users/anken18/.espressif/v6.0.2/esp-idf/export.sh
idf.py -C firmware/lora_node build
idf.py -C firmware/diagnostic build
```

Building either target may fetch its pinned cJSON dependency. Neither command
flashes hardware. For firmware checks, build only the target changed unless shared
firmware or generated protocol content affects both.

Future reusable module placement is documented in `components/README.md`.
Select the profile matching the assembled hardware. The active C5 pair uses the Heltec V4.3 R2 carrier pin map. The legacy V4.2 bench uses a different audio and RF map. See the [hardware profiles](../hardware/README.md) and the [C5 walkie image and power requirements](../docs/walkie.md). The host accepts one physical node
for local tests and requires a pair for RF tests; no simulator is available.

The main image defaults to laboratory fault controls disabled. Use a separate
SDKCONFIG/build directory to enable `CONFIG_LORALAB_LAB_FAULTS` and validate the
matching controls. See [laboratory checks](../docs/lab_frame_faults.md).

## Main target organization

`lora_node/main/lora_node.c` only composes the running node. Its `platform/` module
owns ESP-IDF callbacks and persistent identity; `transport/` owns USB I/O;
`control/` owns the portable state machine; `protocol/` owns strict JSON parsing.
The root generator maintains `generated/contract_schema.h`. These remain source
modules inside one main component; see root `docs/architecture.md` for the tree.

Finite `audio.decode` creates a separate recovered PCM artifact with trimmed final
padding and stage heap snapshots. Review [decoding](../docs/codec_decoding.md) for
the matching codec profile, cleanup, checks and pending hardware qualification.

Committed Codec 2 output can now travel as protected message content with the
existing fragmentation/replay/retry path. Receiver publication is complete/hash
gated; local decode/play stay explicit. See
[protected voice content](../docs/protected_voice_content.md) for the matching
execution profile and remaining hardware checks.
