"""Compile the ESP32 adapter with an isolated GPIO/RMT HAL and portable clock core."""

import shutil
import subprocess
import sys

import pytest
from native_crypto import load_frame_cipher

from lora_testbed.paths import REPOSITORY_ROOT

_GPIO = """
#pragma once
#include <stdbool.h>
#include <stdint.h>
typedef int gpio_num_t;
typedef int esp_err_t;
#define ESP_OK 0
#define GPIO_NUM_MAX 49
#define GPIO_IS_VALID_GPIO(pin) ((pin) >= 0 && (pin) < GPIO_NUM_MAX)
#define GPIO_IS_VALID_OUTPUT_GPIO(pin) GPIO_IS_VALID_GPIO(pin)
enum { GPIO_MODE_DISABLE, GPIO_MODE_INPUT };
enum { GPIO_INTR_DISABLE, GPIO_INTR_POSEDGE };
#define GPIO_PULLDOWN_ENABLE 1
typedef struct { uint64_t pin_bit_mask; int mode, pull_down_en, intr_type; } gpio_config_t;
int gpio_config(const gpio_config_t *);
int gpio_install_isr_service(int);
int gpio_uninstall_isr_service(void);
int gpio_isr_handler_add(int, void (*)(void *), void *);
int gpio_isr_handler_remove(int);
int gpio_set_intr_type(int, int);
int gpio_intr_disable(int);
"""

_RMT = """
#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#define RMT_CLK_SRC_XTAL 1
typedef void *rmt_channel_handle_t;
typedef void *rmt_encoder_handle_t;
typedef struct {
    int gpio_num, clk_src;
    uint32_t resolution_hz, mem_block_symbols, trans_queue_depth;
} rmt_tx_channel_config_t;
typedef struct { int unused; } rmt_copy_encoder_config_t;
typedef struct { unsigned level0, duration0, level1, duration1; } rmt_symbol_word_t;
typedef struct {
    int loop_count;
    struct { bool queue_nonblocking; } flags;
} rmt_transmit_config_t;
int rmt_new_tx_channel(const rmt_tx_channel_config_t *, rmt_channel_handle_t *);
int rmt_new_copy_encoder(const rmt_copy_encoder_config_t *, rmt_encoder_handle_t *);
int rmt_enable(rmt_channel_handle_t);
int rmt_transmit(rmt_channel_handle_t, rmt_encoder_handle_t, const void *, size_t,
                 const rmt_transmit_config_t *);
int rmt_disable(rmt_channel_handle_t);
int rmt_del_channel(rmt_channel_handle_t);
int rmt_del_encoder(rmt_encoder_handle_t);
"""

_LOCKS = """
#pragma once
#include <assert.h>
typedef int portMUX_TYPE;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(lock) assert(++*(lock) == 1)
#define portEXIT_CRITICAL(lock) assert(--*(lock) == 0)
#define portENTER_CRITICAL_ISR(lock) portENTER_CRITICAL(lock)
#define portEXIT_CRITICAL_ISR(lock) portEXIT_CRITICAL(lock)
"""

