"""Check the real C5 task reader with an isolated, finite DMA queue."""

import shutil
import subprocess

import pytest
from test_esp32_audio_dma_native import DRIVER, STUB

HARNESS = r"""
#include <string.h>
#include "audio/esp32_audio.h"
#include "stubs.h"
#include "generated/audio_profile.h"

enum { FRAMES = 128, DESCRIPTORS = 4, FRAME_US = 16000, WARMUP = 4800, SAMPLES = 24000 };
struct FakeChannel {
    bool open, enabled, configured;
    i2s_callback overflow;
};
static struct FakeChannel channel;
static bool pullup, input_pad_ready, pad_failure;
static int64_t now_us = 100000, next_dma;
static unsigned produced, read_frames, read_calls;
static enum { READ_NORMAL, READ_ERROR, READ_SHORT, READ_PARTIAL_TIMEOUT } fault;
static uint8_t pcm[SAMPLES * 2];

int gpio_set_level(int pin, int level) { assert(pin == 48 && !level); return ESP_OK; }
int gpio_config(const gpio_config_t *config)
{
    if (config->mode == GPIO_MODE_OUTPUT) assert(config->pin_bit_mask == (1ULL << 48));
    else {
        assert(config->mode == GPIO_MODE_INPUT && config->pin_bit_mask == (1ULL << 38));
        assert(config->pull_up_en == GPIO_PULLUP_DISABLE);
        assert(config->pull_down_en == GPIO_PULLDOWN_DISABLE);
        assert(config->intr_type == GPIO_INTR_DISABLE && !channel.open && !pullup);
        if (pad_failure) return ESP_ERR_INVALID_STATE;
        input_pad_ready = true;
    }
    return ESP_OK;
}
int gpio_pullup_en(int pin)
{
    assert(pin == 38 && channel.configured && !channel.enabled && !pullup);
    pullup = true;
    return ESP_OK;
}
int gpio_pullup_dis(int pin)
{
    assert(pin == 38 && !channel.open && pullup);
    pullup = false;
    return ESP_OK;
}
bool usb_serial_jtag_is_connected(void) { return true; }
int64_t esp_timer_get_time(void) { return now_us; }
void esp_rom_delay_us(unsigned delay) { (void)delay; abort(); }
size_t heap_caps_get_largest_free_block(unsigned caps) { (void)caps; abort(); }
void *heap_caps_calloc(size_t count, size_t size, unsigned caps)
{
    (void)count; (void)size; (void)caps; abort();
}
void heap_caps_free(void *pointer) { assert(!pointer); }
int i2s_new_channel(const i2s_chan_config_t *config, i2s_chan_handle_t *tx, i2s_chan_handle_t *rx)
{
    assert(input_pad_ready && !channel.open && !tx && rx && config->port == I2S_NUM_1);
    input_pad_ready = false;
    assert(config->dma_frame_num == FRAMES && config->dma_desc_num == DESCRIPTORS);
    channel = (struct FakeChannel){.open = true};
    produced = read_frames = read_calls = 0;
    *rx = &channel;
    return ESP_OK;
}
int i2s_channel_init_std_mode(i2s_chan_handle_t current, const i2s_std_config_t *config)
{
    assert(current == &channel && channel.open);
    assert(config->clk_cfg.rate == 8000 && config->slot_cfg.slots == 2);
    assert(config->slot_cfg.bits == 32 && config->slot_cfg.slot_bit_width == 32);
    assert(config->slot_cfg.ws_width == 32 && config->gpio_cfg.mclk == I2S_GPIO_UNUSED);
    assert(config->gpio_cfg.bclk == 4 && config->gpio_cfg.ws == 6);
    assert(config->gpio_cfg.din == 38 && config->gpio_cfg.dout == I2S_GPIO_UNUSED);
    channel.configured = true;
    return ESP_OK;
}
int i2s_channel_register_event_callback(i2s_chan_handle_t current,
                                       const i2s_event_callbacks_t *callbacks, void *context)
{
    assert(current == &channel && channel.configured && pullup && !context);
    assert(!callbacks->on_sent && !callbacks->on_recv && callbacks->on_recv_q_ovf);
    channel.overflow = callbacks->on_recv_q_ovf;
    return ESP_OK;
}
int i2s_channel_enable(i2s_chan_handle_t current)
{
    assert(current == &channel && channel.overflow && !channel.enabled);
    channel.enabled = true;
    next_dma = now_us + FRAME_US;
    return ESP_OK;
}
int i2s_channel_disable(i2s_chan_handle_t current)
{
    assert(current == &channel && channel.enabled);
    channel.enabled = false;
    return ESP_OK;
}
int i2s_del_channel(i2s_chan_handle_t current)
{
    assert(current == &channel && channel.open && !channel.enabled);
    channel.open = false;
    return ESP_OK;
}

static uint32_t left_word(unsigned frame)
{
    if (frame < WARMUP) return 0xffffffff;
    return ((frame * 157U) & 0xffffU) << 16;
}
static uint32_t right_word(unsigned frame)
{
    if (frame < WARMUP) return 0xffffffff;
    return frame % 2 ? 0x80000000 : 0;
}
esp_err_t i2s_channel_read(i2s_chan_handle_t current, void *destination, size_t size,
                           size_t *bytes, uint32_t timeout)
{
    assert(current == &channel && channel.enabled && !timeout && size == FRAMES * 8);
    ++read_calls;
    *bytes = 0;
    if (fault == READ_ERROR) return ESP_ERR_INVALID_STATE;
    if (fault == READ_SHORT || fault == READ_PARTIAL_TIMEOUT) {
        *bytes = size - 8;
        memset(destination, 0, *bytes);
        return fault == READ_SHORT ? ESP_OK : ESP_ERR_TIMEOUT;
    }
    if (read_frames == produced) return ESP_ERR_TIMEOUT;
    uint8_t *slots = destination;
    for (unsigned i = 0; i < FRAMES; ++i) {
        uint32_t frame[] = {left_word(read_frames + i), right_word(read_frames + i)};
        memcpy(slots + i * sizeof(frame), frame, sizeof(frame));
    }
    read_frames += FRAMES;
    *bytes = size;
    return ESP_OK;
}
static void advance(unsigned us)
{
    now_us += us;
    while (next_dma <= now_us) {
        if (produced - read_frames == FRAMES * (DESCRIPTORS - 1)) {
            assert(!channel.overflow(&channel, NULL, NULL));
            read_frames += FRAMES;
        }
        produced += FRAMES;
        next_dma += FRAME_US;
    }
}
static node_audio_progress poll(node_audio_port *audio)
{
    node_audio_progress progress;
    unsigned before = read_calls;
    audio->poll(NULL, &progress);
    assert(read_calls - before < DESCRIPTORS);
    return progress;
}
static void stop(node_audio_port *audio)
{
    audio->stop(NULL);
    assert(!channel.open && !pullup);
    unsigned before = read_calls;
    poll(audio);
    assert(read_calls == before);
}
static void check_capture(node_audio_port *audio, unsigned samples)
{
    memset(pcm, 0xa5, sizeof(pcm));
    assert(audio->start(NULL, pcm, samples, true));
    node_audio_progress progress = poll(audio);
    assert(!progress.failed && !progress.samples);
    for (unsigned i = 0; !progress.done && i < 130; ++i) {
        advance(30000); // USB read timeout (20ms) plus one 100Hz RTOS tick.
        progress = poll(audio);
        assert(!progress.failed);
    }
    assert(progress.done && progress.samples == samples);
    assert(progress.dma_frames == (WARMUP + samples + FRAMES - 1) / FRAMES * FRAMES);
    uint32_t left_or = 0;
    unsigned left_count = 0;
    for (unsigned i = 0; i < samples; ++i) {
        uint32_t word = left_word(WARMUP + i);
        int32_t gained = (int16_t)(word >> 16) * AUDIO_INPUT_GAIN;
        if (gained > INT16_MAX) gained = INT16_MAX;
        if (gained < INT16_MIN) gained = INT16_MIN;
        uint16_t expected = (uint16_t)gained;
        assert(pcm[2 * i] == (uint8_t)expected && pcm[2 * i + 1] == (uint8_t)(expected >> 8));
        left_or |= word;
        left_count += word != 0;
    }
    assert(progress.raw_left_nonzero == left_count && progress.raw_left_or == left_or);
    assert(progress.raw_right_nonzero == samples / 2);
    assert(progress.raw_right_or == (samples > 1 ? 0x80000000 : 0));
    if (samples < SAMPLES) assert(pcm[2 * samples] == 0xa5);
    stop(audio);
}
int main(int argc, char **argv)
{
    assert(argc == 2);
    node_audio_port audio = esp32_audio_port();
    assert(audio.capture);
    if (!strcmp(argv[1], "pad_failure")) {
        pad_failure = true;
        assert(!audio.start(NULL, pcm, SAMPLES, true));
        assert(!channel.open && !pullup && !input_pad_ready);
        pad_failure = false;
        check_capture(&audio, 1);
        return 0;
    }
    if (!strcmp(argv[1], "normal")) {
        check_capture(&audio, SAMPLES);
        check_capture(&audio, 129);
        return 0;
    }
    assert(audio.start(NULL, pcm, SAMPLES, true));
    if (!strcmp(argv[1], "cancel")) {
        node_audio_progress progress;
        for (unsigned i = 0; i < 21; ++i) {
            advance(30000);
            progress = poll(&audio);
            assert(!progress.failed);
        }
        assert(progress.samples > 0);
        advance(FRAME_US); // Leave a completed descriptor queued at cancellation.
        stop(&audio);
        node_audio_progress stopped = poll(&audio);
        assert(!stopped.failed && !stopped.done && stopped.samples == progress.samples);
    } else {
        bool deadline = false;
        if (!strcmp(argv[1], "stall")) {
            now_us += 3 * FRAME_US;
            assert(!poll(&audio).failed);
            ++now_us;
            deadline = true;
        } else if (!strcmp(argv[1], "overflow")) {
            advance(DESCRIPTORS * FRAME_US);
            deadline = true;
        } else if (!strcmp(argv[1], "read_error")) fault = READ_ERROR;
        else if (!strcmp(argv[1], "short_read")) fault = READ_SHORT;
        else if (!strcmp(argv[1], "partial_timeout")) fault = READ_PARTIAL_TIMEOUT;
        else abort();
        node_audio_progress progress = poll(&audio);
        assert(progress.failed && !progress.done && !progress.samples && !progress.dma_frames);
        assert(progress.underflows == (unsigned)deadline);
        stop(&audio);
        assert(poll(&audio).failed);
        fault = READ_NORMAL;
    }
    check_capture(&audio, 1);
    return 0;
}
"""


