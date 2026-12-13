"""Exercise the real audio port with an isolated ESP-IDF DMA ring."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DRIVER = ROOT / "firmware/lora_node/main"

STUB = r"""
#pragma once
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

#define ESP_OK 0
#define ESP_ERR_TIMEOUT 0x107
#define ESP_ERROR_CHECK(call) assert((call) == ESP_OK)
#define GPIO_MODE_OUTPUT 1
#define GPIO_MODE_INPUT 2
#define GPIO_PULLDOWN_ENABLE 1
#define GPIO_PULLDOWN_DISABLE 0
#define GPIO_PULLUP_DISABLE 0
#define GPIO_INTR_DISABLE 0
#define MALLOC_CAP_INTERNAL 1
#define MALLOC_CAP_8BIT 2
#define I2S_NUM_0 0
#define I2S_NUM_1 1
#define I2S_ROLE_MASTER 1
#define I2S_GPIO_UNUSED -1
#define I2S_SLOT_MODE_STEREO 2
#define I2S_DATA_BIT_WIDTH_16BIT 16
#define I2S_DATA_BIT_WIDTH_32BIT 32
#define I2S_SLOT_BIT_WIDTH_32BIT 32
#define I2S_CHANNEL_DEFAULT_CONFIG(port, role) { (port), 0, 0, false }
#define I2S_STD_CLK_DEFAULT_CONFIG(rate) { (rate) }
#define I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(bits, mode) { (bits), (bits), (bits), (mode) }

typedef struct {
    uint64_t pin_bit_mask;
    int mode, pull_down_en, pull_up_en, intr_type;
} gpio_config_t;
typedef struct FakeChannel *i2s_chan_handle_t;
typedef int esp_err_t;
typedef struct {
    int port;
    unsigned dma_desc_num, dma_frame_num;
    bool auto_clear_before_cb;
} i2s_chan_config_t;
typedef struct { void *dma_buf; size_t size; } i2s_event_data_t;
typedef bool (*i2s_callback)(i2s_chan_handle_t, i2s_event_data_t *, void *);
typedef struct { i2s_callback on_sent, on_recv, on_recv_q_ovf; } i2s_event_callbacks_t;
typedef struct {
    struct { int rate; } clk_cfg;
    struct { int bits, slot_bit_width, ws_width, slots; } slot_cfg;
    struct { int mclk, bclk, ws, dout, din; } gpio_cfg;
} i2s_std_config_t;

int gpio_set_level(int pin, int level);
int gpio_config(const gpio_config_t *config);
int gpio_pullup_en(int pin);
int gpio_pullup_dis(int pin);
bool usb_serial_jtag_is_connected(void);
int64_t esp_timer_get_time(void);
void esp_rom_delay_us(unsigned delay);
#define ESP_ERR_INVALID_STATE 0x103
#define ESP_ERR_INVALID_ARG 0x102
#define ESP_ERR_INVALID_SIZE 0x104
size_t heap_caps_get_largest_free_block(unsigned caps);
void *heap_caps_calloc(size_t count, size_t size, unsigned caps);
void heap_caps_free(void *pointer);
int i2s_new_channel(const i2s_chan_config_t *, i2s_chan_handle_t *, i2s_chan_handle_t *);
int i2s_channel_init_std_mode(i2s_chan_handle_t, const i2s_std_config_t *);
int i2s_channel_register_event_callback(i2s_chan_handle_t, const i2s_event_callbacks_t *, void *);
int i2s_channel_preload_data(i2s_chan_handle_t, const void *, size_t, size_t *);
int i2s_channel_enable(i2s_chan_handle_t);
int i2s_channel_disable(i2s_chan_handle_t);
int i2s_del_channel(i2s_chan_handle_t);
esp_err_t i2s_channel_read(i2s_chan_handle_t, void *, size_t, size_t *, uint32_t);
"""

HARNESS = r"""
#include <stdio.h>
#include <string.h>
#include "audio/esp32_audio.h"
#include "stubs.h"
#include "generated/audio_profile.h"

#ifndef CONFIG_LORALAB_BOARD_HOMAR_C5
#define CONFIG_LORALAB_BOARD_HOMAR_C5 0
#endif
#ifndef CONFIG_LORALAB_C5_TX32_DIAGNOSTIC
#define CONFIG_LORALAB_C5_TX32_DIAGNOSTIC 0
#endif