_HARNESS = """
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "driver/gpio.h"
#include "driver/rmt_tx.h"
#include "platform/esp32_clock.h"

static bool lease_live = true, service, enabled, source_enabled, fail_transmit, fail_remove;
static int64_t local = 250;
static int active_input, input_releases, source_releases, loop_count;
static int tx_channel, encoder;
static void (*isr)(void *);
static void *isr_context;

int64_t esp_timer_get_time(void) { return local; }
int gpio_config(const gpio_config_t *p) {
    if (p->mode == GPIO_MODE_INPUT) {
        assert(p->pin_bit_mask == (1ULL << 15));
        assert(p->intr_type == GPIO_INTR_DISABLE && p->pull_down_en);
        active_input++;
    } else if (p->pin_bit_mask == (1ULL << 15)) {
        assert(!isr && !service);
        input_releases++;
    } else {
        assert(p->pin_bit_mask == (1ULL << 16) && !source_enabled);
        source_releases++;
    }
    return ESP_OK;
}
int gpio_install_isr_service(int flags) {
    assert(!flags && !service);
    service = true;
    return ESP_OK;
}
int gpio_uninstall_isr_service(void) {
    assert(!isr && service);
    service = false;
    return ESP_OK;
}
int gpio_isr_handler_add(int pin, void (*handler)(void *), void *context) {
    assert(pin == 15 && service && !isr);
    isr = handler;
    isr_context = context;
    return ESP_OK;
}
int gpio_isr_handler_remove(int pin) {
    assert(pin == 15 && isr && !enabled);
    if (fail_remove)
        return -1;
    isr = NULL;
    return ESP_OK;
}
int gpio_set_intr_type(int pin, int mode) {
    assert(pin == 15 && mode == GPIO_INTR_POSEDGE && isr);
    enabled = true;
    return ESP_OK;
}
int gpio_intr_disable(int pin) {
    assert(pin == 15);
    enabled = false;
    return ESP_OK;
}
int rmt_new_tx_channel(const rmt_tx_channel_config_t *c, rmt_channel_handle_t *out) {
    assert(c->gpio_num == 16 && c->clk_src == RMT_CLK_SRC_XTAL && c->resolution_hz == 1000000);
    assert(c->mem_block_symbols == 48 && c->trans_queue_depth == 1 && !source_enabled);
    *out = &tx_channel;
    return ESP_OK;
}
int rmt_new_copy_encoder(const rmt_copy_encoder_config_t *c, rmt_encoder_handle_t *out) {
    assert(c);
    *out = &encoder;
    return ESP_OK;
}
int rmt_enable(rmt_channel_handle_t c) {
    assert(c == &tx_channel && !source_enabled);
    source_enabled = true;
    return ESP_OK;
}
int rmt_transmit(rmt_channel_handle_t c, rmt_encoder_handle_t e, const void *payload, size_t size,
                 const rmt_transmit_config_t *settings) {
    assert(c == &tx_channel && e == &encoder && source_enabled);
    const rmt_symbol_word_t *pulse = payload;
    assert(size == 2 * sizeof(*pulse));
    assert(pulse[0].level0 == 1 && !pulse[0].level1 && !pulse[1].level0 && !pulse[1].level1);
    assert(pulse[0].duration0 + pulse[0].duration1 +
           pulse[1].duration0 + pulse[1].duration1 == 100000);
    assert(settings->flags.queue_nonblocking);
    loop_count = settings->loop_count;
    return fail_transmit ? -1 : ESP_OK;
}
int rmt_disable(rmt_channel_handle_t c) {
    assert(c == &tx_channel && source_enabled);
    source_enabled = false;
    return ESP_OK;
}
int rmt_del_channel(rmt_channel_handle_t c) {
    assert(c == &tx_channel && !source_enabled);
    return ESP_OK;
}
int rmt_del_encoder(rmt_encoder_handle_t e) {
    assert(e == &encoder && !source_enabled);
    return ESP_OK;
}
static bool owner(void *context, const clock_control_scope *scope) {
    return lease_live && context && scope->role == CLOCK_ROLE_A;
}

int main(int argc, char **argv) {
    assert(argc == 2);
    int scenario = argv[1][0] - '0';
    clock_control *c = esp32_clock_init(15, 16, 100, owner, &lease_live);
    assert(c && !active_input && c->port.method == CLOCK_EDGE_ISR_TIMESTAMP);
    assert(!esp32_clock_init(15, 16, 100, owner, &lease_live));
    clock_control_scope scope = {
        .role = CLOCK_ROLE_A, .run_id = {{1}}, .owner_id = {{2}}, .calibration_id = {{3}},
        .a = {.device_id = "A", .boot_id = "A:1", .capture_id = {{4}}},
        .b = {.device_id = "B", .boot_id = "B:1", .capture_id = {{5}}},
        .configuration_sha256 = {1}, .deadline_local_us = 12000000,
    };
    uint32_t count = scenario == 0 ? 32 : 0;
    assert(clock_control_arm(c, &scope, count, 100000));
    assert(enabled && service && active_input == 1);
    clock_arm_receipt peer = {.scope = scope, .count = count, .interval_us = 100000};
    peer.scope.role = CLOCK_ROLE_B;
    peer.scope.owner_id.bytes[0] = 9;
    fail_transmit = scenario == 2;
    bool emitted = clock_control_emit(c, &scope, &peer);
    assert(emitted == !fail_transmit);
    if (fail_transmit) {
        assert(clock_control_snapshot(c).state == CLOCK_PLATFORM_ERROR);
        assert(!enabled && !isr && !service && !source_enabled);
    } else {
        assert(loop_count == (count ? 32 : -1));
        for (unsigned i = 0; i < 32; i++) {
            local += 100000;
            isr(isr_context);
            clock_control_sample sample;
            assert(clock_control_next(c, &scope, &sample));
            assert(sample.edge.index == i && sample.edge.local_us == local);
            assert(sample.method == CLOCK_EDGE_ISR_TIMESTAMP);
        }
        if (scenario == 0) {
            assert(clock_control_snapshot(c).capture.state == CLOCK_CAPTURE_BURST_READY);
            fail_remove = true;
            assert(!clock_control_stop(c, &scope));
            assert(clock_control_snapshot(c).cleanup_pending);
            isr(isr_context); // A late writer is fenced despite pending driver teardown.
            fail_remove = false;
            assert(clock_control_stop(c, &scope));
            assert(clock_control_snapshot(c).capture.recorded == 32);
        } else {
            lease_live = false;
            clock_control_tick(c);
            assert(clock_control_snapshot(c).state == CLOCK_OWNER_LOST);
        }
        assert(!enabled && !isr && !service && !source_enabled);
    }
    assert(input_releases == 1 && source_releases == 1);
    return 0;
}
"""


