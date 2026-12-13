#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include "sdkconfig.h"
#include "driver/gpio.h"
#include "driver/i2s_std.h"
#include "driver/usb_serial_jtag.h"
#ifdef CONFIG_LORALAB_MIC_PIN_DIAGNOSTIC
#include "hal/gpio_ll.h"
#include "soc/gpio_struct.h"
#endif
#include "esp_check.h"
#include "esp_heap_caps.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "audio/esp32_audio.h"
#include "audio/pcm_samples.h"
#include "generated/audio_profile.h"

#ifndef CONFIG_LORALAB_AUDIO_PLAYBACK
#define CONFIG_LORALAB_AUDIO_PLAYBACK 0
#endif

#ifndef CONFIG_LORALAB_AUDIO_CAPTURE
#define CONFIG_LORALAB_AUDIO_CAPTURE 0
#endif

#define FRAMES 128U
#define DESCRIPTORS 4U
#ifdef CONFIG_LORALAB_C5_TX32_DIAGNOSTIC
#define OUTPUT_DMA_FRAME_BYTES (2 * sizeof(uint32_t))
#define OUTPUT_DATA_WIDTH I2S_DATA_BIT_WIDTH_32BIT
#else
#define OUTPUT_DMA_FRAME_BYTES (2 * sizeof(int16_t))
#define OUTPUT_DATA_WIDTH I2S_DATA_BIT_WIDTH_16BIT
#endif
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
#define OUTPUT_STAGING_SAMPLES (32U * FRAMES)
#endif
#define OUTPUT_DESCRIPTOR_US ((FRAMES * 1000000U) / AUDIO_SAMPLE_RATE)
#define OUTPUT_FIRST_EOF_TIMEOUT_US (7U * OUTPUT_DESCRIPTOR_US / 4U)
#define OUTPUT_REFILL_TIMEOUT_US (3U * OUTPUT_DESCRIPTOR_US)
#define AMP_CLOCK_SETTLE_FRAMES (2 * FRAMES)
#define AMP_SHUTDOWN_US 1000U

static struct {
    i2s_chan_handle_t channel;
    bool enabled;
    int16_t *staging;
    size_t staging_bytes;
    uint32_t target;
    atomic_uint loaded;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    const uint8_t *source;
    atomic_uint staged;
#endif
    const void *dma_buffers[DESCRIPTORS];
    atomic_uint last_callback_us;
    atomic_uint frames, underflows;
    atomic_uint first_sample_frame;
    atomic_bool amplifier_enabled;
} output;

#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
static void stage_output(void)
{
    // The caller retains ownership of the committed source until stop.
    // Only the control task accesses it, including when it resides in PSRAM.
    uint32_t loaded = atomic_load(&output.loaded);
    uint32_t staged = atomic_load(&output.staged);
    uint32_t limit = loaded + OUTPUT_STAGING_SAMPLES;
    if (limit > output.target) limit = output.target;
    for (uint32_t i = staged; i < limit; i++) {
        output.staging[i % OUTPUT_STAGING_SAMPLES] = pcm_output_sample(output.source + i * sizeof(int16_t));
    }
    atomic_store(&output.staged, limit);
}
#endif

static bool output_buffer_in_order(const void *buffer, uint32_t frames)
{
    unsigned index = (frames / FRAMES) % DESCRIPTORS;
    if (frames >= FRAMES * DESCRIPTORS) return output.dma_buffers[index] == buffer;
    // Learn the ring from the first pass. An early repeat means an EOF was lost.
    for (unsigned i = 0; i < index; i++)
        if (output.dma_buffers[i] == buffer) return false;
    output.dma_buffers[index] = buffer;
    return true;
}

static bool output_callback_late(uint32_t frames, uint32_t last_us)
{
    // Unsigned subtraction handles timer wrap within a bounded operation.
    uint32_t elapsed_us = (uint32_t)esp_timer_get_time() - last_us;
    // The first EOF has no predecessor to check, so bound its startup delay.
    return elapsed_us > (frames ? OUTPUT_REFILL_TIMEOUT_US : OUTPUT_FIRST_EOF_TIMEOUT_US);
}