enum {
    FRAMES = 128, RING = 4, RATE = 8000, MAX_SAMPLES = 24000, BLOCK_US = 16000,
    C5_STAGE_SAMPLES = 4096,
};
struct FakeChannel {
    uint8_t dma[RING][FRAMES * 8];
    unsigned next;
    size_t bytes_per_frame;
    bool input, open, enabled, auto_clear_before_cb;
    i2s_callback callback;
};
static struct FakeChannel channel;
static int amp_level;
static bool sd_pullup;
static int64_t time_us = 100000;
static uint32_t audible[MAX_SAMPLES + 40 * FRAMES];
static unsigned audible_frames;
static size_t staging_bytes;

int gpio_set_level(int pin, int level)
{
    assert(pin == 48);
    if (level) assert(channel.enabled && channel.next >= 2);
    amp_level = level;
    return ESP_OK;
}
int gpio_config(const gpio_config_t *config)
{
    if (config->mode == GPIO_MODE_OUTPUT) {
        assert(config->pin_bit_mask == (1ULL << 48) && config->pull_down_en);
        assert(!amp_level);
    } else {
        assert(config->mode == GPIO_MODE_INPUT && config->pin_bit_mask == (1ULL << 38));
        assert(!config->pull_up_en && !config->pull_down_en);
    }
    return ESP_OK;
}
int gpio_pullup_en(int pin)
{
    assert(pin == 38 && !sd_pullup);
    sd_pullup = true;
    return ESP_OK;
}
int gpio_pullup_dis(int pin)
{
    assert(pin == 38 && sd_pullup && !channel.open);
    sd_pullup = false;
    return ESP_OK;
}
static bool usb_host = true;
bool usb_serial_jtag_is_connected(void) { return usb_host; }
int64_t esp_timer_get_time(void) { return time_us; }
void esp_rom_delay_us(unsigned delay)
{
    assert(delay == 1000 && !amp_level && channel.enabled);
    time_us += delay;
}
static bool deny_staging;
size_t heap_caps_get_largest_free_block(unsigned caps)
{
    assert(caps == (MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
    return 54272;
}
void *heap_caps_calloc(size_t count, size_t size, unsigned caps)
{
    assert(!staging_bytes && caps == (MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
    if (deny_staging || (CONFIG_LORALAB_BOARD_HOMAR_C5 &&
                         count * size > heap_caps_get_largest_free_block(caps))) return NULL;
    staging_bytes = count * size;
    return calloc(count, size);
}
void heap_caps_free(void *buffer)
{
    if (buffer) {
        assert(staging_bytes);
        staging_bytes = 0;
        free(buffer);
    }
}
int i2s_new_channel(const i2s_chan_config_t *config, i2s_chan_handle_t *tx, i2s_chan_handle_t *rx)
{
    assert(!channel.open && config->dma_frame_num == FRAMES && config->dma_desc_num == RING);
    assert((tx && config->port == I2S_NUM_0) || (rx && config->port == I2S_NUM_1));
    memset(&channel, 0, sizeof(channel));
    channel.open = true;
    channel.input = rx != NULL;
    channel.auto_clear_before_cb = config->auto_clear_before_cb;
    *(tx ? tx : rx) = &channel;
    return ESP_OK;
}
int i2s_channel_init_std_mode(i2s_chan_handle_t current, const i2s_std_config_t *config)
{
    assert(config->gpio_cfg.mclk == I2S_GPIO_UNUSED);
    assert(config->clk_cfg.rate == RATE && config->slot_cfg.slots == 2);
    int bits = current->input || CONFIG_LORALAB_C5_TX32_DIAGNOSTIC ? 32 : 16;
    int slots = current->input || CONFIG_LORALAB_BOARD_HOMAR_C5 ? 32 : 16;
    assert(config->slot_cfg.bits == bits && config->slot_cfg.slot_bit_width == slots);
    assert(config->slot_cfg.ws_width == slots);
    if (current->input) {
        assert(config->gpio_cfg.bclk == 4 && config->gpio_cfg.dout == I2S_GPIO_UNUSED);
        assert(config->gpio_cfg.ws == (CONFIG_LORALAB_BOARD_HOMAR_C5 ? 6 : 5));
        assert(config->gpio_cfg.din == (CONFIG_LORALAB_BOARD_HOMAR_C5 ? 38 : 6));
    } else {
        assert(config->gpio_cfg.bclk == (CONFIG_LORALAB_BOARD_HOMAR_C5 ? 40 : 38));
        assert(config->gpio_cfg.ws == (CONFIG_LORALAB_BOARD_HOMAR_C5 ? 41 : 39));
        assert(config->gpio_cfg.dout == (CONFIG_LORALAB_BOARD_HOMAR_C5 ? 47 : 40));
        assert(config->gpio_cfg.din == I2S_GPIO_UNUSED);
    }
    current->bytes_per_frame = (size_t)bits * 2 / 8;
    return ESP_OK;
}
int i2s_channel_register_event_callback(i2s_chan_handle_t current,
                                       const i2s_event_callbacks_t *callbacks, void *context)
{
    assert(!context);
    current->callback = current->input ? callbacks->on_recv : callbacks->on_sent;
    assert(current->callback);
    return ESP_OK;
}
int i2s_channel_preload_data(i2s_chan_handle_t current, const void *data,
                             size_t bytes, size_t *loaded)
{
    assert(!CONFIG_LORALAB_BOARD_HOMAR_C5 && !current->input && !current->enabled);
    size_t block = FRAMES * current->bytes_per_frame;
    assert(bytes == block * RING);
    for (unsigned i = 0; i < RING; ++i)
        memcpy(current->dma[i], (const uint8_t *)data + i * block, block);
    *loaded = bytes;
    return ESP_OK;
}
int i2s_channel_enable(i2s_chan_handle_t current)
{
    assert(current->open && !current->enabled && !amp_level);
    current->enabled = true;
    return ESP_OK;
}
int i2s_channel_disable(i2s_chan_handle_t current)
{
    assert(current->open && current->enabled && !amp_level);
    current->enabled = false;
    return ESP_OK;
}
int i2s_del_channel(i2s_chan_handle_t current)
{
    assert(current->open && !current->enabled && !amp_level);
    current->open = false;
    return ESP_OK;
}

static void eof(unsigned index)
{
    i2s_event_data_t event = {channel.dma[index], FRAMES * channel.bytes_per_frame};
    if (channel.auto_clear_before_cb) memset(event.dma_buf, 0, event.size);
    assert(!channel.callback(&channel, &event, NULL));
}
static uint32_t wire_word(const uint8_t *slot)
{
    if (channel.bytes_per_frame == 4)
        return (uint32_t)slot[0] << 16 | (uint32_t)slot[1] << 24;
    return (uint32_t)slot[0] | (uint32_t)slot[1] << 8 |
        (uint32_t)slot[2] << 16 | (uint32_t)slot[3] << 24;
}
static void tx_step(bool deliver)
{
    assert(channel.enabled && !channel.input);
    const unsigned index = channel.next++ % RING;
    const unsigned slot_bytes = channel.bytes_per_frame / 2;
    for (unsigned i = 0; i < FRAMES; ++i) {
        const uint8_t *frame = channel.dma[index] + i * channel.bytes_per_frame;
        const uint32_t left = wire_word(frame);
        assert(left == wire_word(frame + slot_bytes));
        if (!CONFIG_LORALAB_BOARD_HOMAR_C5 || amp_level) {
            assert(audible_frames < sizeof(audible) / sizeof(audible[0]));
            audible[audible_frames++] = left;
        } else assert(left == 0);
    }
    time_us += BLOCK_US;
    if (deliver) eof(index);
}
static int16_t sample(unsigned index)
{
    const unsigned phase = (index * 1237U) % 65023U;
    return (int16_t)((int)phase - 32511);
}
static uint8_t pcm[MAX_SAMPLES * 2];
static void start_play(node_audio_port *audio, unsigned samples)
{
    for (unsigned i = 0; i < samples; ++i) {
        const uint16_t value = sample(i);
        pcm[2 * i] = value;
        pcm[2 * i + 1] = value >> 8;
    }
    audible_frames = 0;
    assert(audio->start(NULL, pcm, samples, false));
    const size_t expected_bytes = CONFIG_LORALAB_BOARD_HOMAR_C5 ?
        (samples < C5_STAGE_SAMPLES ? samples : C5_STAGE_SAMPLES) * 2 :
        (samples < RING * FRAMES ? RING * FRAMES : samples) * 4;
    assert(staging_bytes == expected_bytes);
    node_memory_inventory memory = {0};
    audio->memory_buffers(NULL, &memory);
    assert(memory.count == 1 && memory.items[0].requested_bytes == staging_bytes);
    const char *name = CONFIG_LORALAB_BOARD_HOMAR_C5 ?
        "audio_playback_mono" : "audio_playback_stereo";
    assert(!strcmp(memory.items[0].name, name));
}
static node_audio_progress poll(node_audio_port *audio)
{
    node_audio_progress progress;
    audio->poll(NULL, &progress);
    return progress;
}
static void stop(node_audio_port *audio)
{
    audio->stop(NULL);
    assert(!channel.open && !amp_level && !staging_bytes && !sd_pullup);
}

static void check_normal(node_audio_port *audio, unsigned samples)
{
    start_play(audio, samples);
    node_audio_progress progress = poll(audio);
    for (unsigned i = 0; !progress.done && i < 220; ++i) {
        tx_step(true);
        // Exercise repeat ring wraps and delayed control polling at startup.
        if (i < 6 && samples == 129) continue;
        // Exercise batched source refills during a long clip.
        if (i >= 2 && samples == MAX_SAMPLES && i % 17 != 0) continue;
        progress = poll(audio);
        assert(!progress.failed);
    }
    assert(progress.done && progress.samples == samples);
    unsigned start = 0;
    if (CONFIG_LORALAB_BOARD_HOMAR_C5) {
        while (start < audible_frames && !audible[start]) ++start;
        assert(start == RING * FRAMES);
    }
    assert(audible_frames >= start + samples);
    for (unsigned i = 0; i < samples; ++i) {
        const int16_t scaled = sample(i) / AUDIO_OUTPUT_GAIN_DENOMINATOR;
        assert(audible[start + i] == ((uint32_t)(uint16_t)scaled << 16));
        assert((pcm[2 * i] | pcm[2 * i + 1] << 8) == (uint16_t)sample(i));
    }
    for (unsigned i = start + samples; i < audible_frames; ++i) assert(!audible[i]);
    stop(audio);
}
static void check_staging_starvation(node_audio_port *audio)
{
    start_play(audio, MAX_SAMPLES);
    tx_step(true);
    tx_step(true);
    assert(!poll(audio).failed);
    for (unsigned i = 0; i <= C5_STAGE_SAMPLES / FRAMES; i++) tx_step(true);
    node_audio_progress progress = poll(audio);
    assert(!progress.done && progress.samples < MAX_SAMPLES);
    if (CONFIG_LORALAB_BOARD_HOMAR_C5) {
        assert(progress.failed && progress.underflows == 1);
        for (unsigned i = 0; i < RING; i++) tx_step(true);
        unsigned start = audible_frames;
        for (unsigned i = 0; i < RING; i++) tx_step(true);
        for (unsigned i = start; i < audible_frames; i++) assert(!audible[i]);
    } else {
        assert(!progress.failed && !progress.underflows);
    }
    stop(audio);
    check_normal(audio, MAX_SAMPLES);
}
static void check_missed(node_audio_port *audio, unsigned before)
{
    start_play(audio, 4096);
    for (unsigned i = 0; i < before; ++i) {
        tx_step(true);
        assert(!poll(audio).failed);
    }
    tx_step(false);  // DMA consumes this descriptor while its callback is lost.
    tx_step(true);   // The next EOF points at a different descriptor.
    node_audio_progress progress = poll(audio);
    for (unsigned i = 0; !progress.failed && !progress.done && i < 60; ++i) {
        tx_step(true);
        progress = poll(audio);
    }
    if (!progress.failed)
        fprintf(stderr, "Dropped EOF accepted: done=%d, samples=%u, underflows=%u\n",
                progress.done, progress.samples, progress.underflows);
    assert(progress.failed && progress.underflows == 1 && !progress.done);
    stop(audio);
}
static void check_repeat(node_audio_port *audio, unsigned before)
{
    start_play(audio, 4096);
    unsigned last = 0;
    for (unsigned i = 0; i < before; ++i) {
        last = channel.next % RING;
        tx_step(true);
        assert(!poll(audio).failed);
    }
    tx_step(false);
    eof(last);       // Callback repeats the previous descriptor address.
    node_audio_progress progress = poll(audio);
    assert(progress.failed && progress.underflows == 1);
    stop(audio);
}
static void check_stall(node_audio_port *audio, unsigned before, unsigned wait_us)
{
    start_play(audio, 4096);
    for (unsigned i = 0; i < before; ++i) {
        tx_step(true);
        assert(!poll(audio).failed);
    }
    time_us += wait_us;
    node_audio_progress progress = poll(audio);
    assert(progress.failed && progress.underflows == 1 && !progress.done);
    stop(audio);
    progress = poll(audio);
    assert(progress.failed && progress.underflows == 1 && !amp_level);
    check_normal(audio, 129);
}
static void check_fault_clears(node_audio_port *audio)
{
    start_play(audio, 4096);
    for (unsigned i = 0; i < 12; ++i) {
        tx_step(true);
        assert(!poll(audio).failed);
    }
    tx_step(false);
    tx_step(true);
    for (unsigned i = 0; i < RING; ++i) tx_step(true); // Delay owner polling by one turn.
    unsigned start = audible_frames;
    for (unsigned i = 0; i < RING; ++i) tx_step(true);
    for (unsigned i = start; i < audible_frames; ++i) assert(!audible[i]);
    assert(poll(audio).failed);
    stop(audio);
}
static void check_poll_after_stop(node_audio_port *audio)
{
    start_play(audio, 4096);
    tx_step(true);
    tx_step(true);
    assert(!poll(audio).failed);
    stop(audio);
    time_us += 4 * BLOCK_US;
    assert(!poll(audio).failed && !amp_level);
}
static void check_clock_wrap(node_audio_port *audio)
{
    time_us = UINT32_MAX - BLOCK_US / 2;
    check_normal(audio, 129);
    time_us = UINT32_MAX - BLOCK_US / 2;
    check_stall(audio, 0, 2 * BLOCK_US);
}
static void check_capture_after_cancel(node_audio_port *audio)
{
    start_play(audio, 4096);
    tx_step(true);
    tx_step(true);
    assert(!poll(audio).done);
    stop(audio);
    for (unsigned run = 0; run < 2; ++run) {
        uint8_t captured[2] = {0};
        assert(audio->start(NULL, captured, 1, true));
        for (unsigned i = 0; i < 38; ++i) {
            uint8_t *block = channel.dma[i % RING];
            for (unsigned j = 0; j < FRAMES; ++j) {
                uint32_t words[] = {0x12340000, 0x87650000};
                memcpy(block + j * sizeof(words), words, sizeof(words));
            }
            time_us += BLOCK_US;
            eof(i % RING);
        }
        node_audio_progress progress = poll(audio);
        assert(progress.done && !progress.failed && progress.samples == 1);
        const uint16_t expected = 0x1234 * AUDIO_INPUT_GAIN; // Below saturation for both profiles.
        assert(captured[0] == (uint8_t)expected && captured[1] == expected >> 8);
        assert(progress.raw_left_nonzero == 1 && progress.raw_right_nonzero == 1);
        assert(progress.raw_left_or == 0x12340000 && progress.raw_right_or == 0x87650000);
        stop(audio);
    }
    check_normal(audio, 129);  // Ring state is fresh when playback returns.
}
int main(int argc, char **argv)
{
    assert(argc == 2);
    node_audio_port audio = esp32_audio_port();
    assert(audio.playback && audio.capture);
    if (!strcmp(argv[1], "allocation_failure")) {
        deny_staging = true;
        assert(!audio.start(NULL, pcm, MAX_SAMPLES, false));
        const char *expected = CONFIG_LORALAB_BOARD_HOMAR_C5 ?
            "Playback staging allocation failed: need 8192, largest 54272" :
            "Playback staging allocation failed: need 96000, largest 54272";
        assert(!strcmp(audio.playback_start_error(), expected));
        assert(!channel.open && !amp_level && !staging_bytes);
        deny_staging = false;
        check_normal(&audio, 1);
    } else if (!strcmp(argv[1], "no_usb_host")) {
        usb_host = false;
#if CONFIG_LORALAB_BOARD_HOMAR_C5 && !defined(CONFIG_LORALAB_C5_USB_POWER_ONLY)
        assert(!audio.start(NULL, pcm, MAX_SAMPLES, false));
        assert(!strcmp(audio.playback_start_error(), "Playback USB link failed (0x103)"));
        assert(!channel.open && !amp_level && !staging_bytes);
#else
        check_normal(&audio, 129); // Legacy or USB-power-only: no host needed.
#endif
    } else if (!strcmp(argv[1], "normal")) {
        check_normal(&audio, 1);
        check_normal(&audio, 129);
        check_normal(&audio, 24000);
    } else if (!strcmp(argv[1], "miss_after_wrap")) check_missed(&audio, 12);
    else if (!strcmp(argv[1], "staging_starvation")) check_staging_starvation(&audio);
    else if (!strcmp(argv[1], "miss_bootstrap")) check_missed(&audio, 2);
    else if (!strcmp(argv[1], "miss_first")) check_missed(&audio, 0);
    else if (!strcmp(argv[1], "repeat_bootstrap")) check_repeat(&audio, 1);
    else if (!strcmp(argv[1], "repeat_after_wrap")) check_repeat(&audio, 12);
    else if (!strcmp(argv[1], "stall_startup")) check_stall(&audio, 0, 2 * BLOCK_US);
    else if (!strcmp(argv[1], "stall_running")) check_stall(&audio, 7, 3 * BLOCK_US + 1);
    else if (!strcmp(argv[1], "fault_clears")) check_fault_clears(&audio);
    else if (!strcmp(argv[1], "poll_after_stop")) check_poll_after_stop(&audio);
    else if (!strcmp(argv[1], "clock_wrap")) check_clock_wrap(&audio);
    else if (!strcmp(argv[1], "cancel_capture_repeat")) check_capture_after_cancel(&audio);
    else abort();
    return 0;
}
"""


@pytest.fixture(scope="module", params=["c5", "c5_tx32", "c5_usb_power", "legacy"])
def dma_driver(request, tmp_path_factory):
    compiler = shutil.which("cc")
    if not compiler:
        pytest.skip("A native C compiler is required")
    path = tmp_path_factory.mktemp(request.param)
    (path / "stubs.h").write_text(STUB)
    (path / "harness.c").write_text(HARNESS)
    for file in (
        "sdkconfig.h",
        "driver/gpio.h",
        "driver/i2s_std.h",
        "driver/usb_serial_jtag.h",
        "esp_check.h",
        "esp_heap_caps.h",
        "esp_rom_sys.h",
        "esp_timer.h",
    ):
        header = path / file
        header.parent.mkdir(exist_ok=True)
        header.write_text('#include "stubs.h"\n')
    exe = path / "dma_driver"
    definitions = ["-DCONFIG_LORALAB_AUDIO_CAPTURE=1", "-DCONFIG_LORALAB_AUDIO_PLAYBACK=1"]
    if request.param != "legacy":
        definitions += [
            "-DCONFIG_LORALAB_BOARD_HOMAR_C5=1",
            "-DCONFIG_LORALAB_MIC_SD_PULLUP_DIAGNOSTIC=1",
        ]
    if request.param == "c5_tx32":
        definitions.append("-DCONFIG_LORALAB_C5_TX32_DIAGNOSTIC=1")
    if request.param == "c5_usb_power":
        definitions.append("-DCONFIG_LORALAB_C5_USB_POWER_ONLY=1")
    build = subprocess.run(
        [
            compiler,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            *definitions,
            "-I",
            str(path),
            "-I",
            str(DRIVER),
            str(path / "harness.c"),
            str(DRIVER / "audio/esp32_audio.c"),
            str(DRIVER / "audio/pcm_samples.c"),
            "-o",
            str(exe),
        ],
        timeout=30,
        capture_output=True,
        text=True,
    )
    assert build.returncode == 0, build.stderr
    return exe


@pytest.mark.parametrize(
    "scenario",
    [
        "allocation_failure",
        "normal",
        "staging_starvation",
        "miss_after_wrap",
        "miss_bootstrap",
        "miss_first",
        "repeat_bootstrap",
        "repeat_after_wrap",
        "stall_startup",
        "stall_running",
        "fault_clears",
        "poll_after_stop",
        "clock_wrap",
        "cancel_capture_repeat",
        "no_usb_host",
    ],
)
def test_audio_dma(dma_driver, scenario):
    result = subprocess.run([str(dma_driver), scenario], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
