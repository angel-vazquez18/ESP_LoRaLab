#pragma once

#include "timing/clock_capture.h"

// Private task-side types. No wire schema or pin assignment is implied.
typedef struct {
    uint8_t bytes[16];
} clock_identifier;

typedef enum { CLOCK_ROLE_A, CLOCK_ROLE_B } clock_role;

typedef struct {
    char device_id[17], boot_id[32];
    clock_identifier capture_id;
} clock_endpoint;

typedef struct {
    clock_identifier owner_id, run_id, calibration_id;
    clock_role role;
    uint32_t config_revision;
    uint8_t configuration_sha256[32]; // Shared fingerprint of the paired capture/run configuration.
    int64_t deadline_local_us;        // Last permitted local tick of this bounded acquisition.
    uint64_t session_id; // Zero for standalone calibration; otherwise host-bound RF session.
    clock_endpoint a, b;
} clock_control_scope;

typedef struct {
    clock_control_scope scope;
    uint32_t count, interval_us;
} clock_arm_receipt;

// Exact whole + fraction/denominator (floor convention for a negative offset).
// The node stores these coefficients; raw local timestamps are never rewritten.
typedef struct {
    int64_t whole;
    uint64_t fraction, denominator;
} clock_coefficient;

typedef struct {
    char reference_device_id[17], reference_boot_id[32];
    clock_coefficient scale, offset_us;
    // Host-supplied upper bound throughout the declared local validity interval.
    uint32_t pulse_index, uncertainty_us;
    int64_t update_local_us, valid_until_local_us;
    uint8_t bounds_evidence_sha256[32];
} clock_mapping;

typedef enum {
    CLOCK_EDGE_FIXTURE = 1,
    CLOCK_EDGE_ISR_TIMESTAMP,
    CLOCK_EDGE_HARDWARE_LATCH
} clock_capture_method;

typedef struct {
    clock_control_scope scope;
    clock_capture_edge edge;
    clock_capture_method method;
} clock_control_sample;

typedef struct {
    void *context;
    int64_t (*now_us)(void *);
    // Trusted controller checks current lease, run, role, boot and config.
    bool (*owned)(void *, const clock_control_scope *);
    // After any attempted start, stop and lock remain safe until stop confirms fencing.
    bool (*start_input)(void *, clock_capture *);
    bool (*stop_input)(void *); // Success fences all ISR writes before return.
    void (*lock_input)(void *); // Exclude and synchronize with the edge ISR.
    void (*unlock_input)(void *);
    bool (*start_source)(void *, uint32_t count, uint32_t interval_us);
    bool (*stop_source)(void *);
    uint32_t tolerance_us;
    clock_capture_method method;
} clock_control_port;

typedef enum {
    CLOCK_UNARMED,
    CLOCK_ARMED,
    CLOCK_MAPPED,
    CLOCK_EXPIRED,
    CLOCK_INPUT_INVALID,
    CLOCK_MAPPING_INVALID,
    CLOCK_OWNER_LOST,
    CLOCK_STOPPED,
    CLOCK_PLATFORM_ERROR
} clock_control_state;

typedef struct {
    int64_t effective_local_us;
    uint32_t pulse_index;
    uint32_t previous_pulse_index; // UINT32_MAX for the first install in the capture.
} clock_mapping_activation;

typedef struct {
    clock_control_state state;
    bool cleanup_pending, input_bound, source_bound, owner_retired;
    clock_capture_report capture;
    uint32_t unread;
    // Present only in CLOCK_MAPPED. This is the serialized install tick, not a reply tick.
    clock_mapping_activation mapping_activation;
} clock_control_report;

typedef struct {
    clock_control_port port;
    clock_capture capture;
    clock_arm_receipt arm;
    clock_control_state state;
    bool input_bound, source_bound, cleanup_pending, owner_retired;
    int64_t last_poll_us;
    clock_capture_edge history[CLOCK_CAPTURE_BURST];
    uint32_t emitted;
    bool had_mapping;
    clock_mapping mapping;
    clock_mapping_activation mapping_activation;
} clock_control;

// One serialized owning task; the registered input ISR only calls clock_capture_record().
void clock_control_init(clock_control *, clock_control_port);
bool clock_control_arm(clock_control *, const clock_control_scope *, uint32_t count,
                       uint32_t interval_us);
bool clock_control_armed(clock_control *, const clock_control_scope *, clock_arm_receipt *);
// The coordinator must confirm B is still armed in this epoch and supervise loss on either node.
bool clock_control_emit(clock_control *, const clock_control_scope *,
                        const clock_arm_receipt *peer);
bool clock_control_install(clock_control *, const clock_control_scope *, const clock_mapping *);
bool clock_control_mapping(clock_control *, const clock_control_scope *, clock_mapping *);
bool clock_control_stop(clock_control *, const clock_control_scope *);
// Disconnect, shutdown, reset or owner loss fences the old epoch. Retry until true before freeing
// storage.
bool clock_control_unlink(clock_control *);
void clock_control_tick(clock_control *);
// Times returned are local input-edge capture, never pulse-source command or host arrival times.
bool clock_control_next(clock_control *, const clock_control_scope *, clock_control_sample *);
// Trusted supervisor only: archive the old scope's unread prefix after fencing, before any fresh
// arm. This archival path must never be exposed as a command on the next client's connection.
bool clock_control_archive_next(clock_control *, clock_control_sample *);
clock_control_report clock_control_snapshot(clock_control *);
