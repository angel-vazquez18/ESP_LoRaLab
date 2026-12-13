#include "radio/voice_consumer_observation.h"

#include <string.h>

_Static_assert(SOURCE_MESSAGES < 32, "Consumer slot mask exceeds its storage");

static bool valid_scope(const voice_consumer_scope *scope)
{
    return scope && scope->receiver_boot_id[0] &&
        memchr(scope->receiver_boot_id, '\0', sizeof(scope->receiver_boot_id)) &&
        !memchr(scope->run_id, '\0', sizeof(scope->run_id) - 1) &&
        scope->run_id[sizeof(scope->run_id) - 1] == '\0' && scope->session_id &&
        scope->window_start_us >= 0 && scope->window_start_us < scope->window_end_us;
}

static bool owns(const voice_consumer_observation *reader, const voice_consumer_scope *scope)
{
    return reader && reader->state != VOICE_CONSUMER_UNARMED && valid_scope(scope) &&
        reader->scope.session_id == scope->session_id &&
        reader->scope.window_start_us == scope->window_start_us &&
        reader->scope.window_end_us == scope->window_end_us &&
        !strcmp(reader->scope.receiver_boot_id, scope->receiver_boot_id) &&
        !strcmp(reader->scope.run_id, scope->run_id);
}

static void finish(voice_consumer_observation *reader, voice_consumer_state state)
{
    reader->archive = NULL;
    reader->hash = NULL;
    reader->hash_context = NULL;
    reader->state = state;
}

bool voice_consumer_observation_schedule_valid(const voice_consumer_scope *scope,
                                              const voice_consumer_deadline *deadlines,
                                              size_t count, int64_t now_us)
{
    if (!valid_scope(scope) || !deadlines || count == 0 || count > SOURCE_MESSAGES ||
        now_us < 0 || now_us >= deadlines[0].due_us)
        return false;

    uint32_t scheduled_slots = 0;
    int64_t prior_latest = -1;
    for (size_t i = 0; i < count; i++) {
        const voice_consumer_deadline *deadline = &deadlines[i];
        if (deadline->message_id == 0 || deadline->message_id > SOURCE_MESSAGES ||
            deadline->due_us < scope->window_start_us || deadline->due_us <= prior_latest ||
            deadline->latest_us < deadline->due_us || deadline->latest_us >= scope->window_end_us)
            return false;
        uint32_t slot = UINT32_C(1) << (deadline->message_id - 1);
        if (scheduled_slots & slot)
            return false;
        scheduled_slots |= slot;
        prior_latest = deadline->latest_us;
    }
    return true;
}

bool voice_consumer_observation_arm(voice_consumer_observation *reader,
                                    const voice_consumer_scope *scope,
                                    const voice_consumer_deadline *deadlines, size_t count,
                                    const void *archive, size_t archive_bytes,
                                    const uint8_t expected_sha256[32], rf_hash hash,
                                    void *hash_context, int64_t now_us)
{
    if (!reader || reader->state != VOICE_CONSUMER_UNARMED || !archive ||
        archive_bytes != SOURCE_MESSAGES * SOURCE_MESSAGE_BYTES || !expected_sha256 || !hash ||
        !voice_consumer_observation_schedule_valid(scope, deadlines, count, now_us))
        return false;

    reader->scope = *scope;
    reader->archive = archive;
    reader->hash = hash;
    reader->hash_context = hash_context;
    memcpy(reader->expected_sha256, expected_sha256, sizeof(reader->expected_sha256));
    reader->last_observed_us = now_us;
    reader->count = count;
    for (size_t i = 0; i < count; i++)
        reader->rows[i] = (voice_consumer_row){.deadline = deadlines[i], .observed_us = -1};
    reader->state = VOICE_CONSUMER_ACTIVE;
    return true;
}

static void read_slot(voice_consumer_observation *reader, voice_consumer_row *row)
{
    row->ready_slots = reader->published_slots & ~reader->consumed_slots;
    uint32_t slot = UINT32_C(1) << (row->deadline.message_id - 1);
    if (!(row->ready_slots & slot)) {
        row->result = VOICE_CONSUMER_UNDERFLOW;
        return;
    }

    uint8_t digest[32];
    const uint8_t *bytes = reader->archive + (row->deadline.message_id - 1) * SOURCE_MESSAGE_BYTES;
    if (!reader->hash(reader->hash_context, bytes, SOURCE_MESSAGE_BYTES, digest) ||
        memcmp(digest, reader->expected_sha256, sizeof(digest))) {
        row->result = VOICE_CONSUMER_INVALID_PAYLOAD;
        return;
    }

    memcpy(row->sha256, digest, sizeof(digest));
    reader->consumed_slots |= slot;
    row->result = VOICE_CONSUMER_CONSUMED;
}

bool voice_consumer_observation_step(voice_consumer_observation *reader,
                                     const voice_consumer_scope *scope, uint32_t published_slots,
                                     int64_t now_us)
{
    if (!owns(reader, scope))
        return false;
    if (reader->state != VOICE_CONSUMER_ACTIVE)
        return reader->state == VOICE_CONSUMER_COMPLETE;
    const uint32_t slot_mask = (UINT32_C(1) << SOURCE_MESSAGES) - 1;
    if (now_us < reader->last_observed_us || (published_slots & ~slot_mask) ||
        (reader->published_slots & ~published_slots)) {
        finish(reader, VOICE_CONSUMER_INVALID_INPUT);
        return false;
    }

    reader->published_slots = published_slots;
    reader->last_observed_us = now_us;
    while (reader->next < reader->count) {
        voice_consumer_row *row = &reader->rows[reader->next];
        if (now_us < row->deadline.due_us)
            break;
        row->observed_us = now_us;
        if (now_us > row->deadline.latest_us)
            row->result = VOICE_CONSUMER_MISSED_DEADLINE;
        else
            read_slot(reader, row);
        reader->next++;
    }
    if (reader->next == reader->count)
        finish(reader, VOICE_CONSUMER_COMPLETE);
    return true;
}

bool voice_consumer_observation_stop(voice_consumer_observation *reader,
                                     const voice_consumer_scope *scope)
{
    if (!owns(reader, scope))
        return false;
    if (reader->state == VOICE_CONSUMER_ACTIVE)
        finish(reader, VOICE_CONSUMER_STOPPED);
    return true;
}

size_t voice_consumer_observation_rows(const voice_consumer_observation *reader,
                                       const voice_consumer_scope *scope, size_t offset,
                                       voice_consumer_row *out, size_t limit)
{
    if (!owns(reader, scope) || reader->state == VOICE_CONSUMER_ACTIVE || !out ||
        offset >= reader->count)
        return 0;
    size_t remaining = reader->count - offset;
    size_t count = limit < remaining ? limit : remaining;
    memcpy(out, &reader->rows[offset], count * sizeof(*out));
    return count;
}