static bool sent(i2s_chan_handle_t channel, i2s_event_data_t *event, void *context)
{
    (void)channel; (void)context;
    if (atomic_load(&output.underflows)) return false;
    uint32_t last_us = atomic_load(&output.last_callback_us);
    uint32_t frames = atomic_load(&output.frames);
    if (!event->dma_buf || event->size != FRAMES * OUTPUT_DMA_FRAME_BYTES ||
        output_callback_late(frames, last_us) || !output_buffer_in_order(event->dma_buf, frames)) {
        atomic_store(&output.underflows, 1);
        return false;
    }
    uint32_t completed = atomic_fetch_add(&output.frames, FRAMES) + FRAMES;
    atomic_store(&output.last_callback_us, (uint32_t)esp_timer_get_time());
    uint32_t first = atomic_load(&output.first_sample_frame);
    if (first == UINT32_MAX && atomic_load(&output.amplifier_enabled)) {
        // This descriptor returns after the other queued silent descriptors.
        first = completed + (DESCRIPTORS - 1) * FRAMES;
        atomic_store(&output.first_sample_frame, first);
    }
    uint32_t loaded = atomic_load(&output.loaded);
    uint32_t available = first == UINT32_MAX ? 0 : output.target - loaded;
    if (available > FRAMES) available = FRAMES;
    size_t bytes = available * OUTPUT_DMA_FRAME_BYTES;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    if (loaded + available > atomic_load(&output.staged)) {
        // The SDK already cleared this descriptor. Stop refilling on starvation.
        atomic_store(&output.underflows, 1);
        return false;
    }
    for (uint32_t i = 0; i < available; i++) {
        int16_t value = output.staging[(loaded + i) % OUTPUT_STAGING_SAMPLES];
#ifdef CONFIG_LORALAB_C5_TX32_DIAGNOSTIC
        uint32_t slots[] = {(uint32_t)(uint16_t)value << 16, (uint32_t)(uint16_t)value << 16};
#else
        int16_t slots[] = {value, value};
#endif
        memcpy((uint8_t *)event->dma_buf + i * sizeof(slots), slots, sizeof(slots));
    }
#else
    if (bytes) memcpy(event->dma_buf, output.staging + loaded * 2, bytes);
#endif
    memset((uint8_t *)event->dma_buf + bytes, 0, event->size - bytes);
    atomic_store(&output.loaded, loaded + available);
    return false;
}
static void stop_output(void *context)
{
    (void)context;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    gpio_set_level(AUDIO_OUTPUT_ENABLE_GPIO, !AUDIO_OUTPUT_ENABLE_ACTIVE_LEVEL);
    if (atomic_exchange(&output.amplifier_enabled, false)) esp_rom_delay_us(AMP_SHUTDOWN_US);
#endif
    // No blocking writer owns this channel; disabling stops callbacks before free.
    if (output.enabled) ESP_ERROR_CHECK(i2s_channel_disable(output.channel));
    output.enabled = false;
    if (output.channel) ESP_ERROR_CHECK(i2s_del_channel(output.channel));
    output.channel = NULL;
    heap_caps_free(output.staging);
    output.staging = NULL;
    output.staging_bytes = 0;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    output.source = NULL;
#endif
}
// Copied into the operation result on the serialized control task.
static char output_start_error[76];

static const char *playback_start_error(void)
{
    return output_start_error;
}

static bool output_start_failed(const char *step, int error)
{
    snprintf(output_start_error, sizeof(output_start_error), "Playback %s failed (0x%x)", step, (unsigned)error);
    return false;
}

