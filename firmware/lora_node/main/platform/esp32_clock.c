#include "platform/esp32_clock.h"

#include "driver/gpio.h"
#include "driver/rmt_tx.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "soc/soc_caps.h"

typedef struct {
    clock_control control;
    esp32_clock_owner owned;
    void *owner_context;
    clock_capture *input;
    gpio_num_t input_gpio, source_gpio;
    bool input_touched, isr_service, isr_handler;
    bool source_touched, source_enabled;
    rmt_channel_handle_t source;
    rmt_encoder_handle_t encoder;
    portMUX_TYPE input_lock;
} esp32_clock;

static esp32_clock clock = {.input_lock = portMUX_INITIALIZER_UNLOCKED};

// An independent hardware peripheral drives each period. These symbols are
// static for the entire asynchronous transaction. Rising edges are 100 ms apart.
static const rmt_symbol_word_t pulse[] = {
    {.level0 = 1, .duration0 = 10000, .level1 = 0, .duration1 = 30000},
    {.level0 = 0, .duration0 = 30000, .level1 = 0, .duration1 = 30000},
};
enum { SOURCE_RESOLUTION_HZ = 1000000 };

static int64_t now_us(void *context)
{
    (void)context;
    return esp_timer_get_time();
}

static bool owned(void *context, const clock_control_scope *scope)
{
    esp32_clock *c = context;
    return c->owned(c->owner_context, scope);
}

static void lock_input(void *context)
{
    esp32_clock *c = context;
    portENTER_CRITICAL(&c->input_lock);
}

static void unlock_input(void *context)
{
    esp32_clock *c = context;
    portEXIT_CRITICAL(&c->input_lock);
}

static void rising_edge(void *context)
{
    esp32_clock *c = context;
    // Sample at ISR entry, before spinlock contention. This is the same local
    // monotonic clock as control and RF. ISR latency requires measured bounds.
    int64_t edge_us = esp_timer_get_time();
    portENTER_CRITICAL_ISR(&c->input_lock);
    if (c->input)
        clock_capture_record(c->input, edge_us);
    portEXIT_CRITICAL_ISR(&c->input_lock);
}

static bool start_input(void *context, clock_capture *capture)
{
    esp32_clock *c = context;
    if (c->input_touched)
        return false;
    const gpio_config_t input = {
        .pin_bit_mask = 1ULL << c->input_gpio,
        .mode = GPIO_MODE_INPUT,
        .pull_down_en = GPIO_PULLDOWN_ENABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    c->input_touched = true;
    if (gpio_config(&input) != ESP_OK || gpio_install_isr_service(0) != ESP_OK)
        return false;
    c->isr_service = true;
    if (gpio_isr_handler_add(c->input_gpio, rising_edge, c) != ESP_OK)
        return false;
    c->isr_handler = true;
    lock_input(c);
    c->input = capture;
    unlock_input(c);
    return gpio_set_intr_type(c->input_gpio, GPIO_INTR_POSEDGE) == ESP_OK;
}

static bool release_gpio(gpio_num_t pin)
{
    const gpio_config_t disabled = {
        .pin_bit_mask = 1ULL << pin, .mode = GPIO_MODE_DISABLE, .intr_type = GPIO_INTR_DISABLE,
    };
    return gpio_config(&disabled) == ESP_OK;
}

static bool stop_input(void *context)
{
    esp32_clock *c = context;
    // Wait for any writer already inside the critical section. A late ISR
    // can still enter it until removal, but cannot write through a null input.
    lock_input(c);
    c->input = NULL;
    unlock_input(c);
    if (c->isr_handler) {
        if (gpio_intr_disable(c->input_gpio) != ESP_OK ||
            gpio_isr_handler_remove(c->input_gpio) != ESP_OK)
            return false;
        c->isr_handler = false;
    }
    if (c->isr_service) {
        if (gpio_uninstall_isr_service() != ESP_OK)
            return false;
        c->isr_service = false;
    }
    if (c->input_touched && !release_gpio(c->input_gpio))
        return false;
    c->input_touched = false;
    return true;
}

static bool start_source(void *context, uint32_t count, uint32_t interval_us)
{
    esp32_clock *c = context;
    if (c->source_touched || interval_us != CLOCK_CAPTURE_INTERVAL_US ||
        (count != CLOCK_CAPTURE_BURST && count != 0))
        return false;

    const rmt_tx_channel_config_t channel = {
        .gpio_num = c->source_gpio,
        .clk_src = RMT_CLK_SRC_XTAL, // The S3 40 MHz crystal divides exactly to 1 MHz.
        .resolution_hz = SOURCE_RESOLUTION_HZ,
        .mem_block_symbols = SOC_RMT_MEM_WORDS_PER_CHANNEL,
        .trans_queue_depth = 1,
    };
    const rmt_copy_encoder_config_t copy = {};
    const rmt_transmit_config_t tx = {
        .loop_count = count ? (int)count : -1,
        .flags.queue_nonblocking = true,
    };
    c->source_touched = true;
    if (rmt_new_tx_channel(&channel, &c->source) != ESP_OK ||
        rmt_new_copy_encoder(&copy, &c->encoder) != ESP_OK ||
        rmt_enable(c->source) != ESP_OK)
        return false;
    c->source_enabled = true;
    return rmt_transmit(c->source, c->encoder, pulse, sizeof(pulse), &tx) == ESP_OK;
}

static bool stop_source(void *context)
{
    esp32_clock *c = context;
    if (c->source_enabled) {
        if (rmt_disable(c->source) != ESP_OK)
            return false;
        c->source_enabled = false;
    }
    if (c->source) {
        if (rmt_del_channel(c->source) != ESP_OK)
            return false;
        c->source = NULL;
    }
    if (c->encoder) {
        if (rmt_del_encoder(c->encoder) != ESP_OK)
            return false;
        c->encoder = NULL;
    }
    if (c->source_touched && !release_gpio(c->source_gpio))
        return false;
    c->source_touched = false;
    return true;
}

clock_control *esp32_clock_init(int input_gpio, int source_gpio, uint32_t tolerance_us,
                               esp32_clock_owner authorize, void *owner_context)
{
    if (!authorize || clock.owned || input_gpio < 0 || source_gpio < 0 ||
        input_gpio >= GPIO_NUM_MAX || source_gpio >= GPIO_NUM_MAX || input_gpio == source_gpio ||
        !GPIO_IS_VALID_GPIO(input_gpio) || !GPIO_IS_VALID_OUTPUT_GPIO(source_gpio) ||
        !tolerance_us || tolerance_us >= CLOCK_CAPTURE_INTERVAL_US / 2)
        return NULL;
    clock.input_gpio = input_gpio;
    clock.source_gpio = source_gpio;
    clock.owned = authorize;
    clock.owner_context = owner_context;
    clock_control_init(&clock.control, (clock_control_port){
        .context = &clock, .now_us = now_us, .owned = owned,
        .start_input = start_input, .stop_input = stop_input,
        .lock_input = lock_input, .unlock_input = unlock_input,
        .start_source = start_source, .stop_source = stop_source,
        .tolerance_us = tolerance_us, .method = CLOCK_EDGE_ISR_TIMESTAMP,
    });
    return &clock.control;
}
