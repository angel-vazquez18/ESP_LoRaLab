#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "audio/audio_port.h"
#include "timing/clock_control.h"
#include "display/node_view.h"
#include "radio/node_radio.h"
#include "memory/observations.h"
#include "source/worker.h"

#define NODE_RECORD_BYTES 4096
#define NODE_REPLY_SLOTS 4
#define NODE_EVENT_SLOTS 8
#define NODE_CACHE_SLOTS 16
#define NODE_PROBE_BYTES 65536
#define NODE_OPERATION_US 30000000LL

enum { NODE_CLOCK_MAX_CAPTURE_US = 125000000, NODE_CLOCK_PEER_TTL_US = 500000 };

typedef struct {
    clock_control *(*controller)(bool (*owned)(void *, const clock_control_scope *), void *);
    const char *clock_sha256, *bootstrap_sha256, *preset_sha256, *describe_sha256;
    unsigned input_gpio, source_gpio, tolerance_us;
} node_clock_provider;

// Persistent paired walkie key; never logged, reported or returned to the host.
typedef struct {
    bool (*load)(void *, uint8_t key[16], char pair_id[17]);
    bool (*store)(void *, const uint8_t key[16], const char *pair_id);
    bool (*clear)(void *);
} node_walkie_store;

typedef struct {
    void *context;
    int64_t (*now_us)(void *);
    bool (*sha256)(void *, const void *, size_t, uint8_t[32]);
    void (*random_bytes)(void *, void *, size_t);
    void *(*allocate)(void *, size_t);
    void (*deallocate)(void *, void *);
    void (*memory)(void *, node_heap *, node_heap *, uint32_t *);
    const char *device_id, *boot_id, *firmware_version, *firmware_build_id;
    const char *idf_version, *board_manifest_hash, *schema_sha256, *reset_cause;
    node_audio_port audio;
    node_radio *radio;
    uint32_t cpu_frequency_mhz;
    bool hardware_aes, dynamic_frequency;
    unsigned codec2_mode;
    bool (*ptt_pressed)(void *); // NULL leaves the physical input disabled.
    node_display_port display;
    node_memory_region (*memory_region)(void *, const void *);
    encoded_worker_port source_worker;
    bool lab_faults; // Explicit laboratory image; default off.
    node_walkie_store walkie_store; // NULL load leaves standalone walkie disabled.
} node_platform;

typedef struct node_control node_control;
node_control *node_control_create(const node_platform *platform);
// Startup-only. An unconfigured node omits the production clock capability.
bool node_control_install_clock(node_control *, const node_clock_provider *);
// Private serialized supervisor API. All inputs are independent of serial command arguments.
// The port's owned callback verifies the current paired capture/configuration identity and lease.
// The caller owns the initialized controller through successful unbind (including ISR fencing).
typedef bool (*node_clock_peer_receipt)(void *, const clock_control_scope *, clock_arm_receipt *);
bool node_control_prepare_clock(node_control *, clock_control *, const clock_control_scope *,
                                node_clock_peer_receipt, void *peer_context);
bool node_control_unbind_clock(node_control *);
void node_control_destroy(node_control *node);
void node_control_feed(node_control *node, const uint8_t *bytes, size_t length);
void node_control_tick(node_control *node);
void node_control_link(node_control *node, bool connected);
// Returns one whole record including LF. Callers serialize all physical writes.
size_t node_control_output(node_control *node, char *destination, size_t capacity);
