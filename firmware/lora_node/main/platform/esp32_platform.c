#include <inttypes.h>
#include <stdatomic.h>
#include "esp_memory_utils.h"
#include <stdint.h>
#include <stdio.h>

#include "esp_app_desc.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_mac.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "nvs.h"
#include "nvs_flash.h"
#include "psa/crypto.h"

#include "audio/esp32_audio.h"
#include "radio/esp32_radio.h"
#include "generated/contract_schema.h"
#include "platform/esp32_platform.h"
#include "source/esp32_source.h"
#include "platform/esp32_ptt.h"
#include "platform/esp32_display.h"

#ifdef LORALAB_CLOCK_PRESET_SHA256
#include "generated/time02_clock_profile.h"
#include "platform/esp32_clock.h"

static clock_control *configure_clock(esp32_clock_owner owned, void *context)
{
    return esp32_clock_init(LORALAB_CLOCK_INPUT_GPIO, LORALAB_CLOCK_SOURCE_GPIO,
                            LORALAB_CLOCK_TOLERANCE_US, owned, context);
}
#endif

// Metadata is borrowed by the control engine for the firmware lifetime.
static char device_id[17], boot_id[32], reset_cause[32], elf_sha256[65];

static atomic_uint allocation_failures;

static void allocation_failed(size_t bytes, uint32_t caps, const char *function)
{
    (void)bytes;
    (void)caps;
    (void)function;
    atomic_fetch_add_explicit(&allocation_failures, 1, memory_order_relaxed);
}

static int64_t uptime(void *context)
{
    (void)context;
    return esp_timer_get_time();
}

static bool hash(void *context, const void *bytes, size_t length, uint8_t out[32])
{
    (void)context;
    size_t written = 0;
    return psa_hash_compute(PSA_ALG_SHA_256, bytes, length, out, 32, &written) == PSA_SUCCESS &&
           written == 32;
}

#ifdef CONFIG_LORALAB_WALKIE
// The paired key stays in its own namespace; identity keys are never touched.
static bool walkie_load(void *context, uint8_t key[16], char pair_id[17])
{
    (void)context;
    nvs_handle_t storage;
    if (nvs_open("walkie", NVS_READONLY, &storage) != ESP_OK) return false;
    size_t key_bytes = 16, pair_bytes = 17;
    bool ok = nvs_get_blob(storage, "key", key, &key_bytes) == ESP_OK && key_bytes == 16 &&
        nvs_get_str(storage, "pair", pair_id, &pair_bytes) == ESP_OK && pair_bytes == 17;
    nvs_close(storage);
    return ok;
}

static bool walkie_store(void *context, const uint8_t key[16], const char *pair_id)
{
    (void)context;
    nvs_handle_t storage;
    if (nvs_open("walkie", NVS_READWRITE, &storage) != ESP_OK) return false;
    bool ok = nvs_set_blob(storage, "key", key, 16) == ESP_OK &&
        nvs_set_str(storage, "pair", pair_id) == ESP_OK && nvs_commit(storage) == ESP_OK;
    nvs_close(storage);
    return ok;
}

static bool walkie_clear(void *context)
{
    (void)context;
    nvs_handle_t storage;
    if (nvs_open("walkie", NVS_READWRITE, &storage) != ESP_OK) return false;
    esp_err_t key = nvs_erase_key(storage, "key"), pair = nvs_erase_key(storage, "pair");
    bool ok = (key == ESP_OK || key == ESP_ERR_NVS_NOT_FOUND) &&
        (pair == ESP_OK || pair == ESP_ERR_NVS_NOT_FOUND) && nvs_commit(storage) == ESP_OK;
    nvs_close(storage);
    return ok;
}
#endif

static void random_bytes(void *context, void *bytes, size_t length)
{
    (void)context;
    esp_fill_random(bytes, length);
}

static node_memory_region memory_region(void *context, const void *pointer)
{
    (void)context;
    if (esp_ptr_external_ram(pointer)) return MEMORY_PSRAM;
    if (esp_ptr_internal(pointer)) return MEMORY_INTERNAL;
    return MEMORY_UNKNOWN;
}

static void *allocate(void *context, size_t bytes)
{
    (void)context;
    return heap_caps_malloc(bytes, MALLOC_CAP_8BIT);
}

static void deallocate(void *context, void *buffer)
{
    (void)context;
    heap_caps_free(buffer);
}