static bool start_output(void *context, uint8_t *pcm, uint32_t samples)
{
    (void)context;
    if (output.channel) return output_start_failed("channel already open", ESP_ERR_INVALID_STATE);
    if (!samples || samples > AUDIO_MAX_SAMPLES) return output_start_failed("sample count", ESP_ERR_INVALID_ARG);
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0 && !defined(CONFIG_LORALAB_C5_USB_POWER_ONLY)
    // This is a USB-only playback profile. Host link is a recovery condition,
    // not a measurement of the amplifier supply. A USB-power-only image instead
    // relies on the battery staying disconnected, so running implies VBUS.
    if (!usb_serial_jtag_is_connected()) return output_start_failed("USB link", ESP_ERR_INVALID_STATE);
#endif
    memset(&output, 0, sizeof(output));
    output.target = samples;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    atomic_store(&output.first_sample_frame, UINT32_MAX);
    output.source = pcm;
    output.staging_bytes = (samples < OUTPUT_STAGING_SAMPLES ? samples : OUTPUT_STAGING_SAMPLES) * sizeof(int16_t);
#else
    size_t capacity = samples > FRAMES * DESCRIPTORS ? samples : FRAMES * DESCRIPTORS;
    output.staging_bytes = capacity * OUTPUT_DMA_FRAME_BYTES;
#endif
    // Internal RAM keeps bounded ISR refills independent of PSRAM cache access.
    output.staging = heap_caps_calloc(1, output.staging_bytes, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    if (!output.staging) {
        snprintf(output_start_error, sizeof(output_start_error),
                 "Playback staging allocation failed: need %zu, largest %zu",
                 output.staging_bytes,
                 heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT));
        stop_output(NULL);
        return false;
    }
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    stage_output();
#else
    pcm_output_stereo(pcm, output.staging, samples);
#endif
    i2s_chan_config_t channel = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    channel.dma_desc_num = DESCRIPTORS;
    channel.dma_frame_num = FRAMES;
    channel.auto_clear_before_cb = true; // A faulted callback leaves completed DMA silent.
    i2s_std_config_t config = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(AUDIO_SAMPLE_RATE),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(OUTPUT_DATA_WIDTH, I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {.mclk = I2S_GPIO_UNUSED, .bclk = AUDIO_OUTPUT_BCLK,
                     .ws = AUDIO_OUTPUT_WS, .dout = AUDIO_OUTPUT_DIN, .din = I2S_GPIO_UNUSED},
    };
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    // Use 32-bit Philips slots for 512 kHz BCLK in both DMA formats.
    _Static_assert(AUDIO_OUTPUT_SLOT_BITS == 32, "C5 output requires 32-bit slots");
    config.slot_cfg.slot_bit_width = I2S_SLOT_BIT_WIDTH_32BIT;
    config.slot_cfg.ws_width = AUDIO_OUTPUT_SLOT_BITS;
#endif
    const char *step = "channel creation";
    int error = i2s_new_channel(&channel, &output.channel, NULL);
    if (error != ESP_OK) goto fail;
    step = "I2S configuration";
    error = i2s_channel_init_std_mode(output.channel, &config);
    if (error != ESP_OK) goto fail;
    i2s_event_callbacks_t callbacks = {.on_sent = sent};
    step = "callback registration";
    error = i2s_channel_register_event_callback(output.channel, &callbacks, NULL);
    if (error != ESP_OK) goto fail;
#if AUDIO_OUTPUT_ENABLE_GPIO < 0
    size_t bytes = FRAMES * DESCRIPTORS * OUTPUT_DMA_FRAME_BYTES;
    size_t loaded = 0;
    step = "DMA preload";
    error = i2s_channel_preload_data(output.channel, output.staging, bytes, &loaded);
    if (error != ESP_OK) goto fail;
    if (loaded != bytes) {
        step = "short DMA preload";
        error = ESP_ERR_INVALID_SIZE;
        goto fail;
    }
    atomic_store(&output.loaded, samples < FRAMES * DESCRIPTORS ? samples : FRAMES * DESCRIPTORS);
#endif
    atomic_store(&output.last_callback_us, (uint32_t)esp_timer_get_time());
    step = "channel enable";
    error = i2s_channel_enable(output.channel);
    if (error != ESP_OK) goto fail;
    output.enabled = true;
    return true;
fail:
    stop_output(NULL);
    return output_start_failed(step, error);
}
static void poll_output(void *context, node_audio_progress *progress)
{
    (void)context;
    uint32_t last_us = atomic_load(&output.last_callback_us);
    uint32_t frames = atomic_load(&output.frames);
    uint32_t underflows = atomic_load(&output.underflows);
    if (output.enabled && !underflows && output_callback_late(frames, last_us) &&
        last_us == atomic_load(&output.last_callback_us)) {
        atomic_store(&output.underflows, 1);
        underflows = 1;
    }
    bool failed = underflows != 0;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
#ifndef CONFIG_LORALAB_C5_USB_POWER_ONLY
    failed = failed || !usb_serial_jtag_is_connected();
#endif
    if (output.enabled && !failed) stage_output();
    // The new TX channel starts with zeroed DMA. Allow two silent descriptors
    // to finish before enabling the amplifier. Queued silence also covers its
    // settling time before the callback can deliver the first PCM sample.
    if (output.enabled && !failed && frames >= AMP_CLOCK_SETTLE_FRAMES &&
        !atomic_load(&output.amplifier_enabled)) {
        failed = gpio_set_level(AUDIO_OUTPUT_ENABLE_GPIO, AUDIO_OUTPUT_ENABLE_ACTIVE_LEVEL) != ESP_OK;
        atomic_store(&output.amplifier_enabled, !failed);
    }
#endif
    uint32_t first = atomic_load(&output.first_sample_frame);
    uint32_t transmitted = frames >= first ? frames - first : 0;
    uint32_t samples = transmitted < output.target ? transmitted : output.target;
    bool done = samples == output.target;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    // Drain one silent descriptor before muting, beyond the last PCM DMA EOF.
    done = transmitted >= output.target + FRAMES;
#endif
    *progress = (node_audio_progress){.samples = samples,
        .dma_frames = frames, .underflows = underflows, .done = done, .failed = failed};
}
static struct {
    i2s_chan_handle_t channel;
    bool enabled;
    uint8_t *pcm;
#ifdef CONFIG_LORALAB_MIC_SD_PULLUP_DIAGNOSTIC
    bool sd_pullup_enabled;
#endif
    uint32_t target, discarded;
    int64_t last_activity;
#ifdef CONFIG_LORALAB_C5_RX_TASK_DIAGNOSTIC
    bool read_failed;
#endif
    atomic_uint samples, frames, overflows, raw_left_nonzero, raw_right_nonzero, raw_left_or, raw_right_or;
    atomic_bool done;
} input;
static bool selected_capture;
#define INPUT_FRAME_BYTES (2 * sizeof(uint32_t))
#define INPUT_IDLE_TIMEOUT_US (3U * FRAMES * 1000000U / AUDIO_SAMPLE_RATE)