def test_esp32_driver_fences_rising_edges_on_stop_lease_loss_and_source_failure(tmp_path):
    compiler = shutil.which("clang") or shutil.which("cc")
    if not compiler:
        pytest.skip("Native ESP32 driver fixture requires a C compiler")
    main = REPOSITORY_ROOT / "firmware/lora_node/main"
    for folder in ("driver", "freertos", "soc"):
        (tmp_path / folder).mkdir()
    files = {
        "driver/gpio.h": _GPIO,
        "driver/rmt_tx.h": _RMT,
        "freertos/FreeRTOS.h": _LOCKS,
        "esp_timer.h": "#include <stdint.h>\nint64_t esp_timer_get_time(void);\n",
        "soc/soc_caps.h": "#define SOC_RMT_MEM_WORDS_PER_CHANNEL 48\n",
        "clock_hal.c": _HARNESS,
    }
    for path, raw in files.items():
        (tmp_path / path).write_text(raw)
    output = tmp_path / "clock_hal"
    toolchain = ["xcrun", "--sdk", "macosx", "clang"] if sys.platform == "darwin" else [compiler]
    subprocess.run(
        [
            *toolchain,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(tmp_path),
            "-I",
            str(main),
            str(main / "platform/esp32_clock.c"),
            str(main / "timing/clock_capture.c"),
            str(main / "timing/clock_control.c"),
            str(tmp_path / "clock_hal.c"),
            "-o",
            str(output),
        ],
        check=True,
        timeout=30,
    )
    for scenario in range(3):
        subprocess.run([str(output), str(scenario)], check=True, timeout=2)


_LOAD_HARNESS = """
#include <assert.h>
#include "timing/clock_load.h"

static int64_t ticks(void *context) {
    return *(int64_t *)context;
}

int main(void) {
    int64_t now = 10000;
    uint8_t profile[32] = {1};
    clock_load load = {0};
    assert(clock_load_start(&load, now, 20000000, profile, &now, ticks));
    assert(!clock_load_start(&load, now, 20000000, profile, &now, ticks));
    assert(load.state == CLOCK_LOAD_RUNNING && load.worker);
    for (unsigned i = 0; i < CLOCK_LOAD_RING; i++) {
        clock_load_tick(&load, &now, ticks);
        const clock_load_batch *batch = &load.batches[i];
        assert(load.produced == i + 1 && batch->scheduled == now && batch->started == now);
        assert(batch->started <= batch->finished);
        const crypto_benchmark_status state = crypto_benchmark_progress(load.worker);
        assert(state.checked[0][0] + state.checked[0][1] + state.checked[0][2] ==
               load.produced * CLOCK_LOAD_CALLS);
        now += CLOCK_LOAD_PERIOD_US;
    }
    clock_load_tick(&load, &now, ticks);
    assert(load.produced == CLOCK_LOAD_RING && load.state == CLOCK_LOAD_FAILED && !load.worker);
    load = (clock_load){0};
    assert(clock_load_start(&load, now, now + 1000000, profile, &now, ticks));
    clock_load_tick(&load, &now, ticks);
    assert(clock_load_stop(&load, now));
    assert(load.state == CLOCK_LOAD_STOPPED && !load.worker && load.produced == 1);
    now += CLOCK_LOAD_PERIOD_US;
    clock_load_tick(&load, &now, ticks);
    assert(load.produced == 1 && clock_load_stop(&load, now));
    load = (clock_load){0};
    assert(clock_load_start(&load, now, now + 100000, profile, &now, ticks));
    now += CLOCK_LOAD_LATE_US + 1;
    clock_load_tick(&load, &now, ticks);
    assert(load.state == CLOCK_LOAD_FAILED && load.produced == 0 && !load.worker);
    return 0;
}
"""


def test_processing_load_runs_real_psa_and_retains_a_bounded_progress_prefix(
    tmp_path,
):
    compiler = shutil.which("clang") or shutil.which("cc")
    if not compiler:
        pytest.skip("Native processing load check requires a C compiler")
    toolchain = ["xcrun", "--sdk", "macosx", "clang"] if sys.platform == "darwin" else [compiler]
    main = REPOSITORY_ROOT / "firmware/lora_node/main"
    harness = tmp_path / "clock_load_harness.c"
    harness.write_text(_LOAD_HARNESS)
    crypto = load_frame_cipher()
    output = tmp_path / "clock_load_harness"
    subprocess.run(
        [
            *toolchain,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(main),
            str(main / "timing/clock_load.c"),
            str(harness),
            crypto._name,
            "-Wl,-rpath," + str(REPOSITORY_ROOT / "firmware/lora_node/.cache/native-crypto/build"),
            "-o",
            str(output),
        ],
        check=True,
        timeout=30,
    )
    subprocess.run([str(output)], check=True, timeout=5)