static node_heap heap(uint32_t caps)
{
    return (node_heap){
        .present = heap_caps_get_total_size(caps) != 0,
        .free_bytes = heap_caps_get_free_size(caps),
        .minimum_free_bytes = heap_caps_get_minimum_free_size(caps),
        .largest_free_bytes = heap_caps_get_largest_free_block(caps),
    };
}

static void memory(void *context, node_heap *internal, node_heap *psram, uint32_t *failures)
{
    (void)context;
    *internal = heap(MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    *psram = heap(MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    *failures = atomic_load_explicit(&allocation_failures, memory_order_relaxed);
}

void esp32_platform_init(node_platform *platform)
{
    ESP_ERROR_CHECK(psa_crypto_init() == PSA_SUCCESS ? ESP_OK : ESP_FAIL);
    ESP_ERROR_CHECK(heap_caps_register_failed_alloc_callback(allocation_failed));
    ESP_ERROR_CHECK(nvs_flash_init()); // Never erase identity automatically.

    uint8_t mac[6];
    ESP_ERROR_CHECK(esp_efuse_mac_get_default(mac));

    snprintf(device_id, sizeof(device_id), "esp-%02x%02x%02x%02x%02x%02x", mac[0], mac[1], mac[2],
             mac[3], mac[4], mac[5]);

    nvs_handle_t storage;
    ESP_ERROR_CHECK(nvs_open("lora_diag", NVS_READWRITE, &storage));
    uint32_t boot_count = 0;
    esp_err_t err = nvs_get_u32(storage, "boot_count", &boot_count);
    ESP_ERROR_CHECK(err == ESP_ERR_NVS_NOT_FOUND ? ESP_OK : err);
    ESP_ERROR_CHECK(boot_count == UINT32_MAX ? ESP_ERR_INVALID_STATE : ESP_OK);
    ESP_ERROR_CHECK(nvs_set_u32(storage, "boot_count", ++boot_count));
    ESP_ERROR_CHECK(nvs_commit(storage));
    nvs_close(storage);

    snprintf(boot_id, sizeof(boot_id), "%s:%" PRIu32, device_id, boot_count);
    snprintf(reset_cause, sizeof(reset_cause), "esp_reset_reason_%d", esp_reset_reason());
    esp_app_get_elf_sha256(elf_sha256, sizeof(elf_sha256));
    const esp_app_desc_t *app = esp_app_get_description();
    *platform = (node_platform){
        .audio = esp32_audio_port(),
        .radio = esp32_radio_init(),
        .cpu_frequency_mhz = CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ,
#ifdef CONFIG_LORALAB_LAB_FAULTS
        .lab_faults = true,
#endif
#ifdef CONFIG_LORALAB_CODEC2
        .codec2_mode = 3200,
#endif
#ifdef CONFIG_MBEDTLS_HARDWARE_AES
        .hardware_aes = true,
#endif
#ifdef CONFIG_PM_ENABLE
        .dynamic_frequency = true,
#endif
        .now_us = uptime,
        .sha256 = hash,
        .random_bytes = random_bytes,
        .allocate = allocate,
        .deallocate = deallocate,
        .memory = memory,
        .memory_region = memory_region,
        .source_worker = esp32_source_port(),
        .device_id = device_id,
        .boot_id = boot_id,
        .firmware_version = app->version,
        .firmware_build_id = elf_sha256,
        .idf_version = app->idf_ver,
        .board_manifest_hash = BOARD_PROFILE_SHA256,
        .schema_sha256 = CONTRACT_SCHEMA_SHA256,
        .reset_cause = reset_cause,
#ifdef CONFIG_LORALAB_WALKIE
        .walkie_store = {walkie_load, walkie_store, walkie_clear},
#endif
    };
    esp32_ptt_init(platform);
    platform->display = esp32_display_init();
}


bool esp32_platform_install_clock(node_control *node)
{
#ifdef LORALAB_CLOCK_PRESET_SHA256
    const node_clock_provider provider = {
        .controller = configure_clock,
        .clock_sha256 = TIME02_CLOCK_SCHEMA_SHA256,
        .bootstrap_sha256 = TIME02_CLOCK_BOOTSTRAP_SCHEMA_SHA256,
        .describe_sha256 = TIME02_CLOCK_DESCRIBE_SCHEMA_SHA256,
        .preset_sha256 = LORALAB_CLOCK_PRESET_SHA256,
        .input_gpio = LORALAB_CLOCK_INPUT_GPIO,
        .source_gpio = LORALAB_CLOCK_SOURCE_GPIO,
        .tolerance_us = LORALAB_CLOCK_TOLERANCE_US,
    };
    return node_control_install_clock(node, &provider);
#else
    (void)node;
    return true;
#endif
}
