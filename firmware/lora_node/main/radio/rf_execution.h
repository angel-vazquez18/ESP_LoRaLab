#pragma once
#include "artifacts/artifact_store.h"
#include "radio/radio_config_json.h"
#include "radio/rf_ack.h"
#include "radio/rf_fragments.h"
#include "radio/rf_frames.h"
#include "radio/rf_echo.h"
#include "radio/rf_fault_json.h"
#include "radio/rf_reassembly.h"
#include "radio/rf_sender.h"
#include "security/session_crypto.h"
#include "source/worker.h"

#define RF_MAX_MESSAGE_BYTES 65536U
#define RF_CONSUMER_DESCRIBE_COMMAND "run.consumer.describe"
#define RF_CONSUMER_ARM_COMMAND "run.consumer.arm"
#define RF_CONSUMER_PAGE_COMMAND "run.consumer.page"

#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
#include "radio/voice_consumer_observation.h"
#define RF_CONSUMER_PAGE_ROWS 4
#endif

typedef struct
{
    void *context;
    int64_t (*now_us)(void *);
    rf_hash hash;
    void (*random)(void *, void *, size_t);
    bool (*emit)(void *, const char *, cJSON *, const char *);
    bool (*room)(void *, unsigned);
    uint64_t (*drops)(void *);
    void *(*allocate)(void *, size_t);
    void (*release)(void *, void *);
    void (*before_release)(void *);
    encoded_worker_port source_worker;
    bool lab_faults, lab_producers;
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
    const char *boot_id;
    int64_t (*consumer_clock_tick)(void *, const char *calibration_id, int64_t window_end_us);
#endif
} rf_execution_port;
typedef enum
{
    RF_IDLE,
    RF_PREPARING,
    RF_PREPARED,
    RF_ARMED,
    RF_RUNNING,
    RF_DRAINING,
    RF_REPORTING
} rf_phase;
typedef enum
{
    RF_OPEN,
    RF_CLOSE,
    RF_PREPARE,
    RF_ARM,
    RF_START,
    RF_STOP,
    RF_SUMMARY,
    RF_SOURCE, RF_FAULT_SET, RF_FAULT_FIRE, RF_FAULT_STATUS, RF_SOURCE_DEMAND,
    RF_LAB_ARM, RF_LAB_FIRE, RF_LAB_STATUS, RF_CONSUMER_ARM, RF_CONSUMER_PAGE
} rf_action;
typedef struct
{
    rf_action action;
    char run[37], owner[37], operation[37], peer_device[17], peer_boot[32], session_text[17];
    uint64_t session;
    uint32_t revision, seed, bytes, duration_ms, message_id;
    uint32_t ack_timeout, reassembly, drain, processing, fault_us;
    node_link_settings link;
    bool protected_mode, encoded, fixed_source, echo, numbered;
    char source_artifact_id[37], expected_sha256[65];
    uint32_t sample_count;
    const cJSON *provision_keys, *fault_arguments;
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
    const cJSON *consumer_arguments;
#endif
    uint8_t role, source;
    const char *reason;
} rf_plan;
typedef enum { LAB_REPLAY = 1, LAB_BAD_TAG, LAB_WRONG_REFERENCE } rf_lab_effect;
typedef enum { LAB_IDLE, LAB_ARMED, LAB_READY, LAB_SUBMITTED, LAB_COMPLETE } rf_lab_state;
#define RF_LAB_REPLAY_BYTES (RF_HEADER_BYTES + RF_TAG_BYTES + 64U)
typedef struct {
    char injection_id[37];
    rf_lab_effect effect;
    rf_lab_state state;
    uint8_t source;
    int64_t expires_us;
    uint32_t completed_originals, frame_seq;
    uint8_t wire[RF_LAB_REPLAY_BYTES], digest[32];
    uint8_t prior_data_header[RF_HEADER_BYTES];
    bool prior_ack_done, stimulus_pending;
    uint32_t acked_frame_seq, outstanding_frame_seq;
    int64_t observed_us, ack_deadline_us;
    const char *ack_outcome;
} rf_lab_producer;

typedef struct
{
    rf_execution_port port;
    node_radio *radio;
    artifact_store *artifacts;
    rf_plan plan;
    rf_phase phase;
    bool used, sender, oom, finished, failed, started;
    bool radio_cleanup_failed, key_cleanup_failed, source_cleanup_failed;
    encoded_queue *queue;
    void *source_worker;
    uint32_t active_message, received_message, delivered_bitmap;
    uint32_t source_finished_messages, received_messages;
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
    voice_consumer_observation consumer;
    char consumer_calibration_id[37];
#endif
    char archive_sha[65];
    uint64_t drops_start;
    char artifact_id[37], sha_hex[65];
    const uint8_t *payload;
    uint8_t *generated, *recovered_output, expected_hash[32];
    bool source_borrowed, artifact_reserved;
    rf_reassembly *receiver;
    rf_secure_session *security;
    rf_sender *transmitter;
    rf_ack_receiver *acknowledgments;
    rf_faults *faults;
    rf_fault_view fault_pending, replay_view;
    bool fault_pending_valid, injected_tx;
    char replay_id[37];
    rf_lab_producer lab;
    bool lab_used;
    rf_echo *echo;
    rf_echo_status echo_status;
    char echo_reply_hex[431];
    bool ack_pending, ack_transmitting;
    uint8_t protected_ack_header[40];
    int64_t protected_ack_due;
    int64_t receive_deadline, drain_deadline;
    uint32_t frame_attempts, frame_originals;
    rf_message_plan fragments;
    uint16_t tx_fragment, wire_fragment;
    int64_t duplicate_due;
    uint32_t originals;
    uint32_t missing_count, missing_parts, missing_part;
    uint16_t missing_cursor;
    bool failure_result_reported, missing_evidence_incomplete;
    int64_t next_tx, first_fragment;
    uint32_t observations, accepted, duplicates, attempts, delivered;
    int64_t arm_deadline, deadline, first_tx, last_tx, first_rx, last_rx;
    const char *stop_reason;
} rf_execution;

void rf_execution_init(rf_execution *, node_radio *, artifact_store *, rf_execution_port);
bool rf_execution_command(const char *);
bool rf_execution_lab_reply_current(const rf_execution *, const char *name,
                                    const char *run, const char *injection_id);
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
bool rf_execution_consumer_reply_current(const rf_execution *, const char *run,
                                          const char *session, const char *calibration);
void rf_execution_consumer_tick(rf_execution *);
void rf_execution_consumer_fence(rf_execution *);
#endif
const char *rf_execution_check(rf_execution *, const char *name, const cJSON *, const char *run,
                               const char *owner, const char *role, const char *device,
                               uint32_t revision, const node_link_settings *, const char *operation,
                               rf_plan *, cJSON **result);
bool rf_execution_apply(rf_execution *, const rf_plan *);
void rf_execution_tick(rf_execution *);
bool rf_execution_abort(rf_execution *, const char *reason, bool close);
bool rf_execution_busy(const rf_execution *);
const char *rf_execution_state(const rf_execution *);

bool rf_execution_security_ready(const rf_execution *);

void rf_execution_memory(const rf_execution *, node_memory_inventory *);