@pytest.fixture(scope="module")
def rx_task_driver(tmp_path_factory):
    compiler = shutil.which("cc")
    if not compiler:
        pytest.skip("A native C compiler is required")
    path = tmp_path_factory.mktemp("c5_rx_task")
    (path / "stubs.h").write_text(STUB)
    (path / "harness.c").write_text(HARNESS)
    for name in (
        "sdkconfig.h",
        "driver/gpio.h",
        "driver/i2s_std.h",
        "driver/usb_serial_jtag.h",
        "esp_check.h",
        "esp_heap_caps.h",
        "esp_rom_sys.h",
        "esp_timer.h",
    ):
        header = path / name
        header.parent.mkdir(exist_ok=True)
        header.write_text('#include "stubs.h"\n')
    exe = path / "rx_task_driver"
    result = subprocess.run(
        [
            compiler,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DCONFIG_LORALAB_BOARD_HOMAR_C5=1",
            "-DCONFIG_LORALAB_AUDIO_CAPTURE=1",
            "-DCONFIG_LORALAB_C5_RX_TASK_DIAGNOSTIC=1",
            "-DCONFIG_LORALAB_MIC_SD_PULLUP_DIAGNOSTIC=1",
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
    assert result.returncode == 0, result.stderr
    return exe


@pytest.mark.parametrize(
    "case",
    [
        "normal",
        "cancel",
        "stall",
        "overflow",
        "read_error",
        "short_read",
        "partial_timeout",
        "pad_failure",
    ],
)
def test_c5_task_reader(rx_task_driver, case):
    result = subprocess.run([rx_task_driver, case], capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
