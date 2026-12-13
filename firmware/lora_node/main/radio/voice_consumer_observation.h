#pragma once

#include "radio/rf_frames.h"
#include "source/encoded_source.h"

typedef struct
{
    char receiver_boot_id[32], run_id[37];
    uint64_t session_id;
    // Bounds certified by the owner on this receiver boot's monotonic clock.
    int64_t window_start_us, window_end_us;
} voice_consumer_scope;

typedef struct
{
    uint32_t message_id;
    int64_t due_us, latest_us;
} voice_consumer_deadline;

typedef enum
{
    VOICE_CONSUMER_UNOBSERVED,
    VOICE_CONSUMER_CONSUMED,
    VOICE_CONSUMER_UNDERFLOW,
    VOICE_CONSUMER_MISSED_DEADLINE,
    VOICE_CONSUMER_INVALID_PAYLOAD
} voice_consumer_result;

typedef struct
{
    voice_consumer_deadline deadline;
    voice_consumer_result result;
    int64_t observed_us; // -1 if there was no observation.
    uint32_t ready_slots; // Published and unconsumed at this read, one bit per message.
    uint8_t sha256[32];  // Defined only for a consumed message.
} voice_consumer_row;

typedef enum
{
    VOICE_CONSUMER_UNARMED,
    VOICE_CONSUMER_ACTIVE,
    VOICE_CONSUMER_COMPLETE,
    VOICE_CONSUMER_STOPPED,
    VOICE_CONSUMER_INVALID_INPUT
} voice_consumer_state;

typedef struct
{
    voice_consumer_scope scope;
    voice_consumer_state state;
    const uint8_t *archive;
    rf_hash hash;
    void *hash_context;
    uint8_t expected_sha256[32];
    int64_t last_observed_us;
    uint32_t published_slots, consumed_slots;
    size_t count, next;
    voice_consumer_row rows[SOURCE_MESSAGES];
} voice_consumer_observation;

// Check a prospective schedule before reserving the wire reply.
bool voice_consumer_observation_schedule_valid(const voice_consumer_scope *,
                                               const voice_consumer_deadline *, size_t count,
                                               int64_t now_us);

// Start from zeroed storage. The owner supplies the authorized schedule and serialized access to
// the existing fixed-slot archive. Arm before the first due time. Release only after stop or terminal.
bool voice_consumer_observation_arm(voice_consumer_observation *, const voice_consumer_scope *,
                                    const voice_consumer_deadline *, size_t count,
                                    const void *archive, size_t archive_bytes,
                                    const uint8_t expected_sha256[32], rf_hash, void *hash_context,
                                    int64_t now_us);

// Service independently of RF progress. Supply the receiver's actual tick and the archive's
// current one-bit-per-slot publication mask. Set bits only after verified bytes become immutable.
bool voice_consumer_observation_step(voice_consumer_observation *, const voice_consumer_scope *,
                                     uint32_t published_slots, int64_t now_us);
// Fence the reader before releasing the archive. Stop leaves unobserved rows intact.
bool voice_consumer_observation_stop(voice_consumer_observation *, const voice_consumer_scope *);
size_t voice_consumer_observation_rows(const voice_consumer_observation *,
                                       const voice_consumer_scope *, size_t offset,
                                       voice_consumer_row *, size_t limit);
