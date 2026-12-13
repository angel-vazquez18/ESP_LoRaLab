"""Generate shared schemas and diagnostic metadata, or detect drift without writes."""

import argparse
import hashlib
import json
from pathlib import Path

from lora_testbed import (
    artifact_contract_v2,
    audio_contract_v2,
    codec_contract_v2,
    control_v2,
    crypto_benchmark_v2,
    lab_producers_v2,
    memory_observation_v2,
    oled_status_v2,
    ptt_contract_v2,
    rf_events_v2,
    run_protocol_v2,
    source_protocol_v2,
    time02_clock_bootstrap_v1,
    time02_clock_describe_v1,
    time02_clock_load_v1,
    time02_owned_clock_v1,
    voice03_consumer_v1,
    walkie_contract_v2,
)
from lora_testbed.experiments_v2 import KnownDataPlan
from lora_testbed.v2 import schema, schema_digest


def outputs(root: Path) -> dict[Path, str]:
    def document(value):
        return json.dumps(value, indent=2) + "\n"

    board = json.loads(
        (root / "hardware/boards/heltec_wifi_lora32_v4.json").read_text()
    )
    c5 = json.loads((root / "hardware/boards/heltec_wifi_lora32_v43_homar_c5.json").read_text())
    c5_mic, c5_amp = c5["microphone"]["gpio"], c5["amplifier"]["gpio"]
    audio_contract_v2.C5Capabilities.model_validate({
        "profile": audio_contract_v2.C5_PROFILE,
        "schema_sha256": audio_contract_v2.schema_digest(audio_contract_v2.C5_PROFILE),
        "commands": ["audio.play", "audio.capture"],
        "format": "pcm_s16le_8000_mono", "sample_rate_hz": 8000, "max_samples": 24000,
        "output_gain_numerator": 1, "output_gain_denominator": 1,
        "hardware_gain_db": c5["amplifier"]["hardware_gain_db"],
        "output_gpio": [c5_amp[key] for key in ("bclk", "lrc", "din")],
        "input_gpio": [c5_mic[key] for key in ("sck", "ws", "sd")],
        "output_enable_gpio": c5_amp["sd_mode"],
        "output_enable_active_level": c5["amplifier"]["enable_active_level"],
        "input_slot": "left_24_msb_in_32", "input_conversion": audio_contract_v2.C5_INPUT_CONVERSION,
        "warmup_samples": 4800, "underflow_detection": "dma_callback_lateness",
    })
    if c5["ptt"]["gpio"] != ptt_contract_v2.schema(ptt_contract_v2.C5_PROFILE)["policy"]["gpio"]:
        raise ValueError("Homar C5 PTT differs from its versioned electrical policy")
    if any(
        board["ptt"][key] != ptt_contract_v2.POLICY[key]
        for key in ("gpio", "active_level", "internal_pullup")
    ):
        raise ValueError("PTT wiring differs from the selected supplement policy")
    if board["oled"]["controller"] != "SSD1315" or (board["oled"]["width"], board["oled"]["height"]) != (128, 64):
        raise ValueError("OLED renderer supports only the selected 128x64 SSD1315 reference")
    pins = board["amplifier"]["gpio"]
    mic = board["microphone"]["gpio"]
    radio_file = root / "hardware/boards/heltec_v4_radio_variants.json"
    radio = json.loads(radio_file.read_text())
    radio_header = "#pragma once\n"
    radio_header += f'#define RADIO_BOARD_REFERENCE_SHA256 "{hashlib.sha256(radio_file.read_bytes()).hexdigest()}"\n'
    for name, gpio in radio["common_gpio"].items():
        radio_header += f"#define RADIO_GPIO_{name.upper()} {gpio}\n"
    radio_header += f"#define RADIO_GPIO_V42_MODE {radio['variants']['heltec_v4_2_gc1109']['fem_mode_gpio']}\n"
    radio_header += f"#define RADIO_GPIO_V43_MODE {radio['variants']['heltec_v4_3_kct8103l']['fem_mode_gpio']}\n"
    vector_file = root / "contracts/v2/crypto_benchmark_vectors.json"
    vectors = json.loads(vector_file.read_text())

    def array(value):
        return ",".join(f"0x{byte:02x}" for byte in bytes.fromhex(value))

    vector_header = "#pragma once\n#include <stdint.h>\n"
    vector_header += "typedef struct { unsigned bytes; uint8_t header[40], plain[199], protected_bytes[215]; } crypto_benchmark_vector;\n"
    vector_header += (
        "static const uint8_t crypto_benchmark_public_key[16] = {"
        + array(vectors["key_hex"])
        + "};\n"
    )
    vector_header += (
        "static const crypto_benchmark_vector crypto_benchmark_vectors[4] = {\n"
    )
    for v in vectors["vectors"]:
        vector_header += (
            "{"
            + str(v["payload_bytes"])
            + ",{"
            + array(v["header_hex"])
            + "},{"
            + array(v["plaintext_hex"])
            + "},{"
            + array(v["protected_hex"])
            + "}},\n"
        )
    vector_header += "};\n"
    return {
        root / "contracts/v2/time02_clock_bootstrap.schema.json": document(
            time02_clock_bootstrap_v1.schema()
        ),
        root / "contracts/v2/time02_owned_clock.schema.json": document(time02_owned_clock_v1.schema()),
        root / "contracts/v2/time02_clock_load.schema.json": document(time02_clock_load_v1.schema()),
        root / "contracts/v2/time02_clock_describe.schema.json": document(
            time02_clock_describe_v1.schema()
        ),
        root / "contracts/v2/time02_clock_processing_profile.json": document(
            time02_clock_load_v1.review_profile()
        ),
        root / "firmware/lora_node/main/generated/time02_clock_profile.h": (
            "#pragma once\n"
            f'#define TIME02_CLOCK_PROFILE "{time02_owned_clock_v1.CLOCK_PROFILE}"\n'
            f'#define TIME02_CLOCK_SCHEMA_SHA256 "{time02_owned_clock_v1.schema_digest()}"\n'
            f'#define TIME02_CLOCK_BOOTSTRAP_PROFILE "{time02_clock_bootstrap_v1.BOOTSTRAP_PROFILE}"\n'
            f'#define TIME02_CLOCK_BOOTSTRAP_SCHEMA_SHA256 "{time02_clock_bootstrap_v1.schema_digest()}"\n'
            f'#define TIME02_CLOCK_LOAD_SCHEMA_SHA256 "{time02_clock_load_v1.schema_digest()}"\n'
            f'#define TIME02_CLOCK_LOAD_PROFILE_SHA256 "{time02_clock_load_v1.profile_digest()}"\n'
            f'#define TIME02_CLOCK_DESCRIBE_SCHEMA_SHA256 "{time02_clock_describe_v1.schema_digest()}"\n'
        ),
        root / "contracts/v2/voice03_consumer.schema.json": document(voice03_consumer_v1.schema()),
        root / "firmware/lora_node/main/generated/voice03_consumer_profile.h": (
            "// Generated by scripts/generate_contract.py; do not edit.\n#pragma once\n"
            f'#define VOICE03_CONSUMER_PROFILE "{voice03_consumer_v1.PROFILE}"\n'
            f'#define VOICE03_CONSUMER_SCHEMA_SHA256 "{voice03_consumer_v1.schema_digest()}"\n'
        ),
        root / "contracts/v2/lab_producers.schema.json": document(lab_producers_v2.schema()),
        root / "firmware/lora_node/main/generated/lab_producers_profile.h": (
            "#pragma once\n"
            f'#define LAB_PRODUCERS_PROFILE "{lab_producers_v2.PROFILE}"\n'
            f'#define LAB_PRODUCERS_SCHEMA_SHA256 "{lab_producers_v2.schema_digest()}"\n'
            f'#define LAB_PRODUCERS_ARM "{lab_producers_v2.ARM}"\n'
            f'#define LAB_PRODUCERS_FIRE "{lab_producers_v2.FIRE}"\n'
            f'#define LAB_PRODUCERS_STATUS "{lab_producers_v2.STATUS}"\n'
        ),
        root / "contracts/v2/memory_observation.schema.json": document(memory_observation_v2.schema()),
        root / "contracts/v2/source_demand.schema.json": document(source_protocol_v2.demand_schema()),
        root / "firmware/lora_node/main/generated/source_demand_profile.h": (
            "#pragma once\n"
            f'#define SOURCE_DEMAND_PROFILE "{source_protocol_v2.DEMAND_PROFILE}"\n'
            f'#define SOURCE_DEMAND_SCHEMA_SHA256 "{source_protocol_v2.demand_schema_digest()}"\n'
            f'#define SOURCE_DEMAND_COMMAND "{source_protocol_v2.DEMAND_COMMAND}"\n'
            f"#define SOURCE_DEMAND_MAX_ROWS {source_protocol_v2.DEMAND_MAX_ROWS}U\n"
            f"#define SOURCE_DEMAND_PAGE_ROWS {source_protocol_v2.DEMAND_PAGE_ROWS}U\n"
        ),
        root / "firmware/lora_node/main/generated/memory_profile.h": (
            "#pragma once\n"
            f'#define MEMORY_OBSERVATION_PROFILE "{memory_observation_v2.PROFILE}"\n'
            f'#define MEMORY_OBSERVATION_SHA256 "{memory_observation_v2.schema_digest()}"\n'
            f"#define MEMORY_PERIOD_US {memory_observation_v2.PERIOD_US}LL\n"
            f"#define MEMORY_MAX_BUFFERS {memory_observation_v2.MAX_BUFFERS}U\n"
        ),
        root / "contracts/v2/oled_status.schema.json": document(oled_status_v2.schema()),
        root / "firmware/lora_node/main/generated/oled_board.h": (
            "#pragma once\n"
            f'#define OLED_PROFILE "{oled_status_v2.PROFILE}"\n'
            f'#define OLED_SCHEMA_SHA256 "{oled_status_v2.schema_digest()}"\n'
            f"#define OLED_SDA_GPIO {board['onboard']['oled_gpio']['sda']}\n"
            f"#define OLED_SCL_GPIO {board['onboard']['oled_gpio']['scl']}\n"
            f"#define OLED_RESET_GPIO {board['onboard']['oled_gpio']['reset']}\n"
            f"#define OLED_POWER_GPIO {board['onboard']['power_gpio']['vext_ctrl']}\n"
            f"#define OLED_POWER_ON_LEVEL {board['oled']['power_on_level']}\n"
            f"#define OLED_I2C_ADDRESS {board['oled']['i2c_address']}\n"
        ),
        root / "contracts/v2/walkie.schema.json": document(walkie_contract_v2.schema()),
        root / "firmware/lora_node/main/generated/walkie_profile.h": (
            "#pragma once\n"
            f'#define WALKIE_PROFILE "{walkie_contract_v2.PROFILE}"\n'
            f'#define WALKIE_SCHEMA_SHA256 "{walkie_contract_v2.schema_digest()}"\n'
            + "".join(
                f"#define WALKIE_{key.upper()} {value}U\n"
                for key, value in walkie_contract_v2.POLICY["radio"].items()
            )
            + f"#define WALKIE_MIN_SAMPLES {walkie_contract_v2.POLICY['min_samples']}U\n"
            f"#define WALKIE_MAX_SAMPLES {walkie_contract_v2.POLICY['max_samples']}U\n"
            f"#define WALKIE_FRAGMENT_BYTES {walkie_contract_v2.POLICY['fragment_payload_bytes']}U\n"
            f"#define WALKIE_MAX_FRAGMENTS {walkie_contract_v2.POLICY['max_fragments']}U\n"
            f"#define WALKIE_HEADER_BYTES {walkie_contract_v2.POLICY['frame']['header_bytes']}U\n"
            f"#define WALKIE_TAG_BYTES {walkie_contract_v2.POLICY['frame']['tag_bytes']}U\n"
            f"#define WALKIE_GUARD_US {walkie_contract_v2.POLICY['inter_frame_guard_us']}LL\n"
            f"#define WALKIE_RX_TIMEOUT_US {walkie_contract_v2.POLICY['rx_message_timeout_us']}LL\n"
            f"#define WALKIE_HOST_HOLD_US {walkie_contract_v2.POLICY['host_hold_us']}LL\n"
        ),
        root / "contracts/v2/ptt_capture.schema.json": document(ptt_contract_v2.schema()),
        root / "contracts/v2/ptt_capture_homar_c5.schema.json": document(
            ptt_contract_v2.schema(ptt_contract_v2.C5_PROFILE)
        ),
        root / "firmware/lora_node/main/generated/ptt_profile.h": (
            "#pragma once\n"
            "#if defined(CONFIG_LORALAB_BOARD_HOMAR_C5) && CONFIG_LORALAB_BOARD_HOMAR_C5\n"
            f'#define PTT_PROFILE "{ptt_contract_v2.C5_PROFILE}"\n'
            f'#define PTT_SCHEMA_SHA256 "{ptt_contract_v2.schema_digest(ptt_contract_v2.C5_PROFILE)}"\n'
            f"#define PTT_GPIO {c5['ptt']['gpio']}\n"
            "#else\n"
            f'#define PTT_PROFILE "{ptt_contract_v2.PROFILE}"\n'
            f'#define PTT_SCHEMA_SHA256 "{ptt_contract_v2.schema_digest()}"\n'
            f"#define PTT_GPIO {board['ptt']['gpio']}\n"
            "#endif\n"
            f"#define PTT_DEBOUNCE_US {ptt_contract_v2.DEBOUNCE_US}LL\n"
        ),
        root / "contracts/v2/codec_io.schema.json": document(
            codec_contract_v2.schema()
        ),
        root / "firmware/lora_node/main/generated/codec_profile.h": (
            "#pragma once\n"
            f'#define CODEC_PROFILE "{codec_contract_v2.PROFILE}"\n'
            f'#define CODEC_SCHEMA_SHA256 "{codec_contract_v2.schema_digest()}"\n'
        ),
        root / "contracts/v2/crypto_benchmark.schema.json": document(
            crypto_benchmark_v2.schema()
        ),
        root
        / "firmware/lora_node/main/generated/crypto_benchmark_vectors.h": vector_header,
        root / "firmware/lora_node/main/generated/crypto_benchmark_profile.h": (
            "#pragma once\n"
            f'#define CRYPTO_BENCH_PROFILE "{crypto_benchmark_v2.PROFILE}"\n'
            f'#define CRYPTO_BENCH_SCHEMA_SHA256 "{crypto_benchmark_v2.schema_digest()}"\n'
            f'#define CRYPTO_BENCH_VECTOR_SHA256 "{hashlib.sha256(vector_file.read_bytes()).hexdigest()}"\n'
        ),
        root / "firmware/lora_node/main/generated/radio_board.h": radio_header,
        root / "contracts/v2/audio.schema.json": document(audio_contract_v2.schema()),
        root / "contracts/v2/audio_homar_c5.schema.json": document(
            audio_contract_v2.schema(audio_contract_v2.C5_PROFILE)
        ),
        root / "contracts/v2/audio_homar_c5_v3.schema.json": document(
            audio_contract_v2.schema(audio_contract_v2.C5_V3_PROFILE)
        ),
        root / "contracts/v2/audio_homar_c5_v2.schema.json": document(
            audio_contract_v2.schema(audio_contract_v2.C5_V2_PROFILE)
        ),
        root / "firmware/lora_node/main/generated/audio_c5_profile.h": (
            "#pragma once\n"
            f'#define AUDIO_PROFILE "{audio_contract_v2.C5_PROFILE}"\n'
            f'#define AUDIO_SCHEMA_SHA256 "{audio_contract_v2.schema_digest(audio_contract_v2.C5_PROFILE)}"\n'
            f"#define AUDIO_MAX_SAMPLES {audio_contract_v2.MAX_SAMPLES}U\n"
            f"#define AUDIO_SAMPLE_RATE {audio_contract_v2.SAMPLE_RATE}U\n"
            f"#define AUDIO_OUTPUT_BCLK {c5_amp['bclk']}\n"
            f"#define AUDIO_OUTPUT_WS {c5_amp['lrc']}\n"
            f"#define AUDIO_OUTPUT_DIN {c5_amp['din']}\n"
            f"#define AUDIO_INPUT_BCLK {c5_mic['sck']}\n"
            f"#define AUDIO_INPUT_WS {c5_mic['ws']}\n"
            f"#define AUDIO_INPUT_SD {c5_mic['sd']}\n"
            f"#define AUDIO_HARDWARE_GAIN_DB {c5['amplifier']['hardware_gain_db']}\n"
            f"#define AUDIO_OUTPUT_ENABLE_GPIO {c5_amp['sd_mode']}\n"
            f"#define AUDIO_OUTPUT_ENABLE_ACTIVE_LEVEL {c5['amplifier']['enable_active_level']}\n"
            f"#define AUDIO_OUTPUT_SLOT_BITS {c5['amplifier']['i2s']['slot_bits']}\n"
            "#define AUDIO_WARMUP_SAMPLES 4800U\n"
            "#define AUDIO_OUTPUT_GAIN_DENOMINATOR 1\n"
            "#define AUDIO_SOFTWARE_GAIN_DB 0.0\n"
            "#define AUDIO_INPUT_GAIN 4\n"
            f'#define AUDIO_INPUT_CONVERSION "{audio_contract_v2.C5_INPUT_CONVERSION}"\n'
        ),
        root / "firmware/lora_node/main/generated/audio_profile.h": (
            "#pragma once\n"
            "#if defined(CONFIG_LORALAB_BOARD_HOMAR_C5) && CONFIG_LORALAB_BOARD_HOMAR_C5\n"
            '#include "generated/audio_c5_profile.h"\n'
            "#else\n"
            f'#define AUDIO_PROFILE "{audio_contract_v2.PROFILE}"\n'
            f'#define AUDIO_SCHEMA_SHA256 "{audio_contract_v2.schema_digest()}"\n'
            f"#define AUDIO_MAX_SAMPLES {audio_contract_v2.MAX_SAMPLES}U\n"
            f"#define AUDIO_SAMPLE_RATE {audio_contract_v2.SAMPLE_RATE}U\n"
            f"#define AUDIO_OUTPUT_BCLK {pins['bclk']}\n"
            f"#define AUDIO_OUTPUT_WS {pins['lrc']}\n"
            f"#define AUDIO_OUTPUT_DIN {pins['din']}\n"
            f"#define AUDIO_INPUT_BCLK {mic['sck']}\n"
            f"#define AUDIO_INPUT_WS {mic['ws']}\n"
            f"#define AUDIO_INPUT_SD {mic['sd']}\n"
            f"#define AUDIO_HARDWARE_GAIN_DB {board['amplifier']['hardware_gain_db']}\n"
            "#define AUDIO_OUTPUT_ENABLE_GPIO (-1)\n"
            "#define AUDIO_OUTPUT_ENABLE_ACTIVE_LEVEL 0\n"
            "#define AUDIO_OUTPUT_SLOT_BITS 16\n"
            "#define AUDIO_WARMUP_SAMPLES 4800U\n"
            "#define AUDIO_OUTPUT_GAIN_DENOMINATOR 8\n"
            "#define AUDIO_SOFTWARE_GAIN_DB -18.06179974\n"
            "#define AUDIO_INPUT_GAIN 1\n"
            '#define AUDIO_INPUT_CONVERSION "signed_high_16_bits_no_gain"\n'
            "#endif\n"
        ),
        root / "contracts/v2/diagnostic.schema.json": document(schema()),
        root / "contracts/v2/control.schema.json": document(control_v2.schema()),
        root / "contracts/v2/artifact.schema.json": document(
            artifact_contract_v2.schema()
        ),
        root / "firmware/lora_node/main/generated/artifact_profile.h": (
            "#pragma once\n"
            f'#define ARTIFACT_PROFILE "{artifact_contract_v2.PROFILE}"\n'
            f'#define ARTIFACT_SCHEMA_SHA256 "{artifact_contract_v2.schema_digest()}"\n'
            f"#define ARTIFACT_SLOTS {artifact_contract_v2.ARTIFACT_SLOTS}U\n"
            f"#define ARTIFACT_MAX_BYTES {artifact_contract_v2.MAX_ARTIFACT_BYTES}U\n"
            f"#define ARTIFACT_TOTAL_BYTES {artifact_contract_v2.TOTAL_ARTIFACT_BYTES}U\n"
            f"#define ARTIFACT_CHUNK_BYTES {artifact_contract_v2.CHUNK_BYTES}U\n"
        ),
        root / "firmware/lora_node/main/generated/contract_schema.h": (
            f'#pragma once\n#define CONTRACT_SCHEMA_SHA256 "{control_v2.schema_digest()}"\n'
        ),
        root / "firmware/diagnostic/main/contract_schema.h": (
            f'#pragma once\n#define CONTRACT_SCHEMA_SHA256 "{schema_digest()}"\n'
        ),
        root / "contracts/v2/known_data.schema.json": document(
            KnownDataPlan.model_json_schema()
        ),
        root / "contracts/v2/known_data_events.schema.json": document(
            rf_events_v2.schema()
        ),
        root / "contracts/v2/execution.schema.json": document(run_protocol_v2.schema()),
        root / "firmware/lora_node/main/generated/execution_profile.h": (
            "#pragma once\n"
            f'#define EXECUTION_PROFILE "{run_protocol_v2.EXECUTION_PROFILE}"\n'
            f'#define EXECUTION_SCHEMA_SHA256 "{run_protocol_v2.schema_digest()}"\n'
            f'#define RUN_ARM_WINDOW_US {run_protocol_v2.ARM_WINDOW_US}LL\n'
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Fail on drift without writing files"
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    stale = []
    for path, expected in outputs(root).items():
        if args.check:
            if not path.exists() or path.read_text() != expected:
                stale.append(str(path.relative_to(root)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(expected)
    if stale:
        print("Generated contract drift: " + ", ".join(stale))
        return 1
    print("Generated contracts match" if args.check else "Generated contracts updated")
    print(f"Diagnostic schema: {schema_digest()}")
    print(f"Execution schema: {run_protocol_v2.schema_digest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