static void consume_input(const uint8_t *slots, uint32_t frames)
{
    atomic_fetch_add(&input.frames, frames);
    uint32_t samples = atomic_load(&input.samples);
    for (uint32_t i = 0; i < frames; i++) {
        if (input.discarded < AUDIO_WARMUP_SAMPLES) { input.discarded++; continue; }
        if (samples == input.target) break;
        uint32_t word;
        memcpy(&word, slots + i * INPUT_FRAME_BYTES, sizeof(word));
        uint32_t right;
        memcpy(&right, slots + i * INPUT_FRAME_BYTES + sizeof(word), sizeof(right));
        atomic_fetch_add(&input.raw_left_nonzero, word != 0);
        atomic_fetch_add(&input.raw_right_nonzero, right != 0);
        atomic_fetch_or(&input.raw_left_or, word);
        atomic_fetch_or(&input.raw_right_or, right);
        uint16_t value = (uint16_t)pcm_input_sample(word);
        input.pcm[samples * 2] = value & 255;
        input.pcm[samples * 2 + 1] = value >> 8;
        samples++;
    }
    atomic_store(&input.samples, samples);
    if (samples == input.target) atomic_store(&input.done, true);
}
#ifdef CONFIG_LORALAB_C5_RX_TASK_DIAGNOSTIC
static bool receive_overflow(i2s_chan_handle_t channel, i2s_event_data_t *event, void *context)
{
    (void)channel; (void)event; (void)context;
    if (!atomic_load(&input.done)) atomic_fetch_add(&input.overflows, 1);
    return false;
}

static void poll_input_reader(void)
{
    uint8_t slots[FRAMES * INPUT_FRAME_BYTES];
    // The IDF queue holds one fewer completed descriptor than the DMA ring.
    // Zero wait allows capture to share the serialized USB control task.
    for (unsigned i = 0; i < DESCRIPTORS - 1 && input.enabled && !input.read_failed &&
         !atomic_load(&input.done) && !atomic_load(&input.overflows); ++i) {
        size_t bytes = 0;
        esp_err_t error = i2s_channel_read(input.channel, slots, sizeof(slots), &bytes, 0);
        int64_t time = esp_timer_get_time();
        if (error == ESP_ERR_TIMEOUT && !bytes) {
            if (time - input.last_activity > INPUT_IDLE_TIMEOUT_US)
                atomic_fetch_add(&input.overflows, 1);
            return;
        }
        if (error != ESP_OK || bytes != sizeof(slots)) {
            input.read_failed = true;
            return;
        }
        if (atomic_load(&input.overflows)) return;
        input.last_activity = time;
        consume_input(slots, FRAMES);
    }
}
#else
static bool received(i2s_chan_handle_t channel, i2s_event_data_t *event, void *context)
{
    (void)channel; (void)context;
    int64_t time = esp_timer_get_time();
    if (input.last_activity && time - input.last_activity > INPUT_IDLE_TIMEOUT_US)
        atomic_fetch_add(&input.overflows, 1);
    input.last_activity = time;
    consume_input(event->dma_buf, event->size / INPUT_FRAME_BYTES);
    return false;
}
#endif
static void stop_input(void)
{
    if (input.enabled) ESP_ERROR_CHECK(i2s_channel_disable(input.channel));
    input.enabled = false;
    if (input.channel) ESP_ERROR_CHECK(i2s_del_channel(input.channel));
    input.channel = NULL;
#ifdef CONFIG_LORALAB_MIC_SD_PULLUP_DIAGNOSTIC
    if (input.sd_pullup_enabled) ESP_ERROR_CHECK(gpio_pullup_dis(AUDIO_INPUT_SD));
    input.sd_pullup_enabled = false;
#endif
    input.pcm = NULL;
#ifdef CONFIG_LORALAB_MIC_PIN_DIAGNOSTIC
    gpio_ll_input_disable(&GPIO, AUDIO_INPUT_BCLK);
    gpio_ll_input_disable(&GPIO, AUDIO_INPUT_WS);
#endif
}
#ifdef CONFIG_LORALAB_MIC_PIN_DIAGNOSTIC
static struct { uint32_t reads, sck, ws, sd, sd_low; int last[3]; } pins;
// Burst-sample the pads; aliasing is fine, any transition proves activity.
static void sample_pins(void)
{
    for (unsigned i = 0; i < 2000; i++) {
        int level[3] = {gpio_get_level(AUDIO_INPUT_BCLK), gpio_get_level(AUDIO_INPUT_WS),
                        gpio_get_level(AUDIO_INPUT_SD)};
        if (pins.reads) {
            pins.sck += level[0] != pins.last[0];
            pins.ws += level[1] != pins.last[1];
            pins.sd += level[2] != pins.last[2];
        }
        pins.sd_low += !level[2];
        pins.reads++;
        for (unsigned j = 0; j < 3; j++) pins.last[j] = level[j];
    }
}
#endif
static bool start_input(uint8_t *pcm, uint32_t samples)
{
    if (input.channel || !samples || samples > AUDIO_MAX_SAMPLES) return false;
    memset(&input, 0, sizeof(input));
    input.target = samples;
    input.pcm = pcm;
#if defined(CONFIG_LORALAB_BOARD_HOMAR_C5) && CONFIG_LORALAB_BOARD_HOMAR_C5
    // The I2S input route enables input but does not clear a prior output enable.
    // Release the microphone data pad before attaching its peripheral input.
    gpio_config_t data_input = {
        .pin_bit_mask = 1ULL << AUDIO_INPUT_SD,
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    if (gpio_config(&data_input) != ESP_OK) goto fail;
#endif
    i2s_chan_config_t channel = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_1, I2S_ROLE_MASTER);
    channel.dma_desc_num = DESCRIPTORS;
    channel.dma_frame_num = FRAMES;
    i2s_std_config_t config = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(AUDIO_SAMPLE_RATE),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {.mclk = I2S_GPIO_UNUSED, .bclk = AUDIO_INPUT_BCLK,
                     .ws = AUDIO_INPUT_WS, .dout = I2S_GPIO_UNUSED, .din = AUDIO_INPUT_SD},
    };
    if (i2s_new_channel(&channel, NULL, &input.channel) != ESP_OK ||
        i2s_channel_init_std_mode(input.channel, &config) != ESP_OK) goto fail;
#ifdef CONFIG_LORALAB_MIC_SD_PULLUP_DIAGNOSTIC
    // Apply after I2S initialization, before clocks start.
    if (gpio_pullup_en(AUDIO_INPUT_SD) != ESP_OK) goto fail;
    input.sd_pullup_enabled = true;
#endif
#ifdef CONFIG_LORALAB_C5_RX_TASK_DIAGNOSTIC
    i2s_event_callbacks_t callbacks = {.on_recv_q_ovf = receive_overflow};
    input.last_activity = esp_timer_get_time();
#else
    i2s_event_callbacks_t callbacks = {.on_recv = received};
#endif
    if (i2s_channel_register_event_callback(input.channel, &callbacks, NULL) != ESP_OK ||
        i2s_channel_enable(input.channel) != ESP_OK) goto fail;
    input.enabled = true;
#ifdef CONFIG_LORALAB_MIC_PIN_DIAGNOSTIC
    memset(&pins, 0, sizeof(pins));
    if (gpio_input_enable(AUDIO_INPUT_BCLK) != ESP_OK || gpio_input_enable(AUDIO_INPUT_WS) != ESP_OK) goto fail;
#endif
    return true;
fail:
    stop_input();
    return false;
}
static bool start(void *context, uint8_t *pcm, uint32_t samples, bool capture)
{
    selected_capture = capture;
    return capture ? start_input(pcm, samples) : start_output(context, pcm, samples);
}
static void stop(void *context)
{
    if (selected_capture) stop_input(); else stop_output(context);
}
static void poll(void *context, node_audio_progress *progress)
{
    if (!selected_capture) { poll_output(context, progress); return; }
#ifdef CONFIG_LORALAB_C5_RX_TASK_DIAGNOSTIC
    poll_input_reader();
#endif
    *progress = (node_audio_progress){.samples = atomic_load(&input.samples),
        .dma_frames = atomic_load(&input.frames), .underflows = atomic_load(&input.overflows),
        .done = atomic_load(&input.done),
        .raw_left_nonzero = atomic_load(&input.raw_left_nonzero),
        .raw_right_nonzero = atomic_load(&input.raw_right_nonzero),
        .raw_left_or = atomic_load(&input.raw_left_or),
        .raw_right_or = atomic_load(&input.raw_right_or)};
#ifdef CONFIG_LORALAB_MIC_PIN_DIAGNOSTIC
    if (input.enabled && !progress->done) sample_pins();
    progress->pin_reads = pins.reads;
    progress->sck_transitions = pins.sck;
    progress->ws_transitions = pins.ws;
    progress->sd_transitions = pins.sd;
    progress->sd_low_reads = pins.sd_low;
#endif
    progress->failed = progress->underflows != 0;
#ifdef CONFIG_LORALAB_C5_RX_TASK_DIAGNOSTIC
    progress->failed = progress->failed || input.read_failed;
#endif
}
static void memory_buffers(void *context, node_memory_inventory *out)
{
    (void)context;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    node_memory_add(out, "audio_playback_mono", output.staging, output.staging_bytes);
#else
    node_memory_add(out, "audio_playback_stereo", output.staging, output.staging_bytes);
#endif
    // I2S provider's private DMA rings/handles remain outside the known requested set.
}
node_audio_port esp32_audio_port(void)
{
    bool playback = CONFIG_LORALAB_AUDIO_PLAYBACK;
#if AUDIO_OUTPUT_ENABLE_GPIO >= 0
    gpio_config_t shutdown = {
        .pin_bit_mask = 1ULL << AUDIO_OUTPUT_ENABLE_GPIO,
        .mode = GPIO_MODE_OUTPUT,
        .pull_down_en = GPIO_PULLDOWN_ENABLE,
    };
    // Set the output latch before driving the pin. The carrier has a 1 kΩ
    // pulldown to hold SD/MODE low during reset.
    bool shutdown_ready =
        gpio_set_level(AUDIO_OUTPUT_ENABLE_GPIO, !AUDIO_OUTPUT_ENABLE_ACTIVE_LEVEL) == ESP_OK &&
        gpio_config(&shutdown) == ESP_OK;
    playback = playback && shutdown_ready;
#endif
    return (node_audio_port){.playback = playback,
        .capture = CONFIG_LORALAB_AUDIO_CAPTURE, .start = start, .poll = poll, .stop = stop,
        .memory_buffers = memory_buffers, .playback_start_error = playback_start_error};
}
