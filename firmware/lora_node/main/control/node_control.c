#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef ESP_PLATFORM
#include "sdkconfig.h"
#endif

#include "codec2_dependency.h"
#include "audio/codec_clip.h"
#include "generated/codec_profile.h"

#include "node_control.h"
#include "radio/radio_config_json.h"
#include "radio/rf_execution.h"
#include "generated/execution_profile.h"
#include "generated/lab_producers_profile.h"
#include "generated/source_demand_profile.h"
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
#include "generated/voice03_consumer_profile.h"
#endif
#include "generated/audio_profile.h"
#include "generated/ptt_profile.h"
#include "generated/oled_board.h"
#include "input/ptt_gate.h"
#include "walkie/walkie.h"
#include "generated/walkie_profile.h"
#include "generated/radio_board.h"
#include "artifacts/artifact_store.h"
#include "protocol/strict_json.h"
#include "protocol/clock_command_wire.h"
#include "protocol/secure_json.h"
#include "protocol/chunk_bytes.h"
#include "security/crypto_benchmark.h"
#include "generated/crypto_benchmark_profile.h"
#ifdef LORALAB_CLOCK_LOAD_ENABLED
#include "timing/clock_load.h"
#include "generated/time02_clock_profile.h"
#endif

typedef enum { CLOCK_RECORD_NORMAL, CLOCK_RECORD_RECEIPT, CLOCK_RECORD_MAPPING,
               CLOCK_RECORD_ERROR, CLOCK_RECORD_INDETERMINATE, CLOCK_RECORD_PREPARE,
               CLOCK_RECORD_PEER, CLOCK_RECORD_LOAD } clock_record_check;
typedef struct {
    uint32_t sequence;
    uint8_t hash[32];
    char client[37], command[37], reply[1024];
    uint32_t clock_epoch;
    clock_record_check clock_check;
    bool valid, key_setup;
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
    bool consumer_arm;
#endif
} cached_reply;

typedef struct {
    char client[37];
    uint32_t sequence;
} client_watermark;
typedef struct {
    size_t length;
    uint32_t clock_epoch, clock_pulse;
    clock_record_check clock_check;
    char bytes[NODE_RECORD_BYTES];
} record;
typedef struct {
    record slots[NODE_EVENT_SLOTS];
    unsigned head, count, capacity;
} record_queue;

typedef struct {
    node_heap internal, psram;
    uint32_t allocation_failures;
} codec_memory;

typedef struct {
    codec_memory codec_before, codec_ready, codec_after;
    bool active, verifying, audio, capture, benchmark, codec, waiting_ptt, ptt_trigger;
    ptt_gate button;
    codec_clip *clip;
    codec_clip_status codec_status;
    crypto_benchmark *crypto;
    crypto_benchmark_status crypto_status;
    char artifact_id[37];
    node_audio_progress audio_progress;
    char id[37], run_id[37], workload_id[37];
    uint8_t *buffer;
    uint32_t iterations, completed, bytes, offset;
    int64_t started, deadline, finished;
} operation;

struct node_control {
    node_platform port;
    struct {
        clock_control *control, *production;
        node_clock_provider profile;
#ifdef LORALAB_CLOCK_LOAD_ENABLED
        clock_load load;
#endif
        clock_arm_receipt relayed_peer;
        int64_t peer_expires_us;
        clock_control_scope scope;
        node_clock_peer_receipt peer;
        void *peer_context;
        uint32_t epoch;
        bool interrupted, retiring;
    } clock;
    codec2_frame_format codec2_format;
    bool codec2_library_ready;
    artifact_store *artifacts;
    char owner[37], role[2];
    int64_t lease_until, next_health, next_diagnostic, next_display;
    bool linked, oom, discard, dispatching, has_view;
    node_view last_view;
    size_t used;
    char line[NODE_RECORD_BYTES], encoded[NODE_RECORD_BYTES];
    record_queue replies, events;
    cached_reply cache[NODE_CACHE_SLOTS];
    unsigned cache_next;
    client_watermark clients[16]; // Never evict a sequence fence within a boot.
    memory_observer memory_watch;
    operation op;
    rf_execution rf;
    node_link_settings link;
    uint32_t config_revision;
    char config_failure[1024], mutation_success[1024];
    char last_operation[37];
    uint64_t event_sequence, telemetry_drops, reply_drops;
    uint64_t rx_records, oversized, rejected_json, rejected_envelope, backpressure;
    uint64_t diagnostics_pending, link_losses, completed_operations;
    char error_code[40], error_message[161];
    walkie *walkie;
    int64_t walkie_hold_until;
};

static int64_t now(node_control *n) { return n->port.now_us(n->port.context); }
static bool eq(const char *a, const char *b) { return a && b && !strcmp(a, b); }
static const char *observation_stage(node_control *n)
{
    if (!n->op.active) return rf_execution_busy(&n->rf) ? rf_execution_state(&n->rf) : "idle";
    if (n->op.waiting_ptt) return "waiting_ptt";
    if (n->op.codec) return n->op.codec_status.decoding ? "decode" : "encode";
    if (n->op.audio) return n->op.capture ? "capture" : "play";
    return "diagnostic";
}
static const char *observation_workload(node_control *n)
{
    return n->op.active ? n->op.workload_id : rf_execution_busy(&n->rf) ? n->rf.plan.run : NULL;
}
static void observation_sync(node_control *n)
{
    memory_observer_stage(&n->memory_watch, observation_stage(n), observation_workload(n));
}
static void wipe_bytes(void *bytes, size_t length)
{
    volatile uint8_t *p = bytes;
    while (length--) *p++ = 0;
}
static void retire_key_cache(node_control *n)
{
    if (rf_execution_security_ready(&n->rf)) return;
    for (unsigned i = 0; i < NODE_CACHE_SLOTS; i++)
        if (n->cache[i].key_setup) wipe_bytes(&n->cache[i], sizeof(n->cache[i]));
}
static const cJSON *item(const cJSON *o, const char *key)
{
    return cJSON_GetObjectItemCaseSensitive(o, key);
}
static const char *text(const cJSON *o, const char *key)
{
    return cJSON_GetStringValue(item(o, key));
}
static cJSON *object(node_control *n)
{
    cJSON *o = cJSON_CreateObject();
    if (!o)
        n->oom = true;
    return o;
}
static void add(node_control *n, cJSON *o, const char *key, cJSON *v)
{
    if (!o || !v || !cJSON_AddItemToObject(o, key, v)) {
        cJSON_Delete(v);
        n->oom = true;
    }
}
static void string(node_control *n, cJSON *o, const char *key, const char *v)
{
    add(n, o, key, v ? cJSON_CreateString(v) : cJSON_CreateNull());
}
static void number(node_control *n, cJSON *o, const char *key, double v)
{
    add(n, o, key, cJSON_CreateNumber(v));
}
static void boolean(node_control *n, cJSON *o, const char *key, bool v)
{
    add(n, o, key, cJSON_CreateBool(v));
}

static bool uuid(const char *s)
{
    if (!s || strlen(s) != 36)
        return false;
    for (unsigned i = 0; i < 36; i++) {
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (s[i] != '-')
                return false;
        } else if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f')))
            return false;
    }
    return true;
}
static bool boot_identifier(const char *s)
{
    if (!s || strlen(s) < 18 || strlen(s) > 27 || strncmp(s, "esp-", 4) || s[16] != ':' ||
        s[17] < '1' || s[17] > '9')
        return false;
    for (unsigned i = 4; i < 16; i++)
        if (!((s[i] >= '0' && s[i] <= '9') || (s[i] >= 'a' && s[i] <= 'f')))
            return false;
    uint64_t count = 0;
    for (unsigned i = 17; s[i]; i++) {
        if (s[i] < '0' || s[i] > '9')
            return false;
        count = count * 10 + (unsigned)(s[i] - '0');
    }
    return count <= UINT32_MAX;
}
static bool uint32_value(const cJSON *v, uint32_t minimum, uint32_t maximum)
{
    return strict_json_integer(v) && isfinite(v->valuedouble) && v->valuedouble >= minimum &&
           v->valuedouble <= maximum && floor(v->valuedouble) == v->valuedouble;
}
static bool exact_keys(const cJSON *o, const char *const *keys, size_t count)
{
    if (!cJSON_IsObject(o) || cJSON_GetArraySize(o) != (int)count)
        return false;
    for (size_t i = 0; i < count; i++)
        if (!item(o, keys[i]))
            return false;
    return true;
}
static const char *envelope_error(const cJSON *o)
{
    static const char *const keys[] = {"v",         "kind",        "command_id",
                                       "client_id", "command_seq", "target_boot_id",
                                       "run_id",    "name",        "args"};
    if (!exact_keys(o, keys, 9))
        return "envelope";
    if (!uint32_value(item(o, "v"), 0, UINT32_MAX))
        return "v";
    if (!eq(text(o, "kind"), "command"))
        return "kind";
    if (!uuid(text(o, "command_id")))
        return "command_id";
    if (!uuid(text(o, "client_id")))
        return "client_id";
    if (!uint32_value(item(o, "command_seq"), 1, UINT32_MAX))
        return "command_seq";
    if (!cJSON_IsNull(item(o, "target_boot_id")) && !boot_identifier(text(o, "target_boot_id")))
        return "target_boot_id";
    if (!cJSON_IsNull(item(o, "run_id")) && !uuid(text(o, "run_id")))
        return "run_id";
    const char *name = text(o, "name");
    if (!name || !name[0] || strlen(name) > 64)
        return "name";
    if (!cJSON_IsObject(item(o, "args")))
        return "args";
    return NULL;
}

static bool enqueue(record_queue *q, const char *wire)
{
    size_t length = strlen(wire);
    if (q->count == q->capacity || length + 1 > NODE_RECORD_BYTES)
        return false;
    record *r = &q->slots[(q->head + q->count) % q->capacity];
    r->clock_epoch = 0;
    memcpy(r->bytes, wire, length);
    r->bytes[length++] = '\n';
    r->length = length;
    q->count++;
    return true;
}
static void send_reply(node_control *n, const char *wire)
{
    if (!enqueue(&n->replies, wire))
        n->reply_drops++;
}
static bool encode(node_control *n, cJSON *o)
{
    bool ok = o && !n->oom && cJSON_PrintPreallocated(o, n->encoded, sizeof(n->encoded) - 1, false);
    cJSON_Delete(o);
    return ok;
}
static cJSON *error(node_control *n, const char *code, const char *message, const char *field)
{
    if (!code)
        return cJSON_CreateNull();
    cJSON *o = object(n);
    string(n, o, "code", code);
    string(n, o, "message", message);
    string(n, o, "field", field);
    boolean(n, o, "retryable", false);
    return o;
}
static void add_uptime(node_control *n, cJSON *o)
{
    // Strict host counters require integer tokens. cJSON may print safe integers in exponent form.
    int64_t ticks = now(n);
    if (ticks < 0 || ticks > INT64_C(9007199254740991)) {
        n->oom = true;
        return;
    }
    char decimal[24];
    snprintf(decimal, sizeof(decimal), "%" PRId64, ticks);
    add(n, o, "uptime_us", cJSON_CreateRaw(decimal));
}

static cJSON *command_reply(node_control *n, const cJSON *cmd, uint32_t sequence,
                            cJSON *result, const char *code, const char *message, const char *field)
{
    cJSON *reply = object(n);
    number(n, reply, "v", 2); string(n, reply, "kind", "reply");
    string(n, reply, "command_id", text(cmd,"command_id")); number(n, reply,"command_seq",sequence);
    string(n, reply,"device_id",n->port.device_id); string(n,reply,"boot_id",n->port.boot_id);
    add_uptime(n, reply);
    boolean(n,reply,"ok",code == NULL);
    add(n,reply,"result",result ? result : cJSON_CreateNull());
    add(n,reply,"error",error(n,code,message,field));
    return reply;
}
static void publish_view(node_control *n, int64_t time)
{
    if (!n->port.display.post) return;
    node_view view = {
        .state = n->owner[0] ? VIEW_CLAIMED : VIEW_UNCLAIMED,
        .role = n->role[0], .claimed = n->owner[0] != 0, .linked = n->linked,
        .uptime_us = time < 0 ? 0 : (uint64_t)time,
        .tx_attempts = rf_execution_busy(&n->rf) ? n->rf.attempts : 0,
        .delivered = rf_execution_busy(&n->rf) ? n->rf.delivered : 0,
    };
    operation *op = &n->op;
    if (op->active) {
        if (op->waiting_ptt) view.state = VIEW_WAIT_PTT;
        else if (op->audio) view.state = op->capture ? VIEW_CAPTURE : VIEW_PLAY;
        else if (op->codec) view.state = op->codec_status.decoding ? VIEW_DECODE : VIEW_ENCODE;
        else view.state = VIEW_DIAGNOSTIC;
        view.completed = op->codec ? op->codec_status.frames_completed : op->audio ? op->audio_progress.samples : op->completed;
        view.total = op->codec ? op->codec_status.frame_count : op->audio ? op->bytes / 2 : op->iterations;
    } else if (rf_execution_busy(&n->rf)) {
        switch (n->rf.phase) {
            case RF_PREPARING: view.state = VIEW_PREPARING; break;
            case RF_PREPARED: view.state = VIEW_PREPARED; break;
            case RF_ARMED: view.state = n->rf.observations ? VIEW_RX : VIEW_ARMED; break;
            case RF_RUNNING: view.state = n->rf.sender ? VIEW_TX : VIEW_RX; break;
            case RF_DRAINING: view.state = VIEW_DRAINING; break;
            case RF_REPORTING: view.state = VIEW_STOPPING; break;
            default: break;
        }
    }
    snprintf(view.error_code, sizeof(view.error_code), "%s",
             n->error_code[0] ? n->error_code : n->rf.failed ? "RF_RUN_FAILED" : "");
    walkie_state talk = walkie_get_state(n->walkie);
    if (n->walkie && talk != WALKIE_UNPAIRED && talk != WALKIE_PAUSED) {
        static const char *const labels[] = {"NOT PAIRED", "LISTENING", "TALKING", "ENCODING",
            "SENDING", "RECEIVING", "DECODING", "PLAYING", "PAUSED", "RADIO RETRY"};
        walkie_counters counts = walkie_get_counters(n->walkie);
        const walkie_last *heard = walkie_last_heard(n->walkie);
        view.walkie = true;
        snprintf(view.walkie_state, sizeof(view.walkie_state), "%s", labels[talk]);
        for (unsigned i = 0; i < 4; i++) {
            char c = walkie_pair_id(n->walkie)[i];
            view.walkie_pair[i] = c >= 'a' && c <= 'f' ? (char)(c - 'a' + 'A') : c;
        }
        view.walkie_done = counts.frames_done;
        view.walkie_total = counts.frames_total;
        view.walkie_sent = counts.tx_messages;
        view.walkie_received = counts.rx_messages;
        if (heard) {
            view.walkie_heard = true;
            view.walkie_rssi_dbm = (int16_t)lroundf(heard->rssi_dbm);
            view.walkie_snr_db = (int16_t)lroundf(heard->snr_db);
        }
    }
    bool changed = !n->has_view || view.state != n->last_view.state ||
        view.walkie != n->last_view.walkie || strcmp(view.walkie_state, n->last_view.walkie_state) ||
        view.walkie_done != n->last_view.walkie_done ||
        view.role != n->last_view.role || view.linked != n->last_view.linked ||
        view.claimed != n->last_view.claimed || strcmp(view.error_code, n->last_view.error_code);
    if (!changed && time < n->next_display) return;
    n->port.display.post(n->port.context, &view);
    n->last_view = view;
    n->has_view = true;
    n->next_display = time + 250000; // Coalesce progress; state changes never wait here.
}

static uint32_t hex_tail(const char *text)
{
    size_t length = text ? strlen(text) : 0;
    uint32_t value = 0;
    for (size_t i = length < 8 ? 0 : length - 8; i < length; i++) {
        char c = text[i];
        if (c >= '0' && c <= '9') value = value << 4 | (uint32_t)(c - '0');
        else if (c >= 'a' && c <= 'f') value = value << 4 | (uint32_t)(c - 'a' + 10);
        else return 0;
    }
    return value;
}
static uint32_t boot_number(const char *boot_id)
{
    const char *colon = boot_id ? strrchr(boot_id, ':') : NULL;
    uint32_t value = 0;
    if (!colon || !colon[1]) return 0;
    for (const char *p = colon + 1; *p; p++) {
        if (*p < '0' || *p > '9' || value > (UINT32_MAX - 9) / 10) return 0;
        value = value * 10 + (uint32_t)(*p - '0');
    }
    return value;
}
static bool lower_hex(const char *text, uint8_t *out, size_t bytes)
{
    if (!text || strlen(text) != bytes * 2) return false;
    for (size_t i = 0; i < bytes * 2; i++) {
        char c = text[i];
        unsigned digit = c >= '0' && c <= '9' ? (unsigned)(c - '0') : c >= 'a' && c <= 'f' ? (unsigned)(c - 'a' + 10) : 16;
        if (digit > 15) return false;
        if (out) out[i / 2] = (uint8_t)(i % 2 ? out[i / 2] | digit : digit << 4);
    }
    return true;
}
// Walkie yields to any testbed work on this node and to a short hold after host commands.
static bool walkie_allowed(node_control *n, int64_t time)
{
    return time >= n->walkie_hold_until && !n->op.active && !rf_execution_busy(&n->rf) &&
        !rf_execution_security_ready(&n->rf) && !n->clock.control && !n->memory_watch.active;
}

static bool production_clock_available(const node_control *n)
{
    return n->clock.production && n->port.radio && n->port.radio->available;
}

#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
static cJSON *consumer_description(node_control *n)
{
    _Static_assert(SOURCE_MESSAGES == 20 && SOURCE_MESSAGE_BYTES == 1200 &&
                   RF_CONSUMER_PAGE_ROWS == 4, "Receiver consumer wire geometry differs");
    cJSON *result = object(n);
    string(n, result, "profile", VOICE03_CONSUMER_PROFILE);
    string(n, result, "schema_sha256", VOICE03_CONSUMER_SCHEMA_SHA256);
    number(n, result, "max_slots", SOURCE_MESSAGES);
    number(n, result, "slot_bytes", SOURCE_MESSAGE_BYTES);
    number(n, result, "max_page_rows", RF_CONSUMER_PAGE_ROWS);
    return result;
}
#endif

static cJSON *clock_description(node_control *n)
{
    cJSON *result = object(n);
    static const char *const clock_names[] = {
        "clock.arm", "clock.receipt", "clock.emit", "clock.page",
        "clock.install", "clock.lookup", "clock.stop"};
    cJSON *clock = object(n), *bootstrap = object(n), *commands = cJSON_CreateArray();
    cJSON *bootstrap_commands = cJSON_CreateStringArray(
        (const char *const[]){"clock.prepare", "clock.peer"}, 2);
    if (!commands || !bootstrap_commands)
        n->oom = true;
    for (size_t i = 0; i < sizeof(clock_names) / sizeof(clock_names[0]); i++) {
        cJSON *name = cJSON_CreateString(clock_names[i]);
        if (!name || !cJSON_AddItemToArray(commands, name)) {
            cJSON_Delete(name);
            n->oom = true;
        }
    }
    string(n, clock, "profile", "time02_owned_clock_v1");
    string(n, clock, "schema_sha256", n->clock.profile.clock_sha256);
    number(n, clock, "max_page_edges", CLOCK_COMMAND_PAGE_MAX);
    number(n, clock, "activation_receipt_version", 1);
    add(n, clock, "commands", commands);
    add(n, result, "clock", clock);
    string(n, bootstrap, "profile", "time02_clock_bootstrap_v1");
    string(n, bootstrap, "schema_sha256", n->clock.profile.bootstrap_sha256);
    string(n, bootstrap, "capture_method", "isr_timestamp");
    string(n, bootstrap, "preset_sha256", n->clock.profile.preset_sha256);
    number(n, bootstrap, "input_gpio", n->clock.profile.input_gpio);
    number(n, bootstrap, "source_gpio", n->clock.profile.source_gpio);
    number(n, bootstrap, "pulse_interval_tolerance_us", n->clock.profile.tolerance_us);
    number(n, bootstrap, "max_capture_us", NODE_CLOCK_MAX_CAPTURE_US);
    number(n, bootstrap, "peer_ttl_us", NODE_CLOCK_PEER_TTL_US);
    add(n, bootstrap, "commands", bootstrap_commands);
    add(n, result, "bootstrap", bootstrap);
#ifdef LORALAB_CLOCK_LOAD_ENABLED
    cJSON *load = object(n);
    cJSON *load_commands = cJSON_CreateStringArray(
        (const char *const[]){"clock.load.start", "clock.load.page", "clock.load.stop"}, 3);
    if (!load_commands)
        n->oom = true;
    string(n, load, "profile", "clock_psa_processing_v1");
    string(n, load, "schema_sha256", TIME02_CLOCK_LOAD_SCHEMA_SHA256);
    number(n, load, "period_us", CLOCK_LOAD_PERIOD_US);
    number(n, load, "maximum_lateness_us", CLOCK_LOAD_LATE_US);
    number(n, load, "payload_bytes", CLOCK_LOAD_BYTES);
    number(n, load, "calls_per_batch", CLOCK_LOAD_CALLS);
    number(n, load, "max_page_batches", CLOCK_LOAD_PAGE);
    add(n, load, "commands", load_commands);
    add(n, result, "load", load);
#else
    add(n, result, "load", cJSON_CreateNull());
#endif
    return result;
}

static cJSON *walkie_report(node_control *n)
{
    cJSON *talk = object(n);
    walkie_counters counts = walkie_get_counters(n->walkie);
    const walkie_last *last = walkie_last_message(n->walkie);
    const char *pair = walkie_pair_id(n->walkie);
    string(n, talk, "state", walkie_state_name(walkie_get_state(n->walkie)));
    if (pair[0]) string(n, talk, "pair_id", pair);
    else add(n, talk, "pair_id", cJSON_CreateNull());
    number(n, talk, "tx_messages", counts.tx_messages);
    number(n, talk, "rx_messages", counts.rx_messages);
    number(n, talk, "rx_rejected", counts.rx_rejected);
    number(n, talk, "rx_incomplete", counts.rx_incomplete);
    if (!last) {
        add(n, talk, "last", cJSON_CreateNull());
        return talk;
    }
    cJSON *message = object(n);
    char sender[9];
    snprintf(sender, sizeof(sender), "%08" PRIx32, last->sender_id);
    string(n, message, "direction", last->tx ? "tx" : "rx");
    number(n, message, "message_id", last->message_id);
    string(n, message, "sender_id", sender);
    number(n, message, "samples", last->samples);
    number(n, message, "encoded_bytes", last->encoded_bytes);
    number(n, message, "frames", last->frames);
    number(n, message, "span_us", (double)last->span_us);
    if (last->tx) {
        number(n, message, "radio_busy_us", (double)last->radio_busy_us);
        add(n, message, "rssi_dbm", cJSON_CreateNull());
        add(n, message, "snr_db", cJSON_CreateNull());
    } else {
        add(n, message, "radio_busy_us", cJSON_CreateNull());
        number(n, message, "rssi_dbm", roundf(last->rssi_dbm * 4.0f) / 4.0f);
        number(n, message, "snr_db", roundf(last->snr_db * 4.0f) / 4.0f);
    }
    number(n, message, "completed_us", (double)last->completed_us);
    add(n, talk, "last", message);
    return talk;
}
static cJSON *capabilities(node_control *n, bool enrollment)
{
    cJSON *o = object(n), *limits = object(n);
    bool available = production_clock_available(n);
    boolean(n, o, "clock_sync", available);
    if (available) {
        cJSON *clock = object(n);
        string(n, clock, "profile", "esp32_clock_bundle_v1");
        string(n, clock, "schema_sha256", n->clock.profile.describe_sha256);
        add(n, limits, "time02_clock", clock);
    }
    boolean(n, o, "codec2_3200", n->codec2_library_ready);
    boolean(n, o, "security_gcm", n->port.radio && n->port.radio->available);
    boolean(n, o, "radio", n->port.radio && n->port.radio->available);
    boolean(n, o, "echo", n->port.radio && n->port.radio->available);
    boolean(n, o, "fault_injection", n->port.lab_faults && n->port.radio && n->port.radio->available);
    boolean(n, o, "fragmentation", n->port.radio && n->port.radio->available);
    boolean(n, o, "ack_retry", n->port.radio && n->port.radio->available);
    boolean(n, o, "audio_capture", n->port.audio.capture);
    boolean(n, o, "audio_playback", n->port.audio.playback);
    boolean(n, o, "memory_stats", true);
    cJSON *radio = object(n);
    if (n->port.radio) {
        if (enrollment) {
            string(n, radio, "selected_board_variant", node_radio_variant_name(n->port.radio->variant));
            string(n, radio, "board_reference_sha256", RADIO_BOARD_REFERENCE_SHA256);
            boolean(n, radio, "physical_qualified", false);
        }
        string(n, radio, "initialization_error", n->port.radio->error);
        if (n->port.radio->initialization_step) {
            string(n, radio, "initialization_step", n->port.radio->initialization_step);
            if (n->port.radio->status_observed) {
                number(n, radio, "last_chip_mode", n->port.radio->last_chip_mode);
                number(n, radio, "last_command_status", n->port.radio->last_command_status);
            }
        }
    } else {
        string(n, radio, "initialization_error", "radio_driver_missing");
    }
    add(n, o, "radio_limits", radio);
    if (enrollment) {
#ifdef CONFIG_LORALAB_CONTROL_UART0
        string(n, limits, "control_transport", "uart");
#else
        string(n, limits, "control_transport", "native_usb");
#endif
        number(n, limits, "max_record_bytes", NODE_RECORD_BYTES);
        number(n, limits, "reply_queue_records", NODE_REPLY_SLOTS);
        number(n, limits, "telemetry_queue_records", NODE_EVENT_SLOTS);
        number(n, limits, "duplicate_cache_records", NODE_CACHE_SLOTS);
        number(n, limits, "max_clients_per_boot", 16);
        number(n, limits, "diag_max_iterations", 10000);
        number(n, limits, "diag_max_payload_bytes", NODE_PROBE_BYTES);
        number(n, limits, "operation_timeout_us", NODE_OPERATION_US);
        number(n, limits, "operation_slice_bytes", 512);
    }
    cJSON *kinds = cJSON_CreateStringArray((const char *[]){"memory_probe", "crypto_benchmark"}, 2);
    add(n, limits, "diag_kinds", kinds);
    cJSON *benchmark = object(n);
    string(n, benchmark, "profile", CRYPTO_BENCH_PROFILE);
    string(n, benchmark, "schema_sha256", CRYPTO_BENCH_SCHEMA_SHA256);
    string(n, benchmark, "vector_sha256", CRYPTO_BENCH_VECTOR_SHA256);
    number(n, benchmark, "max_iterations", CRYPTO_BENCH_MAX_ITERATIONS);
    number(n, benchmark, "warmup_operations", CRYPTO_BENCH_WARMUPS);
    number(n, benchmark, "page_samples", CRYPTO_BENCH_PAGE);
    add(n, limits, "crypto_benchmark", benchmark);
    cJSON *memory_io = object(n);
    if (enrollment) string(n, memory_io, "profile", MEMORY_OBSERVATION_PROFILE);
    string(n, memory_io, "schema_sha256", MEMORY_OBSERVATION_SHA256);
    add(n, limits, "memory_io", memory_io);
    if (enrollment) {
        cJSON *codec = object(n);
        string(n, codec, "version", codec2_dependency_version());
        string(n, codec, "source_commit", codec2_dependency_revision());
        boolean(n, codec, "library_ready", n->codec2_library_ready);
        number(n, codec, "mode", n->codec2_library_ready ? 3200 : 0);
        number(n, codec, "samples_per_frame", n->codec2_format.samples);
        number(n, codec, "bits_per_frame", n->codec2_format.bits);
        number(n, codec, "bytes_per_frame", n->codec2_format.bytes);
        number(n, codec, "sample_rate_hz", n->codec2_format.sample_rate_hz);
        string(n, codec, "build_options", "mode3200_only;kiss_fft;float;O2;no_fast_math");
        if (n->codec2_library_ready) {
            string(n, codec, "profile", CODEC_PROFILE);
            string(n, codec, "schema_sha256", CODEC_SCHEMA_SHA256);
            add(n, codec, "commands", cJSON_CreateStringArray((const char *[]){"audio.encode", "audio.decode"}, 2));
            string(n, codec, "codec", "codec2_3200_v1");
            string(n, codec, "decoder_phase_state", "per_clip_seed1");
            number(n, codec, "max_samples", 24000);
            number(n, codec, "max_frames_per_step", 1);
            number(n, codec, "operation_timeout_us", NODE_OPERATION_US);
            add(n, limits, "codec_io", codec);
        } else add(n, limits, "codec2_library", codec);
    } else if (n->codec2_library_ready) {
        cJSON *io = object(n);
        string(n, io, "profile", CODEC_PROFILE);
        string(n, io, "schema_sha256", CODEC_SCHEMA_SHA256);
        add(n, io, "commands", cJSON_CreateStringArray((const char *[]){"audio.encode", "audio.decode"}, 2));
        add(n, limits, "codec_io", io);
    }
    if (!enrollment && n->port.display.status) {
        cJSON *display = object(n);
        string(n, display, "profile", OLED_PROFILE);
        string(n, display, "schema_sha256", OLED_SCHEMA_SHA256);
        string(n, display, "state", node_display_status_name(n->port.display.status(n->port.context)));
        boolean(n, display, "physical_qualified", false);
        add(n, limits, "oled", display);
    }
    cJSON *files = object(n);
    string(n, files, "profile", ARTIFACT_PROFILE);
    string(n, files, "schema_sha256", ARTIFACT_SCHEMA_SHA256);
    add(n, files, "commands", cJSON_CreateStringArray(
        (const char *[]){"artifact.begin", "artifact.list", "artifact.delete", "artifact.put", "artifact.commit", "artifact.get"}, 6));
    number(n, files, "max_artifact_bytes", ARTIFACT_MAX_BYTES);
    number(n, files, "node_total_artifact_bytes", ARTIFACT_TOTAL_BYTES);
    number(n, files, "node_artifact_slots", ARTIFACT_SLOTS);
    number(n, files, "artifact_chunk_bytes", ARTIFACT_CHUNK_BYTES);
    add(n, limits, "artifact_transfer", files);
    if (n->port.radio) {
        cJSON *execution = object(n);
        string(n, execution, "profile", EXECUTION_PROFILE);
        string(n, execution, "schema_sha256", EXECUTION_SCHEMA_SHA256);
        // The profile defines both exact sets; keep fully equipped hello and health records bounded.
        string(n, execution, "commands", n->port.lab_faults ? "lab" : "base");
        add(n, limits, "execution", execution);
        cJSON *execution_limits=object(n);
        if (!enrollment) {
        number(n,execution_limits,"max_message_bytes",RF_MAX_MESSAGE_BYTES);number(n,execution_limits,"max_messages_per_run",1);
        number(n,execution_limits,"max_fragments_per_message",4096);number(n,execution_limits,"max_duration_ms",3600000);
        number(n,execution_limits,"max_retries",2);
        }
        boolean(n,execution_limits,"encoded_source",true);
        boolean(n,execution_limits,"clear_numbered_known_data",n->port.radio->available);
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
        if (available) boolean(n, execution_limits, "voice03_consumer", true);
#endif
        if (enrollment) boolean(n,execution_limits,"fixed_rate_encoded",n->port.source_worker.reserve && n->port.source_worker.start && n->port.source_worker.stop);
        if (enrollment) string(n,execution_limits,"irq_timestamp_phase","task_observed_dio1");
        add(n,limits,"execution_limits",execution_limits);
    }
    if (n->rf.port.lab_producers && n->port.radio && n->port.radio->available) {
        cJSON *lab = object(n);
        string(n, lab, "profile", LAB_PRODUCERS_PROFILE);
        string(n, lab, "schema_sha256", LAB_PRODUCERS_SCHEMA_SHA256);
        add(n, limits, "lab_producers", lab);
    }
    if (n->walkie && !enrollment) { // Compact health marker; walkie.status carries stats.
        cJSON *talk = object(n);
        const char *pair = walkie_pair_id(n->walkie);
        string(n, talk, "profile", WALKIE_PROFILE);
        string(n, talk, "schema_sha256", WALKIE_SCHEMA_SHA256);
        string(n, talk, "state", walkie_state_name(walkie_get_state(n->walkie)));
        if (pair[0]) string(n, talk, "pair_id", pair);
        else add(n, talk, "pair_id", cJSON_CreateNull());
        add(n, limits, "walkie", talk);
    }
    if (n->port.ptt_pressed && n->port.audio.capture) {
        cJSON *ptt = object(n);
        string(n, ptt, "profile", PTT_PROFILE);
        string(n, ptt, "schema_sha256", PTT_SCHEMA_SHA256);
        add(n, ptt, "commands", cJSON_CreateStringArray((const char *[]){"ptt.arm"}, 1));
        add(n, limits, "ptt_io", ptt);
    }
    if (n->port.audio.playback || n->port.audio.capture) {
        cJSON *audio = object(n);
        string(n, audio, "profile", AUDIO_PROFILE);
        string(n, audio, "schema_sha256", AUDIO_SCHEMA_SHA256);
        const char *commands[2]; unsigned count = 0;
        if (n->port.audio.playback) commands[count++] = "audio.play";
        if (n->port.audio.capture) commands[count++] = "audio.capture";
        add(n, audio, "commands", cJSON_CreateStringArray(commands, count));
#if AUDIO_OUTPUT_ENABLE_GPIO < 0
        // Legacy v1 retains its complete declaration. C5 fingerprints fixed constants.
        string(n, audio, "format", "pcm_s16le_8000_mono");
        number(n, audio, "sample_rate_hz", AUDIO_SAMPLE_RATE);
        number(n, audio, "max_samples", AUDIO_MAX_SAMPLES);
        number(n, audio, "output_gain_numerator", 1);
        number(n, audio, "output_gain_denominator", AUDIO_OUTPUT_GAIN_DENOMINATOR);
        number(n, audio, "hardware_gain_db", AUDIO_HARDWARE_GAIN_DB);
        int pins[] = {AUDIO_OUTPUT_BCLK, AUDIO_OUTPUT_WS, AUDIO_OUTPUT_DIN};
        add(n, audio, "output_gpio", cJSON_CreateIntArray(pins, 3));
        int input_pins[] = {AUDIO_INPUT_BCLK, AUDIO_INPUT_WS, AUDIO_INPUT_SD};
        add(n, audio, "input_gpio", cJSON_CreateIntArray(input_pins, 3));
        string(n, audio, "input_slot", "left_24_msb_in_32");
        string(n, audio, "input_conversion", AUDIO_INPUT_CONVERSION);
        number(n, audio, "warmup_samples", AUDIO_WARMUP_SAMPLES);
        string(n, audio, "underflow_detection", "dma_callback_lateness");
#endif
        add(n, limits, "audio_io", audio);
    }
    add(n, o, "resource_limits", limits);
    number(n, o, "timestamp_resolution_us", 1);
    return o;
}
static cJSON *heap(node_control *n, const node_heap *h)
{
    if (!h->present)
        return cJSON_CreateNull();
    cJSON *o = object(n);
    number(n, o, "free_bytes", h->free_bytes);
    number(n, o, "minimum_free_bytes", h->minimum_free_bytes);
    number(n, o, "largest_free_bytes", h->largest_free_bytes);
    return o;
}
static codec_memory codec_memory_sample(node_control *n)
{
    codec_memory sample = {0};
    n->port.memory(n->port.context, &sample.internal, &sample.psram, &sample.allocation_failures);
    return sample;
}
static cJSON *codec_memory_record(node_control *n, const codec_memory *sample)
{
    cJSON *result = object(n);
    add(n, result, "internal", heap(n, &sample->internal));
    add(n, result, "psram", heap(n, &sample->psram));
    number(n, result, "allocation_failures", sample->allocation_failures);
    return result;
}
static size_t queued_bytes(const record_queue *q)
{
    size_t bytes = 0;
    for (unsigned i = 0; i < q->count; i++)
        bytes += q->slots[(q->head + i) % q->capacity].length;
    return bytes;
}
static cJSON *health(node_control *n)
{
    node_heap internal = {0}, psram = {0};
    uint32_t failures = 0;
    n->port.memory(n->port.context, &internal, &psram, &failures);
    cJSON *o = object(n), *memory = object(n), *buffers = object(n), *traffic = object(n);
    string(n, o, "node_role", n->role[0] ? n->role : NULL);
    string(n, o, "state", n->op.active ? "running" : rf_execution_state(&n->rf));
    string(n, o, "run_id", n->op.active && n->op.run_id[0] ? n->op.run_id : rf_execution_busy(&n->rf)?n->rf.plan.run:NULL);
    string(n, o, "operation_id", n->op.active ? n->op.id : (n->rf.phase==RF_PREPARING||n->rf.phase==RF_RUNNING)?n->rf.plan.operation:NULL);
    add_uptime(n, o);
    string(n, o, "reset_cause", n->port.reset_cause);
    bool configured = n->port.radio && n->port.radio->available && n->port.radio->configured;
    add(n, o, "radio", configured ? radio_config_radio(&n->port.radio->applied, n->port.radio->ldro_enabled) : cJSON_CreateNull());
    add(n, o, "link", configured ? radio_config_link(&n->link) : cJSON_CreateNull());
    number(n, o, "config_revision", n->config_revision);
    add(n, o, "capability_availability", capabilities(n, false));
    add(n, memory, "internal", heap(n, &internal));
    add(n, memory, "psram", heap(n, &psram));
    number(n, buffers, "serial_rx", n->used);
    number(n, buffers, "serial_tx_queued", queued_bytes(&n->replies) + queued_bytes(&n->events));
    number(n, buffers, "diagnostic", n->op.active && n->op.benchmark ? crypto_benchmark_bytes() : n->op.active && !n->op.audio ? n->op.bytes : 0);
    number(n, buffers, "artifacts_reserved", artifact_store_reserved_bytes(n->artifacts));
    add(n, memory, "buffers", buffers);
    number(n, memory, "allocation_failures", failures);
    add(n, o, "memory", memory);
    number(n, traffic, "rx_records", n->rx_records);
    number(n, traffic, "rx_oversized", n->oversized);
    number(n, traffic, "rx_json_rejected", n->rejected_json);
    number(n, traffic, "rx_envelope_rejected", n->rejected_envelope);
    number(n, traffic, "rx_backpressure", n->backpressure);
    number(n, traffic, "reply_drops", n->reply_drops);
    number(n, traffic, "link_losses", n->link_losses);
    number(n, traffic, "completed_operations", n->completed_operations);
    number(n, traffic, "operation_iterations", n->op.active ? n->op.completed : 0);
    add(n, o, "traffic", traffic);
    boolean(n, o, "security_ready", rf_execution_security_ready(&n->rf));
    string(n, o, "audio_state", n->op.active && n->op.waiting_ptt ? "waiting_ptt" : n->op.active && n->op.codec ? (n->op.codec_status.decoding ? "decoding" : "encoding") : n->op.active && n->op.audio ? (n->op.capture ? "capturing" : "playing") : (n->port.audio.playback || n->port.audio.capture) ? "idle" : "not_supported");
    number(n, o, "telemetry_drops", n->telemetry_drops);
    add(n, o, "last_error",
        error(n, n->error_code[0] ? n->error_code : NULL, n->error_message, NULL));
    string(n, o, "last_rx", NULL);
    return o;
}
static cJSON *hello(node_control *n)
{
    cJSON *o = object(n);
    string(n, o, "device_id", n->port.device_id);
    string(n, o, "boot_id", n->port.boot_id);
    string(n, o, "board_model", "Heltec WiFi LoRa 32 V4");
    string(n, o, "board_revision", NULL); // Printed revision still needs observation.
    string(n, o, "chip_model", "ESP32-S3");
    string(n, o, "firmware_version", n->port.firmware_version);
    string(n, o, "firmware_commit", NULL);
    string(n, o, "firmware_build_id", n->port.firmware_build_id);
    string(n, o, "idf_version", n->port.idf_version);
    string(n, o, "board_manifest_hash", n->port.board_manifest_hash);
    string(n, o, "provenance", "hardware");
    cJSON *versions = cJSON_CreateIntArray((int[]){2}, 1);
    add(n, o, "supported_wire_versions", versions);
    string(n, o, "contract_version", "2.0.0");
    string(n, o, "schema_sha256", n->port.schema_sha256);
    add(n, o, "capabilities", capabilities(n, true));
    boolean(n, o, "claimed", n->owner[0] != 0);
    string(n, o, "state", n->op.active ? "running" : rf_execution_state(&n->rf));
    return o;
}
static bool emit(node_control *n, const char *name, cJSON *data, const char *run_id)
{
    uint64_t sequence = ++n->event_sequence;
    cJSON *o = object(n);
    number(n, o, "v", 2);
    string(n, o, "kind", "event");
    string(n, o, "device_id", n->port.device_id);
    string(n, o, "boot_id", n->port.boot_id);
    string(n, o, "node_role", n->role[0] ? n->role : NULL);
    number(n, o, "event_seq", sequence);
    add_uptime(n, o);
    string(n, o, "run_id", run_id);
    string(n, o, "name", name);
    add(n, o, "data", data);
    if (!encode(n, o) || !enqueue(&n->events, n->encoded)) { n->telemetry_drops++; return false; }
    return true;
}
static void remember_error(node_control *n, const char *code, const char *message)
{
    snprintf(n->error_code, sizeof(n->error_code), "%s", code);
    snprintf(n->error_message, sizeof(n->error_message), "%s", message);
}
static const char *const benchmark_paths[] = {"encrypt", "decrypt", "invalid_tag", "copy"};
static const char *const benchmark_phases[] = {"first_call", "warmup", "timed"};
static bool benchmark_page(node_control *n)
{
    const crypto_benchmark_page *page = crypto_benchmark_pending(n->op.crypto);
    if (!page) return true;
    cJSON *data = object(n), *samples = cJSON_CreateArray();
    string(n, data, "operation_id", n->op.id);
    string(n, data, "path", benchmark_paths[page->path]);
    string(n, data, "phase", benchmark_phases[page->phase]);
    number(n, data, "first_index", page->first_index);
    number(n, data, "page_index", crypto_benchmark_progress(n->op.crypto).pages_emitted);
    number(n, data, "payload_bytes", n->op.bytes);
    for (unsigned i = 0; i < page->count; i++) {
        cJSON *sample = cJSON_CreateArray();
        if (!sample || !cJSON_AddItemToArray(sample, cJSON_CreateNumber(page->samples[i].start_us)) ||
            !cJSON_AddItemToArray(sample, cJSON_CreateNumber(page->samples[i].end_us)) ||
            !cJSON_AddItemToArray(sample, cJSON_CreateBool(page->samples[i].checked)) ||
            !cJSON_AddItemToArray(samples, sample)) { cJSON_Delete(sample); n->oom = true; break; }
    }
    add(n, data, "samples", samples);
    if (!emit(n, "crypto.benchmark", data, n->op.run_id[0] ? n->op.run_id : NULL)) return false;
    crypto_benchmark_ack(n->op.crypto);
    return true;
}
static void benchmark_result(node_control *n, cJSON *result)
{
    operation *op = &n->op;
    string(n, result, "kind", "crypto_benchmark");
    string(n, result, "profile", CRYPTO_BENCH_PROFILE);
    string(n, result, "schema_sha256", CRYPTO_BENCH_SCHEMA_SHA256);
    string(n, result, "vector_sha256", CRYPTO_BENCH_VECTOR_SHA256);
    number(n, result, "payload_bytes", op->bytes);
    number(n, result, "iterations_requested", op->iterations);
    number(n, result, "pages_emitted", op->crypto_status.pages_emitted);
    number(n, result, "samples_lost", op->crypto_status.samples_lost);
    boolean(n, result, "checked_complete", op->crypto_status.finished && !op->crypto_status.failed && !op->crypto_status.samples_lost);
    cJSON *counts = object(n);
    for (unsigned path = 0; path < 4; path++) {
        cJSON *phases = object(n);
        for (unsigned phase = 0; phase < 3; phase++)
            number(n, phases, benchmark_phases[phase], op->crypto_status.checked[path][phase]);
        add(n, counts, benchmark_paths[path], phases);
    }
    add(n, result, "checked_counts", counts);
    string(n, result, "implementation", "PSA_GCM_MbedTLS_4.1.0_TFPSA_1.1.0");
    string(n, result, "timer", "platform_monotonic_us");
    number(n, result, "timestamp_resolution_us", 1);
    number(n, result, "configured_cpu_frequency_mhz", n->port.cpu_frequency_mhz);
    boolean(n, result, "dynamic_frequency_enabled", n->port.dynamic_frequency);
    boolean(n, result, "hardware_aes_configured", n->port.hardware_aes);
    string(n, result, "buffer_policy", "fixed_nonoverlap_215B_output_16_sample_page");
    string(n, result, "measurement", "one_shot_PSA_call_including_provider_internal_work");
    string(n, result, "first_call_scope", "first_per_path_in_this_batch_not_cold_boot");
    string(n, result, "copy_baseline", "memcpy_payload_plus_16_tag_bytes_no_authentication");
    boolean(n, result, "public_vector_material_only", true);
}
static cJSON *manifest(node_control *n, const artifact_manifest *m);
static void codec_result(node_control *n, cJSON *result)
{
    operation *op = &n->op;
    codec_clip_status *state = &op->codec_status;
    string(n, result, "kind", state->decoding ? "audio_decode" : "audio_encode");
    string(n, result, "codec", "codec2_3200_v1");
    string(n, result, "source_artifact_id", state->source_id);
    string(n, result, "source_sha256", state->source_sha256);
    string(n, result, "artifact_id", state->output_id);
    if (state->decoding) {
        number(n, result, "sample_count", state->input_samples);
        number(n, result, "samples_completed", state->samples_completed);
        number(n, result, "decoded_bytes", state->samples_completed * 2);
        number(n, result, "trimmed_samples", state->padded_samples);
        cJSON *memory = object(n);
        string(n, memory, "scope", "platform_heap_snapshots_not_peak");
        add(n, memory, "before", codec_memory_record(n, &op->codec_before));
        add(n, memory, "ready", codec_memory_record(n, &op->codec_ready));
        add(n, memory, "after", codec_memory_record(n, &op->codec_after));
        add(n, result, "memory", memory);
    } else {
        number(n, result, "input_samples", state->input_samples);
        number(n, result, "encoded_bytes", state->encoded_bytes);
        number(n, result, "padded_samples", state->padded_samples);
    }
    number(n, result, "frame_count", state->frame_count);
    number(n, result, "frames_completed", state->frames_completed);
    number(n, result, "setup_us", state->setup_us);
    number(n, result, "conversion_us", state->conversion_us);
    number(n, result, "codec_us", state->codec_us);
    number(n, result, "finalize_us", state->finalize_us);
    number(n, result, "started_us", op->started);
    number(n, result, "finished_us", op->finished);
    const artifact_manifest *m = state->complete ? artifact_store_find(n->artifacts, state->output_id) : NULL;
    add(n, result, "artifact", m ? manifest(n, m) : cJSON_CreateNull());
}
static void finish_operation(node_control *n, const char *status, const char *code,
                             const char *message)
{
    if (!n->op.active)
        return;
    operation *op = &n->op;
    if (op->active) memory_observer_leave_stage(&n->memory_watch);
    char audio_error[161];
    if (op->codec) {
        op->codec_status = codec_clip_progress(op->clip);
        codec_clip_destroy(&op->clip);
        if (op->codec_status.decoding) op->codec_after = codec_memory_sample(n);
    } else if (op->benchmark) {
        unsigned lost = 0;
        const crypto_benchmark_page *page = crypto_benchmark_pending(op->crypto);
        if (page && !benchmark_page(n)) lost = page->count;
        op->crypto_status = crypto_benchmark_progress(op->crypto);
        op->crypto_status.samples_lost += lost;
        if (!crypto_benchmark_destroy(&op->crypto)) {
            op->crypto_status.failed = true;
            status = "failed"; code = "INTERNAL_ERROR"; message = "Benchmark key retirement failed";
        }
        if (code) op->crypto_status.failed = true;
    }
    if (op->audio) {
        if (!op->waiting_ptt) {
            n->port.audio.stop(n->port.context);
            n->port.audio.poll(n->port.context, &op->audio_progress);
        }
        if (op->capture) {
            if (eq(status, "completed") && !code) {
                if (artifact_store_capture_finish(n->artifacts, op->artifact_id, op->audio_progress.samples,
                    n->port.sha256, n->port.context) != ARTIFACT_OK) {
                    status = "failed"; code = "INTERNAL_ERROR"; message = "Capture hash/commit failed";
                }
            }
            if (!eq(status, "completed") || code) artifact_store_delete(n->artifacts, op->artifact_id);
        } else artifact_store_release(n->artifacts, op->artifact_id);
        if (code) {
            snprintf(audio_error, sizeof(audio_error), "%.75s; samples=%" PRIu32 " DMA_frames=%" PRIu32 " underflows=%" PRIu32, message,
                op->audio_progress.samples, op->audio_progress.dma_frames, op->audio_progress.underflows);
            message = audio_error;
        }
    } else if (op->buffer) n->port.deallocate(n->port.context, op->buffer);
    op->buffer = NULL;
    op->active = false;
    op->finished = now(n);
    snprintf(n->last_operation, sizeof(n->last_operation), "%s", op->id);
    if (eq(status, "completed"))
        n->completed_operations++;
    if (code)
        remember_error(n, code, message);
    n->oom = false;
    cJSON *data = object(n), *result = code && !op->benchmark && !op->codec ? cJSON_CreateNull() : object(n);
    if (!code || op->benchmark || op->codec) {
        if (op->codec) codec_result(n, result);
        else if (op->benchmark) benchmark_result(n, result);
        else if (op->audio) {
            string(n, result, "kind", op->capture ? "audio.capture" : "audio.play");
            if (op->ptt_trigger) string(n, result, "trigger", "host_armed_ptt");
            string(n, result, "artifact_id", op->artifact_id);
            number(n, result, "sample_rate_hz", AUDIO_SAMPLE_RATE);
            number(n, result, "samples_requested", op->bytes / 2);
            number(n, result, "samples_completed", op->audio_progress.samples);
            number(n, result, "dma_frames", op->audio_progress.dma_frames);
            number(n, result, "underflows", op->audio_progress.underflows);
            boolean(n, result, "dma_completed", op->audio_progress.done);
            number(n, result, "output_gain_numerator", 1);
            number(n, result, "output_gain_denominator", AUDIO_OUTPUT_GAIN_DENOMINATOR);
            number(n, result, "software_gain_db", AUDIO_SOFTWARE_GAIN_DB);
            number(n, result, "hardware_gain_db", AUDIO_HARDWARE_GAIN_DB);
            boolean(n, result, "heard_verified", false);
            if (!op->ptt_trigger) {
                string(n, result, "timing_scope", "node_audio_operation_v1");
                number(n, result, "started_us", op->started);
                number(n, result, "finished_us", op->finished);
            }
            if (op->capture) {
                number(n, result, "raw_left_nonzero_samples", op->audio_progress.raw_left_nonzero);
                number(n, result, "raw_right_nonzero_samples", op->audio_progress.raw_right_nonzero);
                number(n, result, "raw_left_or", op->audio_progress.raw_left_or);
                number(n, result, "raw_right_or", op->audio_progress.raw_right_or);
                if (op->audio_progress.pin_reads) {
                    number(n, result, "pin_reads", op->audio_progress.pin_reads);
                    number(n, result, "sck_transitions", op->audio_progress.sck_transitions);
                    number(n, result, "ws_transitions", op->audio_progress.ws_transitions);
                    number(n, result, "sd_transitions", op->audio_progress.sd_transitions);
                    number(n, result, "sd_low_reads", op->audio_progress.sd_low_reads);
                }
                number(n, result, "overflows", op->audio_progress.underflows);
                number(n, result, "input_gain_numerator", AUDIO_INPUT_GAIN);
                number(n, result, "input_gain_denominator", 1);
                number(n, result, "warmup_samples", AUDIO_WARMUP_SAMPLES);
                string(n, result, "input_conversion", AUDIO_INPUT_CONVERSION);
                const artifact_manifest *m = artifact_store_find(n->artifacts, op->artifact_id);
                add(n, result, "artifact", m ? manifest(n, m) : cJSON_CreateNull());
            }
        } else {
        string(n, result, "kind", "memory_probe");
        number(n, result, "iterations_completed", op->completed);
        number(n, result, "payload_bytes", op->bytes);
        number(n, result, "verified_bytes", (uint64_t)op->completed * op->bytes);
        }
        bool timed_operation = op->codec || (op->audio && !op->ptt_trigger);
        number(n, result, "duration_us", (timed_operation ? op->finished : now(n)) - op->started);
        string(n, result, "stop_reason", message);
    }
    string(n, data, "operation_id", op->id);
    string(n, data, "status", status);
    add(n, data, "result", result);
    add(n, data, "error", error(n, code, message, NULL));
    emit(n, "operation.result", data, op->run_id[0] ? op->run_id : NULL);
}
static bool clock_id_is(const clock_identifier *id, const char *expected)
{
    static const char digits[] = "0123456789abcdef";
    char uuid_text[37];
    unsigned at = 0;
    for (unsigned i = 0; i < sizeof(id->bytes); ++i) {
        if (i == 4 || i == 6 || i == 8 || i == 10)
            uuid_text[at++] = '-';
        uuid_text[at++] = digits[id->bytes[i] >> 4];
        uuid_text[at++] = digits[id->bytes[i] & 15];
    }
    uuid_text[at] = 0;
    return eq(uuid_text, expected);
}

static bool clock_lease_owns(void *context, const clock_control_scope *s)
{
    node_control *n = context;
    int64_t current = now(n);
    if (!n->linked || !n->owner[0] || current < 0 ||
        current >= n->lease_until || !clock_id_is(&s->owner_id, n->owner) ||
        (s->role != CLOCK_ROLE_A && s->role != CLOCK_ROLE_B) ||
        !eq(n->role, s->role == CLOCK_ROLE_A ? "A" : "B") ||
        s->config_revision != n->config_revision || s->session_id != n->rf.plan.session)
        return false;
    const clock_endpoint *local = s->role == CLOCK_ROLE_A ? &s->a : &s->b;
    const clock_endpoint *peer = s->role == CLOCK_ROLE_A ? &s->b : &s->a;
    if (!memchr(local->device_id, 0, sizeof(local->device_id)) ||
        !memchr(local->boot_id, 0, sizeof(local->boot_id)) ||
        !memchr(peer->device_id, 0, sizeof(peer->device_id)) ||
        !memchr(peer->boot_id, 0, sizeof(peer->boot_id)) ||
        !eq(local->device_id, n->port.device_id) || !eq(local->boot_id, n->port.boot_id))
        return false;
    if (s->session_id &&
        (!n->port.radio || !n->port.radio->available || !n->port.radio->configured ||
         !n->config_revision ||
         (n->rf.phase != RF_IDLE && n->rf.plan.revision != n->config_revision) ||
         !clock_id_is(&s->run_id, n->rf.plan.run) || !eq(n->rf.plan.owner, n->owner) ||
         n->rf.plan.role != (unsigned)s->role + 1 || !eq(n->rf.plan.peer_device, peer->device_id) ||
         !eq(n->rf.plan.peer_boot, peer->boot_id)))
        return false;
    return true;
}

static bool clock_scope_current(node_control *n, clock_control *control,
                                const clock_control_scope *s)
{
    return control && control->port.owned && clock_lease_owns(n, s) &&
           control->port.owned(control->port.context, s);
}

static bool clock_current(node_control *n)
{
    return !n->clock.retiring && clock_scope_current(n, n->clock.control, &n->clock.scope);
}

#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
static int64_t consumer_clock_tick(void *context, const char *calibration, int64_t window_end_us)
{
    node_control *n = context;
    clock_mapping mapping;
    if (!production_clock_available(n) || n->clock.control != n->clock.production ||
        n->clock.interrupted || !clock_current(n) ||
        !n->clock.scope.session_id || !clock_id_is(&n->clock.scope.calibration_id, calibration) ||
        window_end_us > n->clock.scope.deadline_local_us ||
        !clock_control_mapping(n->clock.control, &n->clock.scope, &mapping))
        return -1;
    int64_t observed = now(n);
    return observed <= mapping.valid_until_local_us ? observed : -1;
}
#endif

bool node_control_prepare_clock(node_control *n, clock_control *control,
                                const clock_control_scope *s, node_clock_peer_receipt peer,
                                void *peer_context)
{
    if (!n || !s || n->clock.control || n->clock.epoch == UINT32_MAX ||
        !clock_scope_current(n, control, s) || !control->port.now_us || control->input_bound ||
        control->source_bound || control->cleanup_pending ||
        (control->state != CLOCK_UNARMED && !control->owner_retired) ||
        s->deadline_local_us <= now(n) || s->deadline_local_us > INT64_C(9007199254740991))
        return false;
    n->clock.epoch++;
    n->clock.control = control;
    n->clock.scope = *s;
    n->clock.peer = peer;
    n->clock.peer_context = peer_context;
    n->clock.interrupted = n->clock.retiring = false;
    return true;
}

bool node_control_unbind_clock(node_control *n)
{
    if (!n || !n->clock.control)
        return true;
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
    rf_execution_consumer_fence(&n->rf);
#endif
    n->clock.retiring = true;
#ifdef LORALAB_CLOCK_LOAD_ENABLED
    bool load_fenced = clock_load_stop(&n->clock.load, now(n));
#endif
    if (!clock_control_unlink(n->clock.control))
        return false;
#ifdef LORALAB_CLOCK_LOAD_ENABLED
    if (!load_fenced)
        return false;
    n->clock.load = (clock_load){0};
#endif
    n->clock.control = NULL;
    n->clock.peer = NULL;
    n->clock.peer_context = NULL;
    n->clock.peer_expires_us = 0;
    memset(&n->clock.relayed_peer, 0, sizeof(n->clock.relayed_peer));
    memset(&n->clock.scope, 0, sizeof(n->clock.scope));
    return true;
}

static bool clock_record_current(node_control *n, uint32_t epoch, clock_record_check check,
                                 uint32_t pulse)
{
    if (!epoch || n->clock.epoch != epoch || !clock_current(n))
        return false;
    // A scoped error can describe a new preparation while its reused controller still
    // retains a previous epoch. It never contains the retired epoch's result data.
    if (check == CLOCK_RECORD_ERROR || check == CLOCK_RECORD_INDETERMINATE)
        return true;
    if (n->clock.interrupted)
        return false;
    if (check == CLOCK_RECORD_PREPARE)
        return now(n) < n->clock.scope.deadline_local_us;
    if (check == CLOCK_RECORD_PEER)
        return n->clock.peer_expires_us > now(n);
    if (check == CLOCK_RECORD_LOAD)
        return n->clock.control == n->clock.production;
    clock_control *c = n->clock.control;
    clock_control_tick(c);
    if (c->owner_retired)
        return false;
    if (check == CLOCK_RECORD_RECEIPT) {
        clock_arm_receipt armed;
        return clock_control_armed(c, &n->clock.scope, &armed);
    }
    if (check == CLOCK_RECORD_MAPPING) {
        clock_mapping m;
        return clock_control_mapping(c, &n->clock.scope, &m) && m.pulse_index == pulse;
    }
    return true;
}

static bool enqueue_clock(node_control *n, const char *wire, uint32_t epoch,
                          clock_record_check check, uint32_t pulse)
{
    if (!enqueue(&n->replies, wire))
        return false;
    record_queue *q = &n->replies;
    record *r = &q->slots[(q->head + q->count - 1) % q->capacity];
    r->clock_epoch = epoch;
    r->clock_check = check;
    r->clock_pulse = pulse;
    return true;
}

static void lose_owner(node_control *n, const char *reason)
{
    node_control_unbind_clock(n);
    memory_observer_stop(&n->memory_watch, reason);
    finish_operation(n, "cancelled", NULL, reason);
    rf_execution_abort(&n->rf,"peer_failure",true);
    artifact_store_release_owner(n->artifacts, n->owner);
    n->owner[0] = n->role[0] = 0;
    n->lease_until = 0;
    if (!n->dispatching && n->used) {
        wipe_bytes(n->line, sizeof(n->line));
        n->used = 0;
        n->discard = true; // Discard the rest of this interrupted record through LF.
    }
    memset(n->cache, 0, sizeof(n->cache));
    n->cache_next = 0;
}
static client_watermark *watermark(node_control *n, const char *client, bool reserve)
{
    client_watermark *empty = NULL;
    for (unsigned i = 0; i < 16; i++) {
        if (eq(n->clients[i].client, client))
            return &n->clients[i];
        if (!n->clients[i].client[0] && !empty)
            empty = &n->clients[i];
    }
    return reserve ? empty : NULL;
}
static bool known_unavailable(const char *name)
{
    static const char *const commands[] = {
        "session.open",    "session.close", "config.set",    "run.prepare",     "run.arm",
        "run.start",       "run.stop",      "run.summary",
        "audio.capture",
        "audio.encode",    "audio.decode",  "audio.play",    "fault.set",       "fault.fire",
        "clock.arm",       "clock.emit",    "clock.install", "clock.stop"};
    for (size_t i = 0; i < sizeof(commands) / sizeof(commands[0]); i++)
        if (eq(name, commands[i]))
            return true;
    return false;
}

static bool artifact_command(const char *name)
{
    return eq(name, "artifact.begin") || eq(name, "artifact.list") || eq(name, "artifact.delete") ||
           eq(name, "artifact.put") || eq(name, "artifact.commit") || eq(name, "artifact.get");
}
static const char *artifact_error(artifact_status status)
{
    static const char *const codes[] = {NULL, "INVALID_ARGUMENT", "RESOURCE_LIMIT",
        "ALLOCATION_FAILED", "ARTIFACT_NOT_FOUND", "INVALID_STATE", "BUSY",
        "OFFSET_MISMATCH", "CHECKSUM_MISMATCH", "INTERNAL_ERROR"};
    return codes[status];
}
static cJSON *manifest(node_control *n, const artifact_manifest *m)
{
    cJSON *o = object(n);
    string(n, o, "artifact_id", m->artifact_id);
    string(n, o, "kind", m->kind);
    string(n, o, "format", m->format);
    string(n, o, "sha256", m->sha256);
    number(n, o, "length_bytes", m->length_bytes);
    number(n, o, "next_offset", m->next_offset);
    const char *const states[] = {"uploading", "failed", "committed"};
    string(n, o, "state", states[m->state]);
    boolean(n, o, "in_use", m->in_use);
    bool encoded = eq(m->format, "codec2_3200_v1");
    string(n, o, "codec", encoded ? "codec2_3200_v1" : NULL);
    if (encoded) number(n, o, "frame_count", m->frame_count);
    else string(n, o, "frame_count", NULL);
    string(n, o, "source_artifact_id", m->source_artifact_id[0] ? m->source_artifact_id : NULL);
    if (eq(m->format, "pcm_s16le_8000_mono")) {
        number(n, o, "sample_rate_hz", 8000);
        number(n, o, "sample_count", m->length_bytes / 2);
    } else if (encoded) {
        number(n, o, "sample_rate_hz", 8000);
        number(n, o, "sample_count", m->sample_count);
    } else {
        string(n, o, "sample_rate_hz", NULL);
        string(n, o, "sample_count", NULL);
    }
    return o;
}
static cJSON *artifact_list(node_control *n)
{
    cJSON *o = object(n), *files = cJSON_CreateArray();
    if (!files)
        n->oom = true;
    for (unsigned i = 0; i < ARTIFACT_SLOTS; i++) {
        const artifact_manifest *m = artifact_store_at(n->artifacts, i);
        if (m) {
            cJSON *entry = manifest(n, m);
            if (!files || !entry || !cJSON_AddItemToArray(files, entry)) {
                cJSON_Delete(entry);
                n->oom = true;
            }
        }
    }
    add(n, o, "artifacts", files);
    return o;
}

typedef struct {
    node_control *node;
    const cJSON *cmd;
    uint32_t sequence, epoch;
    cached_reply *reservation;
} clock_dispatch;

static bool publish_clock(void *context, clock_command_status status, const cJSON *body)
{
    clock_dispatch *d = context;
    node_control *n = d->node;
    cJSON *copy = body ? cJSON_Duplicate(body, true) : NULL;
    if (body && !copy)
        return false;
    clock_wire_error e = clock_wire_error_for(status);
    cJSON *reply = command_reply(n, d->cmd, d->sequence, copy, e.code, e.message, e.field);
    if (!encode(n, reply) ||
        (d->reservation && strlen(n->encoded) >= sizeof(d->reservation->reply)))
        return false;
    const char *name = text(d->cmd, "name");
    clock_record_check check = status == CLOCK_COMMAND_OK ? CLOCK_RECORD_NORMAL : CLOCK_RECORD_ERROR;
    uint32_t pulse = 0;
    if (status == CLOCK_COMMAND_OK && eq(name, "clock.receipt"))
        check = CLOCK_RECORD_RECEIPT;
    if (status == CLOCK_COMMAND_OK && eq(name, "clock.lookup")) {
        check = CLOCK_RECORD_MAPPING;
        pulse = n->clock.control->mapping.pulse_index;
    }
    if (!clock_record_current(n, d->epoch, check, pulse) ||
        !enqueue_clock(n, n->encoded, d->epoch, check, pulse))
        return false;
    if (d->reservation) {
        strcpy(d->reservation->reply, n->encoded);
        d->reservation->clock_check = check;
    }
    return true;
}

// The normal envelope, sequence, current owner, boot, fingerprint and reply space have been
// checked before entry. An exact mutation reserves a correlated outcome before any port action.
static void dispatch_clock(node_control *n, const cJSON *cmd, uint32_t seq, const uint8_t hash[32],
                           client_watermark *mark, clock_wire_access access)
{
    n->oom = false;
    clock_dispatch d = {.node = n, .cmd = cmd, .sequence = seq, .epoch = n->clock.epoch};
    if (access == CLOCK_WIRE_MUTATION) {
        cJSON *unknown =
            command_reply(n, cmd, seq, NULL, "IO_ERROR",
                          "Clock reply unavailable; reconcile capture and cleanup", NULL);
        if (!encode(n, unknown) || strlen(n->encoded) >= sizeof(n->cache[0].reply)) {
            n->reply_drops++;
            return;
        }
        d.reservation = &n->cache[n->cache_next++ % NODE_CACHE_SLOTS];
        *d.reservation = (cached_reply){
            .valid = true, .sequence = seq, .clock_epoch = d.epoch, .clock_check = CLOCK_RECORD_INDETERMINATE};
        memcpy(d.reservation->hash, hash, sizeof(d.reservation->hash));
        snprintf(d.reservation->client, sizeof(d.reservation->client), "%s", n->owner);
        snprintf(d.reservation->command, sizeof(d.reservation->command), "%s",
                 text(cmd, "command_id"));
        strcpy(d.reservation->reply, n->encoded);
    }
    mark->sequence = seq;
    clock_arm_receipt peer;
    bool has_peer = eq(text(cmd, "name"), "clock.emit") && n->clock.peer &&
                    n->clock.peer(n->clock.peer_context, &n->clock.scope, &peer);
    clock_wire_authority auth = {.lease_owner = &n->clock.scope.owner_id,
                                 .prepared = &n->clock.scope,
                                 .peer_receipt = has_peer ? &peer : NULL};
    clock_wire_outcome outcome = {.status = CLOCK_COMMAND_NOT_OWNER};
    if (clock_current(n))
        outcome = clock_command_wire(n->clock.control, &auth, cmd, publish_clock, &d);
    else
        outcome.output_failed = true;
    if (!outcome.output_failed)
        return;
    // Reads may have drained indexes, which are replayable from retained history. A failed
    // mutation delivery must synchronously fence both ports and leave one definitive retry fence.
    n->reply_drops++;
    n->diagnostics_pending++;
    if (!clock_current(n)) {
        node_control_unbind_clock(n);
        return;
    }
    if (d.reservation) {
        if (outcome.dispatched) {
            n->clock.interrupted = true;
            clock_control_unlink(n->clock.control);
        }
        enqueue_clock(n, d.reservation->reply, d.epoch, CLOCK_RECORD_INDETERMINATE, 0);
    }
}

static bool relayed_peer(void *context, const clock_control_scope *scope,
                         clock_arm_receipt *out)
{
    node_control *n = context;
    const int64_t expires = n->clock.peer_expires_us;
    n->clock.peer_expires_us = 0; // An emit attempt consumes the permit.
    if (scope != &n->clock.scope || expires <= now(n))
        return false;
    *out = n->clock.relayed_peer;
    return true;
}

static bool bootstrap_can_prepare(node_control *n, const clock_control_scope *scope)
{
    clock_control *c = n->clock.production;
    if (!c || (n->clock.control && n->clock.control != c) ||
        !rf_execution_security_ready(&n->rf) || !clock_lease_owns(n, scope) ||
        n->clock.epoch == UINT32_MAX)
        return false;
    const int64_t current = now(n);
    if (scope->deadline_local_us <= current ||
        scope->deadline_local_us - current > NODE_CLOCK_MAX_CAPTURE_US)
        return false;
    clock_control_report state = clock_control_snapshot(c);
    if (state.cleanup_pending || state.input_bound || state.source_bound || state.unread)
        return false;
    if (state.state == CLOCK_UNARMED)
        return true; // A lost prepare reply cannot have armed a peripheral.
    return memcmp(c->arm.scope.calibration_id.bytes, scope->calibration_id.bytes, 16) &&
           memcmp(c->arm.scope.a.capture_id.bytes, scope->a.capture_id.bytes, 16) &&
           memcmp(c->arm.scope.b.capture_id.bytes, scope->b.capture_id.bytes, 16);
}

static void dispatch_bootstrap(node_control *n, const cJSON *cmd, uint32_t sequence,
                               const uint8_t hash[32], client_watermark *mark)
{
    const bool preparing = eq(text(cmd, "name"), "clock.prepare");
    const cJSON *args = item(cmd, "args");
    const char *code = NULL;
    clock_control_scope next;
    clock_arm_receipt peer = {0}, local;
    cJSON *result = NULL;
    int64_t expires = 0;
    n->oom = false;
    if (!mark || !n->clock.production)
        code = "MISSING_CAPABILITY";
    else if (preparing) {
        const char *const fields[] = {"epoch"};
        if (!exact_keys(args, fields, 1) ||
            !clock_wire_parse_epoch(item(args, "epoch"), n->owner, &next) ||
            !clock_id_is(&next.run_id, text(cmd, "run_id")))
            code = "INVALID_ARGUMENT";
        else if (!bootstrap_can_prepare(n, &next))
            code = "INVALID_STATE";
        else {
            result = object(n);
            add(n, result, "epoch", clock_wire_epoch(&next));
            string(n, result, "capture_method", "isr_timestamp");
        }
    } else {
        const char *const fields[] = {"receipt", "peer_client_id"};
        if (!n->clock.control || !clock_current(n) || !rf_execution_security_ready(&n->rf) ||
            !clock_id_is(&n->clock.scope.run_id, text(cmd, "run_id")))
            code = "INVALID_STATE";
        else if (!exact_keys(args, fields, 2) ||
                 !clock_wire_parse_peer(item(args, "receipt"), text(args, "peer_client_id"),
                                        &n->clock.scope, &peer))
            code = "INVALID_ARGUMENT";
        else if (!clock_control_armed(n->clock.control, &n->clock.scope, &local) ||
                 n->clock.control->source_bound || peer.count != local.count ||
                 peer.interval_us != local.interval_us || n->clock.peer_expires_us > now(n))
            code = "INVALID_STATE";
        else {
            expires = now(n) + NODE_CLOCK_PEER_TTL_US;
            result = object(n);
            const cJSON *epoch = item(item(args, "receipt"), "epoch");
            string(n, result, "calibration_id", text(epoch, "calibration_id"));
            string(n, result, "peer_capture_id", text(item(epoch, "b"), "capture_id"));
            number(n, result, "expires_local_us", expires);
        }
    }
    if (!encode(n, command_reply(n, cmd, sequence, result, code,
                                 code ? "Clock bootstrap rejected for this owner or state" : NULL,
                                 NULL)) || strlen(n->encoded) >= sizeof(n->cache[0].reply)) {
        n->reply_drops++;
        return;
    }
    if (mark)
        mark->sequence = sequence;
    if (code) {
        send_reply(n, n->encoded);
        return;
    }
    if (preparing &&
        (!node_control_unbind_clock(n) ||
         !node_control_prepare_clock(n, n->clock.production, &next, relayed_peer, n))) {
        if (encode(n, command_reply(n, cmd, sequence, NULL, "IO_ERROR",
                                    "Clock preparation reconciliation required", NULL)))
            send_reply(n, n->encoded);
        else
            n->reply_drops++;
        return;
    }
    if (!preparing) {
        n->clock.relayed_peer = peer;
        n->clock.peer_expires_us = expires;
    }
    const clock_record_check check = preparing ? CLOCK_RECORD_PREPARE : CLOCK_RECORD_PEER;
    cached_reply *cached = &n->cache[n->cache_next++ % NODE_CACHE_SLOTS];
    *cached = (cached_reply){
        .valid = true, .sequence = sequence, .clock_epoch = n->clock.epoch, .clock_check = check};
    memcpy(cached->hash, hash, sizeof(cached->hash));
    snprintf(cached->client, sizeof(cached->client), "%s", n->owner);
    snprintf(cached->command, sizeof(cached->command), "%s", text(cmd, "command_id"));
    strcpy(cached->reply, n->encoded);
    if (!enqueue_clock(n, n->encoded, n->clock.epoch, check, 0)) {
        n->reply_drops++;
        node_control_unbind_clock(n);
    }
}

#ifdef LORALAB_CLOCK_LOAD_ENABLED
static bool clock_load_command(const char *name)
{
    return eq(name, "clock.load.start") || eq(name, "clock.load.page") ||
           eq(name, "clock.load.stop");
}

static bool load_profile_hash(const char *text, uint8_t out[32])
{
    if (!text || strlen(text) != 64)
        return false;
    for (unsigned i = 0; i < 32; i++) {
        const char *digits = "0123456789abcdef";
        const char *high = strchr(digits, text[i * 2]);
        const char *low = strchr(digits, text[i * 2 + 1]);
        if (!high || !low)
            return false;
        out[i] = (uint8_t)(((high - digits) << 4) | (low - digits));
    }
    return true;
}

static cJSON *load_status(node_control *n)
{
    static const char *const states[] = {NULL, "running", "stopped", "failed"};
    const clock_load *load = &n->clock.load;
    cJSON *result = object(n);
    string(n, result, "state", states[load->state]);
    number(n, result, "deadline_local_us", load->deadline);
    number(n, result, "started_local_us", load->started);
    if (load->state == CLOCK_LOAD_RUNNING)
        add(n, result, "terminal_local_us", cJSON_CreateNull());
    else
        number(n, result, "terminal_local_us", load->terminal);
    number(n, result, "recorded", load->produced);
    number(n, result, "checked_calls", load->produced * CLOCK_LOAD_CALLS);
    boolean(n, result, "cleanup_pending", load->state != CLOCK_LOAD_RUNNING && load->worker);
    return result;
}

static void dispatch_clock_load(node_control *n, const cJSON *cmd, uint32_t sequence,
                               client_watermark *mark)
{
    const cJSON *args = item(cmd, "args");
    const char *name = text(cmd, "name");
    const char *calibration = text(args, "calibration_id");
    const char *profile = text(args, "profile_sha256");
    const bool starting = eq(name, "clock.load.start"), paging = eq(name, "clock.load.page");
    const char *const fields[] = {"calibration_id", "profile_sha256", "first_index", "limit"};
    clock_load *load = &n->clock.load;
    const char *code = NULL;
    uint8_t hash[32];
    uint32_t first = 0, next = 0;
    cJSON *result = NULL;
    n->oom = false;
    if (!mark || !n->clock.production || !n->clock.control || !clock_current(n) ||
        !clock_id_is(&n->clock.scope.run_id, text(cmd, "run_id")))
        code = "INVALID_STATE";
    else if (!exact_keys(args, fields, paging ? 4 : 2) || !calibration ||
             !clock_id_is(&n->clock.scope.calibration_id, calibration) ||
             !eq(profile, TIME02_CLOCK_LOAD_PROFILE_SHA256) ||
             !load_profile_hash(profile, hash))
        code = "INVALID_ARGUMENT";
    else if (starting) {
        clock_control_report state = clock_control_snapshot(n->clock.control);
        if (n->op.active || state.input_bound || state.source_bound ||
            !rf_execution_security_ready(&n->rf) || load->state != CLOCK_LOAD_IDLE)
            code = "INVALID_STATE";
        else if (!clock_load_start(load, now(n), n->clock.scope.deadline_local_us, hash,
                                   n->port.context, n->port.now_us))
            code = "IO_ERROR";
    } else if (load->state == CLOCK_LOAD_IDLE || memcmp(load->profile, hash, sizeof(hash))) {
        code = "INVALID_STATE";
    } else if (paging) {
        const cJSON *cursor = item(args, "first_index"), *limit = item(args, "limit");
        if (!uint32_value(cursor, 0, load->produced) ||
            !uint32_value(limit, 1, CLOCK_LOAD_PAGE))
            code = "INVALID_ARGUMENT";
        else {
            first = (uint32_t)cursor->valuedouble;
            next = first + (uint32_t)limit->valuedouble;
            if (next > load->produced)
                next = load->produced;
            if (load->produced - first > CLOCK_LOAD_RING || first > load->drained)
                code = "OFFSET_MISMATCH";
        }
    } else if (!clock_load_stop(load, now(n))) {
        code = "IO_ERROR";
    }
    if (!code) {
        result = object(n);
        string(n, result, "calibration_id", calibration);
        string(n, result, "profile_sha256", profile);
        add(n, result, "report", load_status(n));
        if (paging) {
            cJSON *batches = cJSON_CreateArray();
            if (!batches)
                n->oom = true;
            for (uint32_t i = first; i < next; i++) {
                const clock_load_batch *batch = &load->batches[i % CLOCK_LOAD_RING];
                cJSON *row = object(n);
                number(n, row, "index", i);
                number(n, row, "scheduled_local_us", batch->scheduled);
                number(n, row, "started_local_us", batch->started);
                number(n, row, "finished_local_us", batch->finished);
                number(n, row, "checked_calls", CLOCK_LOAD_CALLS);
                if (!row || !cJSON_AddItemToArray(batches, row)) {
                    cJSON_Delete(row);
                    n->oom = true;
                }
            }
            number(n, result, "first_index", first);
            number(n, result, "next_index", next);
            add(n, result, "batches", batches);
        }
    }
    if (mark)
        mark->sequence = sequence;
    if (!encode(n, command_reply(n, cmd, sequence, result, code,
                                 code ? "Clock processing load rejected" : NULL, NULL)) ||
        (!code && !enqueue_clock(n, n->encoded, n->clock.epoch, CLOCK_RECORD_LOAD, 0))) {
        n->reply_drops++;
        if (starting && !code)
            clock_load_stop(load, now(n));
        return;
    }
    if (code)
        send_reply(n, n->encoded);
    else if (paging && next > load->drained)
        load->drained = next;
}
#endif

enum action { MEMORY_START, MEMORY_STOP, RF_COMMAND, CONFIGURE, NONE, CLAIM, KEEPALIVE, RELEASE, PROBE, BENCHMARK, CODEC, STOP, PLAY, CAPTURE, RESERVE_FILE, DELETE_FILE, PUT_FILE, COMMIT_FILE, GET_FILE, WALKIE_PAIR, WALKIE_CLEAR };
static void process(node_control *n, size_t length)
{
    n->rx_records++;
    retire_key_cache(n);
    if (n->replies.count == n->replies.capacity) {
        n->backpressure++;
        n->diagnostics_pending++;
        return; // A retry can be processed after the writer drains.
    }
    cJSON *cmd = strict_json_object(n->line, length);
    if (!cmd) {
        n->rejected_json++;
        n->diagnostics_pending++;
        return;
    }
    const char *field = envelope_error(cmd), *code = NULL, *message = NULL;
    bool valid_envelope = field == NULL;
    bool correlated =
        uuid(text(cmd, "command_id")) && uint32_value(item(cmd, "command_seq"), 1, UINT32_MAX);
    if (field) {
        n->rejected_envelope++;
        if (!correlated) {
            n->diagnostics_pending++;
            cJSON_Delete(cmd);
            return;
        }
        code = "INVALID_ARGUMENT";
        message = "Invalid command envelope";
    }
    const char *name = text(cmd, "name"), *client = text(cmd, "client_id");
    uint32_t sequence = (uint32_t)item(cmd, "command_seq")->valuedouble;
    const cJSON *args = item(cmd, "args");
    bool read = eq(name, "hello") || eq(name, "status.get") || eq(name, "artifact.list") || eq(name, "artifact.get") || eq(name,"run.summary") || eq(name,"run.source") || eq(name,"fault.status") || eq(name, "memory.status") || eq(name, "walkie.status");
    clock_wire_access timing = n->clock.control ? clock_wire_classify(name) : CLOCK_WIRE_UNKNOWN;
    read = read || eq(name, SOURCE_DEMAND_COMMAND) || eq(name, LAB_PRODUCERS_STATUS) ||
           eq(name, "clock.describe") || eq(name, RF_CONSUMER_DESCRIBE_COMMAND) ||
           eq(name, RF_CONSUMER_PAGE_COMMAND);
    bool owned = !field && eq(client, n->owner);
    uint8_t fingerprint[32] = {0};
    client_watermark *mark = !field ? watermark(n, client, false) : NULL;
    if (!code && item(cmd, "v")->valuedouble != 2) {
        code = "UNSUPPORTED_VERSION";
        field = "v";
        message = "Wire version 2 required";
    }
    if (!code && !eq(name, "hello") && !eq(text(cmd, "target_boot_id"), n->port.boot_id)) {
        code = "STALE_BOOT";
        field = "target_boot_id";
        message = "Reconnect after a node reset";
    }
    if (!code && !n->port.sha256(n->port.context, n->line, length, fingerprint)) {
        code = "INTERNAL_ERROR";
        message = "Command fingerprint failed";
    }
    if (!code) {
        for (unsigned i = 0; i < NODE_CACHE_SLOTS; i++) {
            cached_reply *c = &n->cache[i];
            if (!c->valid || !eq(c->client, client) ||
                (c->sequence != sequence && !eq(c->command, text(cmd, "command_id"))))
                continue;
            clock_record_check check = c->clock_check;
            if (c->clock_epoch && (!owned || !clock_record_current(n, c->clock_epoch, check, 0))) {
                code = owned ? "COMMAND_EXPIRED" : "NOT_OWNER";
                message = "Clock reply no longer belongs to this lease and capture";
                break;
            }
            if (!memcmp(c->hash, fingerprint, 32)) {
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
                if (c->consumer_arm &&
                    (!owned || !rf_execution_consumer_reply_current(&n->rf, text(cmd, "run_id"),
                         text(args, "session_id"), text(args, "calibration_id")))) {
                    code = owned ? "COMMAND_EXPIRED" : "NOT_OWNER";
                    message = "Receiver schedule reply no longer belongs to an active consumer";
                    break;
                }
#endif
                if ((eq(name, LAB_PRODUCERS_ARM) || eq(name, LAB_PRODUCERS_FIRE)) &&
                    (!owned || !rf_execution_lab_reply_current(&n->rf, name, text(cmd, "run_id"),
                                                               text(args, "injection_id")))) {
                    code = owned ? "COMMAND_EXPIRED" : "NOT_OWNER";
                    message = "Laboratory reply no longer belongs to an active reservation";
                    break;
                }
                if (c->clock_epoch) enqueue_clock(n, c->reply, c->clock_epoch, check, 0);
                else send_reply(n, c->reply);
                cJSON_Delete(cmd);
                return;
            }
            code = "COMMAND_CONFLICT";
            message = "Reused command ID or sequence changed";
            break;
        }
    }
    if (!code && !eq(name, "hello") && !eq(name, "control.claim") && !owned) {
        code = "NOT_OWNER";
        message = "Claim this node before issuing commands";
    }
    if (!code && !eq(name, "hello") && mark && sequence <= mark->sequence) {
        code = "COMMAND_EXPIRED";
        message = "Command sequence is older than the boot high-water mark";
    }
#ifdef LORALAB_CLOCK_LOAD_ENABLED
    if (!code && clock_load_command(name)) {
        dispatch_clock_load(n, cmd, sequence, mark);
        cJSON_Delete(cmd);
        return;
    }
#endif
    if (!code && (eq(name, "clock.prepare") || eq(name, "clock.peer"))) {
        dispatch_bootstrap(n, cmd, sequence, fingerprint, mark);
        cJSON_Delete(cmd);
        return;
    }
    if (!code && timing != CLOCK_WIRE_UNKNOWN) {
        if (!mark || !owned || !clock_current(n)) {
            code = "NOT_OWNER"; message = "Clock requires its current prepared owner";
        } else if (n->clock.interrupted) {
            code = "CLOCK_INVALID"; message = "Reconcile and prepare a fresh capture";
        } else if (!clock_id_is(&n->clock.scope.run_id, text(cmd, "run_id"))) {
            code = "UNKNOWN_RUN"; message = "Clock command differs from the prepared run";
        } else {
            dispatch_clock(n, cmd, sequence, fingerprint, mark, timing);
            cJSON_Delete(cmd);
            return;
        }
    }
    if (!code && !eq(name, "diag.run") && !eq(name, "audio.play") && !eq(name, "audio.capture") && !eq(name, "ptt.arm") && !artifact_command(name) && !rf_execution_command(name) && !eq(name, "memory.start") && !eq(name, "memory.stop") && !eq(name, "memory.status") &&
        !cJSON_IsNull(item(cmd, "run_id"))) {
        code = "INVALID_ARGUMENT";
        field = "run_id";
        message = "Control commands require null run_id";
    }
    if (!code && n->walkie && owned && !read && !eq(name, "control.claim") &&
        !eq(name, "control.keepalive") && !eq(name, "control.release") &&
        !eq(name, "walkie.pair") && !eq(name, "walkie.clear")) {
        // Testbed work owns the radio and audio; release both before validating it.
        n->walkie_hold_until = now(n) + WALKIE_HOST_HOLD_US;
        walkie_tick(n->walkie, false);
    }
    enum action action = NONE;
    rf_plan radio_plan;
    cJSON *radio_result=NULL;
    node_radio_settings radio_settings;
    node_link_settings link_settings;
    uint8_t *probe = NULL;
    codec_clip *pending_clip = NULL;
    codec_memory codec_before = {0}, codec_ready = {0};
    const void *play_bytes = NULL;
    size_t play_length = 0;
    bool play_acquired = false, capture_reserved = false;
    artifact_spec file_spec = {0};
    uint8_t chunk[ARTIFACT_CHUNK_BYTES];
    size_t chunk_length = 0, chunk_offset = 0;
    uint32_t chunk_crc = 0;
    bool chunk_eof = false;
    uint32_t iterations = 0, bytes = 0;
    int64_t lease = now(n) + 5000000;
    int64_t operation_deadline = now(n) + NODE_OPERATION_US;
    char operation_id[37] = {0};
    bool fresh_claim = false;
    n->oom = false;
    cJSON *result = NULL;
    if (!code) {
        if (eq(name, "clock.describe")) {
            if (!production_clock_available(n)) {
                code = "MISSING_CAPABILITY"; message = "Clock provider unavailable";
            } else if (cJSON_GetArraySize(args)) {
                code = "INVALID_ARGUMENT"; message = "Clock description accepts no arguments";
            }
        } else if (eq(name, RF_CONSUMER_DESCRIBE_COMMAND)) {
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
            if (!production_clock_available(n)) {
                code = "MISSING_CAPABILITY"; message = "Receiver consumer requires an installed clock provider";
            } else if (cJSON_GetArraySize(args)) {
                code = "INVALID_ARGUMENT"; message = "Receiver consumer description accepts no arguments";
            }
#else
            code = "MISSING_CAPABILITY"; message = "Receiver consumer is disabled in this image";
#endif
#ifdef LORALAB_CLOCK_LOAD_ENABLED
        } else if (n->clock.load.state == CLOCK_LOAD_RUNNING &&
                   (eq(name, "diag.run") || eq(name, "audio.capture") || eq(name, "audio.play") ||
                    eq(name, "audio.encode") || eq(name, "audio.decode") || eq(name, "ptt.arm"))) {
            code = "BUSY"; message = "The owned clock processing load is active";
#endif
        } else if (eq(name, "memory.start")) {
            const char *const keys[] = {"duration_ms"};
            if (!exact_keys(args, keys, 1) || !uint32_value(item(args, "duration_ms"), 1000, 300000)) {
                code = "INVALID_ARGUMENT"; message = "Memory observation needs a bounded duration";
            } else if (n->memory_watch.active) { code = "BUSY"; message = "Memory observation is active"; }
            else { action = MEMORY_START; bytes = (uint32_t)item(args, "duration_ms")->valuedouble; }
        } else if (eq(name, "memory.stop")) {
            const char *const keys[] = {"observation_id"};
            if (!exact_keys(args, keys, 1) || !uuid(text(args, "observation_id"))) {
                code = "INVALID_ARGUMENT"; message = "Memory observation ID is required";
            } else if (!eq(text(args, "observation_id"), n->memory_watch.id)) {
                code = "INVALID_STATE"; message = "Memory observation ID differs";
            } else action = MEMORY_STOP;
        } else if (eq(name, "memory.status")) {
            if (cJSON_GetArraySize(args)) { code = "INVALID_ARGUMENT"; message = "Memory status has no arguments"; }
        } else if (rf_execution_command(name)) {
            if(n->op.active) {code="BUSY";message="Another operation is active";}
            else {
                uint8_t id[16];n->port.random_bytes(n->port.context,id,sizeof(id));id[6]=(id[6]&15)|64;id[8]=(id[8]&63)|128;
                snprintf(operation_id,sizeof(operation_id),"%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",id[0],id[1],id[2],id[3],id[4],id[5],id[6],id[7],id[8],id[9],id[10],id[11],id[12],id[13],id[14],id[15]);
                code=rf_execution_check(&n->rf,name,args,text(cmd,"run_id"),n->owner,n->role,n->port.device_id,n->config_revision,&n->link,operation_id,&radio_plan,&radio_result);
                if(!code) {action=RF_COMMAND;if(!radio_result)n->oom=true;}
                else message="Radio command rejected for this session, state or limit";
            }
        } else if (eq(name, "config.set")) {
            if (!n->port.radio || !n->port.radio->available) {
                code="MISSING_CAPABILITY";
                message = !n->port.radio ? "radio_driver_missing" :
                    n->port.radio->error ? n->port.radio->error : "radio_unavailable";
            }
            else if (n->op.active || rf_execution_busy(&n->rf)) { code="BUSY"; message="Configuration requires idle"; }
            else if (n->config_revision == UINT32_MAX) { code="RESOURCE_LIMIT"; message="Configuration revision exhausted"; }
            else if (!radio_config_parse(args,&radio_settings,&link_settings)) { code="INVALID_ARGUMENT"; message="Unsupported radio or link configuration"; field="args"; }
            else action=CONFIGURE;
        } else if (eq(name, "control.claim")) {
            const char *const keys[] = {"node_role"};
            if (!exact_keys(args, keys, 1) ||
                (!eq(text(args, "node_role"), "A") && !eq(text(args, "node_role"), "B"))) {
                code = "INVALID_ARGUMENT";
                field = "args.node_role";
                message = "Choose node role A or B";
            } else if (n->owner[0] && !owned) {
                code = "BUSY";
                message = "Another client owns this node";
            } else if ((n->op.active || n->rf.plan.session || n->memory_watch.active) && !eq(text(args, "node_role"), n->role)) {
                code = "INVALID_STATE";
                message = "Role changes require an idle node";
            } else if (!(mark = watermark(n, client, true))) {
                code = "RESOURCE_LIMIT";
                message = "Client sequence table full; reset required";
            } else {
                action = CLAIM;
                fresh_claim = !n->owner[0];
            }
        } else if (artifact_command(name)) {
            const char *id = text(args, "artifact_id");
            if (n->op.active || rf_execution_busy(&n->rf)) {
                code = "BUSY";
                message = "File access requires an idle node";
            } else if (eq(name, "artifact.list")) {
                if (cJSON_GetArraySize(args)) {
                    code = "INVALID_ARGUMENT";
                    field = "args";
                    message = "Listing accepts no arguments";
                }
            } else if (eq(name, "artifact.get")) {
                const char *const keys[] = {"artifact_id", "offset", "length_bytes"};
                if (!exact_keys(args, keys, 3) || !uuid(id) ||
                    !uint32_value(item(args, "offset"), 0, ARTIFACT_MAX_BYTES) ||
                    !uint32_value(item(args, "length_bytes"), 1, ARTIFACT_CHUNK_BYTES)) {
                    code = "INVALID_ARGUMENT";
                    field = "args";
                    message = "Invalid bounded file read";
                } else {
                    chunk_offset = (size_t)item(args, "offset")->valuedouble;
                    code = artifact_error(artifact_store_get(n->artifacts, id, chunk_offset,
                        chunk, (size_t)item(args, "length_bytes")->valuedouble,
                        &chunk_length, &chunk_eof));
                    if (code) message = "Reads require a committed file and valid range";
                    else action = GET_FILE;
                }
            } else if (eq(name, "artifact.commit")) {
                const char *const keys[] = {"artifact_id"};
                if (!exact_keys(args, keys, 1) || !uuid(id)) {
                    code = "INVALID_ARGUMENT";
                    field = "args.artifact_id";
                    message = "A lowercase artifact UUID is required";
                } else {
                    code = artifact_error(artifact_store_prepare_commit(n->artifacts, id,
                                                         n->port.sha256, n->port.context));
                    if (!code || eq(code, "CHECKSUM_MISMATCH")) action = COMMIT_FILE;
                    if (code) message = "File commit requires complete bytes and matching SHA-256";
                }
            } else if (eq(name, "artifact.put")) {
                const char *const keys[] = {"artifact_id", "offset", "data_b64", "crc32"};
                const char *crc = text(args, "crc32");
                bool crc_valid = crc && strlen(crc) == 8;
                for (unsigned i = 0; crc_valid && i < 8; i++) {
                    char c = crc[i];
                    if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) crc_valid = false;
                    else chunk_crc = (chunk_crc << 4) | (uint32_t)(c <= '9' ? c - '0' : c - 'a' + 10);
                }
                if (!exact_keys(args, keys, 4) || !uuid(id) || !crc_valid ||
                    !uint32_value(item(args, "offset"), 0, ARTIFACT_MAX_BYTES) ||
                    !chunk_base64_decode(text(args, "data_b64"), chunk, sizeof(chunk), &chunk_length)) {
                    code = "INVALID_ARGUMENT";
                    field = "args";
                    message = "Invalid chunk fields, encoding or size";
                } else {
                    chunk_offset = (size_t)item(args, "offset")->valuedouble;
                    code = artifact_error(artifact_store_check_put(n->artifacts, id, chunk_offset,
                                                                  chunk, chunk_length, chunk_crc));
                    if (code) message = "Chunk rejected; stored bytes and offset are unchanged";
                    else action = PUT_FILE;
                }
            } else if (eq(name, "artifact.begin")) {
                const char *const keys[] = {"artifact_id", "kind", "length_bytes", "sha256", "format"};
                if (!exact_keys(args, keys, 5) ||
                    !uint32_value(item(args, "length_bytes"), 1, UINT32_MAX)) {
                    code = "INVALID_ARGUMENT";
                    field = "args";
                    message = "Invalid file reservation arguments";
                } else {
                    file_spec = (artifact_spec){.artifact_id = id, .kind = text(args, "kind"),
                        .length_bytes = (size_t)item(args, "length_bytes")->valuedouble,
                        .sha256 = text(args, "sha256"), .format = text(args, "format")};
                    code = artifact_error(artifact_store_begin(n->artifacts, client, &file_spec));
                    if (code)
                        message = "File reservation failed; existing files are unchanged";
                    else
                        action = RESERVE_FILE;
                }
            } else {
                const char *const keys[] = {"artifact_id"};
                if (!exact_keys(args, keys, 1) || !uuid(id)) {
                    code = "INVALID_ARGUMENT";
                    field = "args.artifact_id";
                    message = "A lowercase artifact UUID is required";
                } else {
                    const artifact_manifest *m = artifact_store_find(n->artifacts, id);
                    if (!m) {
                        code = "ARTIFACT_NOT_FOUND";
                        message = "File does not exist in this boot";
                    } else if (m->in_use) {
                        code = "BUSY";
                        message = "Release the active file consumer before deletion";
                    } else
                        action = DELETE_FILE;
                }
            }
        } else if (eq(name, "audio.encode") || eq(name, "audio.decode")) {
            const char *const keys[] = {"artifact_id", "source_artifact_id"};
            if (!n->codec2_library_ready) { code = "MISSING_CAPABILITY"; message = "Codec dependency is unavailable"; }
            else if (!exact_keys(args, keys, 2) || !uuid(text(args, "artifact_id")) ||
                !uuid(text(args, "source_artifact_id")) || eq(text(args, "artifact_id"), text(args, "source_artifact_id"))) {
                code = "INVALID_ARGUMENT"; message = "Codec work requires separate source/output UUIDs";
            } else if (n->op.active || rf_execution_busy(&n->rf)) { code = "BUSY"; message = "Another operation is active"; }
            else {
                if (eq(name, "audio.decode")) codec_before = codec_memory_sample(n);
                memory_observer_stage(&n->memory_watch, "preparing", text(cmd, "command_id"));
                artifact_status prepared = codec_clip_create(n->artifacts, client,
                    text(args, "source_artifact_id"), text(args, "artifact_id"), eq(name, "audio.decode"),
                    (codec_clip_port){n->port.context, n->port.allocate, n->port.deallocate,
                                      n->port.sha256, n->port.now_us}, &pending_clip);
                if (eq(name, "audio.decode")) codec_ready = codec_memory_sample(n);
                code = artifact_error(prepared);
                if (code) message = "Codec work requires a committed matching source and available resources";
                else action = CODEC;
            }
        } else if (eq(name, "audio.capture") || eq(name, "ptt.arm")) {
            const char *const keys[] = {"artifact_id", "sample_count"};
            if (eq(name, "ptt.arm") && !n->port.ptt_pressed) { code = "MISSING_CAPABILITY"; message = "PTT input is not configured for this board"; }
            else if (!n->port.audio.capture) { code = "MISSING_CAPABILITY"; message = "Capture is not configured for this board"; }
            else if (!exact_keys(args, keys, 2) || !uuid(text(args, "artifact_id")) ||
                !uint32_value(item(args, "sample_count"), 1, AUDIO_MAX_SAMPLES)) {
                code = "INVALID_ARGUMENT"; message = "Capture requires a UUID and 1-24000 samples";
            } else if (n->op.active || rf_execution_busy(&n->rf)) { code = "BUSY"; message = "Another operation is active"; }
            else {
                void *destination = NULL;
                bytes = (uint32_t)item(args, "sample_count")->valuedouble * 2;
                memory_observer_stage(&n->memory_watch, "preparing", text(cmd, "command_id"));
                code = artifact_error(artifact_store_capture_begin(n->artifacts, client, text(args, "artifact_id"), bytes / 2, &destination));
                if (code) message = "Capture reservation failed";
                else { action = CAPTURE; capture_reserved = true; play_bytes = destination; }
            }
        } else if (eq(name, "audio.play")) {
            const char *const keys[] = {"artifact_id"};
            const char *id = text(args, "artifact_id");
            const artifact_manifest *m = uuid(id) ? artifact_store_find(n->artifacts, id) : NULL;
            if (!n->port.audio.playback) { code = "MISSING_CAPABILITY"; message = "Playback is not configured for this board"; }
            else if (!exact_keys(args, keys, 1) || !uuid(id)) { code = "INVALID_ARGUMENT"; message = "A file UUID is required"; }
            else if (n->op.active || rf_execution_busy(&n->rf)) { code = "BUSY"; message = "Another operation is active"; }
            else if (!m) { code = "ARTIFACT_NOT_FOUND"; message = "File not found"; }
            else if (!eq(m->format, "pcm_s16le_8000_mono") || m->length_bytes % 2 || m->length_bytes > AUDIO_MAX_SAMPLES * 2) {
                code = "INVALID_ARGUMENT"; message = "Playback requires complete 8 kHz signed-16-bit mono PCM";
            } else {
                code = artifact_error(artifact_store_acquire(n->artifacts, id, &play_bytes, &play_length));
                if (code) message = "Playback requires an unused committed file";
                else { action = PLAY; play_acquired = true; bytes = play_length; }
            }
        } else if (eq(name, "diag.run")) {
            const char *const keys[] = {"kind", "iterations", "payload_bytes"};
            if (!exact_keys(args, keys, 3) || !text(args, "kind") ||
                !uint32_value(item(args, "iterations"), 1, 10000) ||
                !uint32_value(item(args, "payload_bytes"), 1, NODE_PROBE_BYTES)) {
                code = "INVALID_ARGUMENT";
                field = "args";
                message = "Invalid diagnostic kind or bounded workload";
            } else if (eq(text(args, "kind"), "crypto_benchmark")) {
                bytes = (uint32_t)item(args, "payload_bytes")->valuedouble;
                iterations = (uint32_t)item(args, "iterations")->valuedouble;
                if (bytes != 16 && bytes != 64 && bytes != 160 && bytes != 199) {
                    code = "INVALID_ARGUMENT"; message = "Benchmark payload must be 16, 64, 160 or 199 bytes";
                } else if (n->op.active || n->op.crypto || rf_execution_busy(&n->rf)) {
                    code = "BUSY"; message = "Another operation or cleanup is active";
                } else action = BENCHMARK;
            } else if (!eq(text(args, "kind"), "memory_probe")) {
                code = "MISSING_CAPABILITY";
                message = "Diagnostic kind is not implemented";
            } else if (n->op.active || rf_execution_busy(&n->rf)) {
                code = "BUSY";
                message = "Another operation is active";
            } else {
                iterations = (uint32_t)item(args, "iterations")->valuedouble;
                bytes = (uint32_t)item(args, "payload_bytes")->valuedouble;
                probe = n->port.allocate(n->port.context, bytes);
                if (!probe) {
                    code = "ALLOCATION_FAILED";
                    message = "Diagnostic buffer allocation failed";
                } else {
                    action = PROBE;
                }
            }
        } else if (eq(name, "operation.stop")) {
            const char *const keys[] = {"operation_id"};
            const char *id = text(args, "operation_id");
            if (!exact_keys(args, keys, 1) || !uuid(id)) {
                code = "INVALID_ARGUMENT";
                field = "args.operation_id";
                message = "A lowercase operation UUID is required";
            } else if (!eq(id, n->op.active ? n->op.id : n->last_operation)) {
                code = "INVALID_STATE";
                message = "Operation is not active or the most recent operation";
            } else
                action = STOP;
        } else if (eq(name, "hello") || eq(name, "status.get") || eq(name, "control.keepalive") ||
                   eq(name, "control.release")) {
            if (cJSON_GetArraySize(args)) {
                code = "INVALID_ARGUMENT";
                field = "args";
                message = "This command accepts no arguments";
            } else if (eq(name, "control.release") && (n->op.active || rf_execution_busy(&n->rf))) {
                code = "INVALID_STATE";
                message = "Stop the active operation before releasing ownership";
            } else if (eq(name, "control.release"))
                action = RELEASE;
            else if (eq(name, "control.keepalive"))
                action = KEEPALIVE;
        } else if (eq(name, "walkie.status")) {
            if (!n->walkie) { code = "MISSING_CAPABILITY"; message = "Walkie mode is not configured in this image"; }
            else if (cJSON_GetArraySize(args)) { code = "INVALID_ARGUMENT"; field = "args"; message = "This command accepts no arguments"; }
        } else if (eq(name, "walkie.pair") || eq(name, "walkie.clear")) {
            const char *const keys[] = {"walkie_key_hex", "pair_id"};
            const char *pair = text(args, "pair_id");
            uint8_t key[16] = {0};
            if (!n->walkie) { code = "MISSING_CAPABILITY"; message = "Walkie mode is not configured in this image"; }
            else if (eq(name, "walkie.clear")) {
                if (cJSON_GetArraySize(args)) { code = "INVALID_ARGUMENT"; field = "args"; message = "This command accepts no arguments"; }
                else if (!n->port.walkie_store.clear(n->port.context)) { code = "IO_ERROR"; message = "Walkie key storage could not be cleared"; }
                else { walkie_unpair(n->walkie); action = WALKIE_CLEAR; }
            } else if (!exact_keys(args, keys, 2) || !lower_hex(text(args, "walkie_key_hex"), key, 16) ||
                       !lower_hex(pair, NULL, 8)) {
                code = "INVALID_ARGUMENT"; message = "Pairing needs a 32-digit key and a 16-digit pair ID";
            } else if (!n->port.walkie_store.store(n->port.context, key, pair) || !walkie_pair(n->walkie, key, pair)) {
                code = "IO_ERROR"; message = "Walkie key could not be stored";
            } else action = WALKIE_PAIR;
            wipe_bytes(key, sizeof(key));
        } else {
            code = known_unavailable(name) ? "MISSING_CAPABILITY" : "UNSUPPORTED_COMMAND";
            message = "Command is unavailable in this firmware";
        }
    }
    if (!code && (action == MEMORY_START || action == PROBE || action == BENCHMARK || action == CODEC || action == PLAY || action == CAPTURE)) {
                    uint8_t id[16];
                    n->port.random_bytes(n->port.context, id, sizeof(id));
                    id[6] = (id[6] & 15) | 64;
                    id[8] = (id[8] & 63) | 128;
                    snprintf(operation_id, sizeof(operation_id),
                             "%02x%02x%02x%02x-%02x%02x-%02x%02x-%02x%02x-%02x%02x%02x%02x%02x%02x",
                             id[0], id[1], id[2], id[3], id[4], id[5], id[6], id[7], id[8], id[9],
                             id[10], id[11], id[12], id[13], id[14], id[15]);
    }
    // Changing the local role, settings or RF session retires the prepared clock epoch.
    // Reserve a correlated cleanup failure before either peripheral can be touched.
    bool retire_clock = !code && n->clock.control &&
        (action == RELEASE || action == CONFIGURE ||
         (action == CLAIM && !eq(n->role, text(args, "node_role"))) ||
         (action == RF_COMMAND && (radio_plan.action == RF_OPEN || radio_plan.action == RF_CLOSE)));
    if (retire_clock) {
        cJSON *failure = command_reply(n, cmd, sequence, NULL, "IO_ERROR",
                                       "Clock capture cleanup pending", NULL);
        if (!encode(n, failure) || strlen(n->encoded) >= sizeof(n->mutation_success)) {
            n->reply_drops++; cJSON_Delete(radio_result); cJSON_Delete(cmd); return;
        }
        strcpy(n->mutation_success, n->encoded);
    }
    if (!code && (action == CONFIGURE || (action == RF_COMMAND && !read))) {
        cJSON *failure = command_reply(n,cmd,sequence,NULL,"INTERNAL_ERROR",action==CONFIGURE?"Radio configuration failed":"Radio operation failed",NULL);
        if (!encode(n,failure) || strlen(n->encoded) >= sizeof(n->config_failure)) {
            n->reply_drops++; cJSON_Delete(radio_result); cJSON_Delete(cmd); return;
        }
        strcpy(n->config_failure,n->encoded);
    }
    if (!code) {
        if(action==RF_COMMAND)result=radio_result;
        else if (action == CONFIGURE) {
            result = radio_config_result(&radio_settings,&link_settings,n->config_revision+1);
            if (!result) n->oom = true;
        } else if (eq(name, "hello"))
            result = hello(n);
        else if (eq(name, "status.get"))
            result = health(n);
        else if (eq(name, "clock.describe"))
            result = clock_description(n);
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
        else if (eq(name, RF_CONSUMER_DESCRIBE_COMMAND))
            result = consumer_description(n);
#endif
        else if (eq(name, "walkie.status"))
            result = walkie_report(n);
        else if (eq(name, "memory.status")) {
            result = memory_observer_status(&n->memory_watch);
            if (!result) n->oom = true;
        }
        else if (eq(name, "artifact.list"))
            result = artifact_list(n);
        else if (action == COMMIT_FILE) {
            artifact_manifest committed = *artifact_store_find(n->artifacts, text(args, "artifact_id"));
            committed.state = ARTIFACT_COMMITTED;
            result = manifest(n, &committed);
        }
        else {
            result = object(n);
            if (action == CLAIM || action == KEEPALIVE)
                number(n, result, "lease_expires_us", lease);
            if (action == CLAIM) number(n,result,"config_revision",n->config_revision);
            if (action == CLAIM || action == RELEASE)
                string(n, result, "state", n->op.active ? "running" : rf_execution_state(&n->rf));
            if (action == PROBE || action == BENCHMARK || action == CODEC || action == PLAY || action == CAPTURE) {
                string(n, result, "operation_id", operation_id);
                string(n, result, "state", "accepted");
                number(n, result, "deadline_us", operation_deadline);
            }
            if (action == MEMORY_START) {
                string(n, result, "observation_id", operation_id);
                number(n, result, "deadline_us", now(n) + (int64_t)bytes * 1000);
                number(n, result, "period_us", 100000);
            }
            if (action == MEMORY_STOP) {
                string(n, result, "observation_id", n->memory_watch.id);
                boolean(n, result, "active", false);
            }
            if (action == WALKIE_PAIR || action == WALKIE_CLEAR) {
                string(n, result, "state", walkie_state_name(walkie_get_state(n->walkie)));
                if (action == WALKIE_PAIR) string(n, result, "pair_id", walkie_pair_id(n->walkie));
                else add(n, result, "pair_id", cJSON_CreateNull());
            }
            if (action == GET_FILE) {
                char encoded[((ARTIFACT_CHUNK_BYTES + 2) / 3) * 4 + 1], crc[9];
                chunk_base64_encode(chunk, chunk_length, encoded, sizeof(encoded));
                snprintf(crc, sizeof(crc), "%08" PRIx32, chunk_crc32(chunk, chunk_length));
                string(n, result, "artifact_id", text(args, "artifact_id"));
                number(n, result, "offset", chunk_offset);
                number(n, result, "length_bytes", chunk_length);
                string(n, result, "data_b64", encoded);
                string(n, result, "crc32", crc);
                boolean(n, result, "eof", chunk_eof);
            }
            if (action == RESERVE_FILE || action == DELETE_FILE || action == PUT_FILE) {
                string(n, result, "artifact_id", text(args, "artifact_id"));
                if (action == RESERVE_FILE || action == PUT_FILE)
                    number(n, result, "next_offset", action == RESERVE_FILE ? 0 : chunk_offset + chunk_length);
                else
                    boolean(n, result, "deleted", true);
            }
            if (action == STOP) {
                string(n, result, "operation_id", text(args, "operation_id"));
                string(n, result, "state", "idle"); // Cleanup is synchronous and bounded.
            }
        }
    }
    cJSON *reply = command_reply(n,cmd,sequence,result,code,message,field);
    if (!encode(n, reply)) {
        if (action == RESERVE_FILE)
            artifact_store_delete(n->artifacts, file_spec.artifact_id);
        if (pending_clip) codec_clip_destroy(&pending_clip);
        if (capture_reserved) artifact_store_delete(n->artifacts, text(args, "artifact_id"));
        if (play_acquired) artifact_store_release(n->artifacts, text(args, "artifact_id"));
        if (probe)
            n->port.deallocate(n->port.context, probe);
        n->reply_drops++;
        n->diagnostics_pending++;
        cJSON_Delete(cmd);
        return;
    }
    bool cacheable = !read && (owned || (!code && action == CLAIM)) &&
                     !eq(code, "COMMAND_CONFLICT") && !eq(code, "COMMAND_EXPIRED") &&
                     !eq(code, "STALE_BOOT") && !eq(code, "UNSUPPORTED_VERSION") && valid_envelope;
    if (cacheable) {
        if (strlen(n->encoded) >= sizeof(n->cache[0].reply)) {
            if (action == RESERVE_FILE)
                artifact_store_delete(n->artifacts, file_spec.artifact_id);
            if (pending_clip) codec_clip_destroy(&pending_clip);
            if (capture_reserved) artifact_store_delete(n->artifacts, text(args, "artifact_id"));
            if (play_acquired) artifact_store_release(n->artifacts, text(args, "artifact_id"));
            if (probe)
                n->port.deallocate(n->port.context, probe);
            n->reply_drops++;
            cJSON_Delete(cmd);
            return; // No effects without a replayable acceptance.
        }
        if (retire_clock && !node_control_unbind_clock(n)) {
            code = "IO_ERROR";
            message = "Clock capture cleanup pending";
            strcpy(n->encoded, n->mutation_success);
        }
        if(!code && action==RF_COMMAND) {
            strcpy(n->mutation_success,n->encoded);
            const char *stage = radio_plan.action == RF_PREPARE ? "preparing" :
                radio_plan.action == RF_ARM ? "arming" : radio_plan.action == RF_START ? "starting" :
                radio_plan.action == RF_CLOSE ? "closing" : radio_plan.action == RF_STOP ? "stopping" : NULL;
            if (stage) memory_observer_stage(&n->memory_watch, stage, radio_plan.run);
            if(!rf_execution_apply(&n->rf,&radio_plan)) {code="INTERNAL_ERROR";message="Radio operation failed";strcpy(n->encoded,n->config_failure);}
            else strcpy(n->encoded,n->mutation_success);
        }
        if (!code && action == CONFIGURE) {
            if (!node_radio_configure(n->port.radio,&radio_settings)) {
                code="INTERNAL_ERROR"; message="Radio configuration failed";
                strcpy(n->encoded,n->config_failure);
            } else { n->link=link_settings; n->config_revision++; }
        }
        if (!code && (fresh_claim || action == RELEASE)) {
            memset(n->cache, 0, sizeof(n->cache));
            n->cache_next = 0;
        }
        cached_reply *c = &n->cache[n->cache_next++ % NODE_CACHE_SLOTS];
        c->valid = true;
        c->clock_epoch = 0;
        c->clock_check = CLOCK_RECORD_NORMAL;
        c->key_setup = !code && eq(name, "session.open") && radio_plan.protected_mode;
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
        c->consumer_arm = !code && action == RF_COMMAND && radio_plan.action == RF_CONSUMER_ARM;
#endif
        c->sequence = sequence;
        memcpy(c->hash, fingerprint, sizeof(c->hash));
        snprintf(c->client, sizeof(c->client), "%s", client);
        snprintf(c->command, sizeof(c->command), "%s", text(cmd, "command_id"));
        memcpy(c->reply, n->encoded, strlen(n->encoded) + 1);
    }
    if (valid_envelope && !eq(name, "hello") && (owned || (!code && action == CLAIM)) &&
        !eq(code, "STALE_BOOT") && !eq(code, "UNSUPPORTED_VERSION") &&
        !eq(code, "COMMAND_CONFLICT") && !eq(code, "COMMAND_EXPIRED")) {
        if (!mark)
            mark = watermark(n, client, true);
        if (mark) {
            snprintf(mark->client, sizeof(mark->client), "%s", client);
            if (sequence > mark->sequence)
                mark->sequence = sequence;
        }
    }
    send_reply(n, n->encoded); // Reserve correlation before performing effects.
    if (!code && action == MEMORY_START) memory_observer_start(&n->memory_watch, operation_id, bytes, observation_stage(n), observation_workload(n));
    if (!code && action == MEMORY_STOP) memory_observer_stop(&n->memory_watch, "stop");
    if (action == COMMIT_FILE)
        artifact_store_accept_commit(n->artifacts, text(args, "artifact_id"));
    if (code)
        remember_error(n, code, message);
    else if (action == CLAIM) {
        snprintf(n->owner, sizeof(n->owner), "%s", client);
        snprintf(n->role, sizeof(n->role), "%s", text(args, "node_role"));
        n->lease_until = lease;
    } else if (action == KEEPALIVE)
        n->lease_until = lease;
    else if (action == RELEASE) {
        memory_observer_stop(&n->memory_watch, "released");
        rf_execution_abort(&n->rf,"host_shutdown",true);
        artifact_store_release_owner(n->artifacts, n->owner);
        n->owner[0] = n->role[0] = 0;
        n->lease_until = 0;
    } else if (action == PUT_FILE) {
        artifact_store_put(n->artifacts, text(args, "artifact_id"), chunk_offset,
                           chunk, chunk_length, chunk_crc);
    } else if (action == DELETE_FILE) {
        artifact_store_delete(n->artifacts, text(args, "artifact_id"));
    } else if (action == PROBE || action == BENCHMARK || action == CODEC || action == PLAY || action == CAPTURE) {
        memset(&n->op, 0, sizeof(n->op));
        n->op.active = true;
        n->op.buffer = probe;
        n->op.iterations = iterations;
        n->op.bytes = bytes;
        n->op.started = now(n);
        n->op.deadline = operation_deadline;
        snprintf(n->op.id, sizeof(n->op.id), "%s", operation_id);
        snprintf(n->op.workload_id, sizeof(n->op.workload_id), "%s", text(cmd, "command_id"));
        const char *run_id = text(cmd, "run_id");
        if (run_id)
            snprintf(n->op.run_id, sizeof(n->op.run_id), "%s", run_id);
        if (action == CODEC) {
            n->op.codec = true;
            n->op.codec_before = codec_before;
            n->op.codec_ready = codec_ready;
            n->op.clip = pending_clip;
            pending_clip = NULL;
            n->op.codec_status = codec_clip_progress(n->op.clip);
            n->op.started = (int64_t)n->op.codec_status.started_us;
        }
        if (action == BENCHMARK) {
            n->op.benchmark = true;
            n->op.crypto = crypto_benchmark_create(bytes, iterations, n->port.context, n->port.now_us);
            if (!n->op.crypto) finish_operation(n, "failed", "ALLOCATION_FAILED", "Benchmark public key setup failed");
        }
        if (action == PLAY || action == CAPTURE) {
            n->op.capture = action == CAPTURE;
            n->op.audio = true;
            snprintf(n->op.artifact_id, sizeof(n->op.artifact_id), "%s", text(args, "artifact_id"));
            if (eq(name, "ptt.arm")) {
                n->op.waiting_ptt = n->op.ptt_trigger = true;
                n->op.buffer = (uint8_t *)play_bytes; // Reserved artifact owns these bytes.
                ptt_gate_arm(&n->op.button, n->port.ptt_pressed(n->port.context), now(n));
            } else if (!n->port.audio.start(n->port.context, (uint8_t *)play_bytes, bytes / 2, n->op.capture))
                finish_operation(n, "failed", "INTERNAL_ERROR",
                    !n->op.capture && n->port.audio.playback_start_error
                        ? n->port.audio.playback_start_error() : "Audio driver start failed");
        }
    } else if (action == STOP)
        finish_operation(n, "cancelled", NULL, "operator");
    observation_sync(n);
    cJSON_Delete(cmd);
}

static void *radio_allocate(void *context, size_t size) {node_control *n=context;return n->port.allocate(n->port.context,size);}
static void radio_release(void *context, void *bytes) {node_control *n=context;n->port.deallocate(n->port.context,bytes);}
static int64_t radio_now(void *context) {return now(context);}
static void observation_memory(void *context, node_heap *internal, node_heap *psram, uint32_t *failures)
{ node_control *n = context; n->port.memory(n->port.context, internal, psram, failures); }
static bool radio_hash(void *context,const void *bytes,size_t count,uint8_t out[32]) {node_control *n=context;return n->port.sha256(n->port.context,bytes,count,out);}
static void radio_random(void *context,void *bytes,size_t count) {node_control *n=context;n->port.random_bytes(n->port.context,bytes,count);}
static bool radio_emit(void *context,const char *name,cJSON *data,const char *run) {return emit(context,name,data,run);}
static void observation_buffers(void *context, node_memory_inventory *out)
{
    node_control *n = context;
    node_memory_add(out, "control_owner", n, sizeof(*n));
    artifact_store_memory(n->artifacts, out);
    rf_execution_memory(&n->rf, out);
    codec_clip_memory(n->op.clip, out);
    crypto_benchmark_memory(n->op.crypto, out);
#ifdef LORALAB_CLOCK_LOAD_ENABLED
    crypto_benchmark_memory(n->clock.load.worker, out);
#endif
    if (n->port.audio.memory_buffers) n->port.audio.memory_buffers(n->port.context, out);
    if (n->op.active && !n->op.audio && !n->op.codec && !n->op.benchmark)
        node_memory_add(out, "diagnostic_probe", n->op.buffer, n->op.bytes);
    if (n->port.memory_region)
        for (unsigned i = 0; i < out->count; i++)
            out->items[i].region = n->port.memory_region(n->port.context, out->items[i].pointer);
}
static bool observation_emit(void *context, const char *name, cJSON *data, const char *run)
{
    node_control *n = context;
    bool previous = n->oom;
    n->oom = false;
    bool ok = emit(n, name, data, run);
    n->oom = previous; // Observation failure cannot poison primary control serialization.
    return ok;
}
static void observation_leave(void *context)
{ node_control *n = context; memory_observer_leave_stage(&n->memory_watch); }
static uint64_t radio_drops(void *context) {return ((node_control *)context)->telemetry_drops;}
static bool radio_room(void *context,unsigned count) {node_control *n=context;return n->events.capacity-n->events.count>=count;}
node_control *node_control_create(const node_platform *platform)
{
    if (!platform || ((platform->audio.playback || platform->audio.capture) && (!platform->audio.start || !platform->audio.poll || !platform->audio.stop)) || !platform->now_us || !platform->sha256 || !platform->random_bytes ||
        !platform->allocate || !platform->deallocate || !platform->memory || !platform->device_id ||
        !platform->boot_id || !platform->firmware_version || !platform->firmware_build_id ||
        !platform->idf_version || !platform->reset_cause || !platform->board_manifest_hash ||
        !platform->schema_sha256)
        return NULL;
    secure_json_ensure();
    node_control *n = calloc(1, sizeof(*n));
    if (!n)
        return NULL;
    n->port = *platform;
    n->codec2_library_ready = codec2_dependency_query(platform->codec2_mode, &n->codec2_format);
    n->artifacts = artifact_store_create(platform->context, platform->allocate, platform->deallocate);
    if (!n->artifacts) {
        free(n);
        return NULL;
    }
    rf_execution_init(&n->rf, n->port.radio, n->artifacts, (rf_execution_port){
        .context = n, .now_us = radio_now, .hash = radio_hash, .random = radio_random,
        .emit = radio_emit, .room = radio_room, .drops = radio_drops, .allocate = radio_allocate,
        .release = radio_release, .before_release = observation_leave,
        .source_worker = n->port.source_worker, .lab_faults = n->port.lab_faults,
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
        .boot_id = n->port.boot_id, .consumer_clock_tick = consumer_clock_tick,
#endif
#ifdef CONFIG_LORALAB_LAB_PRODUCERS
        .lab_producers = n->port.lab_faults,
#endif
    });
    memory_observer_init(&n->memory_watch, (memory_observer_port){n, radio_now, observation_memory, observation_emit, observation_buffers});
    uint32_t sender = hex_tail(platform->device_id), boot = boot_number(platform->boot_id);
    if (platform->walkie_store.load && platform->walkie_store.store && platform->walkie_store.clear &&
        platform->ptt_pressed && platform->audio.capture && platform->audio.playback && platform->radio &&
        platform->radio->available && n->codec2_library_ready && sender && boot) {
        n->walkie = walkie_create((walkie_port){.context = platform->context,
            .now_us = platform->now_us, .allocate = platform->allocate,
            .deallocate = platform->deallocate, .ptt_pressed = platform->ptt_pressed,
            .audio = platform->audio, .radio = platform->radio, .sender_id = sender, .boot_count = boot});
        uint8_t key[16];
        char pair[17] = {0};
        if (n->walkie && platform->walkie_store.load(platform->context, key, pair))
            walkie_pair(n->walkie, key, pair);
        wipe_bytes(key, sizeof(key));
    }
    n->linked = true;
    n->replies.capacity = NODE_REPLY_SLOTS;
    n->events.capacity = NODE_EVENT_SLOTS;
    n->next_health = now(n) + 1000000;
    return n;
}
bool node_control_install_clock(node_control *n, const node_clock_provider *provider)
{
    if (!n || !provider || !provider->controller || !provider->clock_sha256 ||
        !provider->bootstrap_sha256 || !provider->preset_sha256 || !provider->describe_sha256 ||
        n->rx_records ||
        n->clock.production || n->clock.control)
        return false;
    clock_control *control = provider->controller(clock_lease_owns, n);
    if (!control || control->port.method != CLOCK_EDGE_ISR_TIMESTAMP ||
        control->port.tolerance_us != provider->tolerance_us)
        return false;
    n->clock.profile = *provider;
    n->clock.production = control;
    return true;
}

void node_control_destroy(node_control *n)
{
    if (!n)
        return;
    if (!node_control_unbind_clock(n)) return; // Retry until all capture writes are fenced.
    memory_observer_stop(&n->memory_watch, "shutdown");
    if (n->op.active) finish_operation(n, "cancelled", NULL, "shutdown");
    if (!rf_execution_abort(&n->rf,"host_shutdown",true)) return;
    if (!crypto_benchmark_destroy(&n->op.crypto)) return; // Retain failed cleanup for retry.
    walkie_destroy(&n->walkie);
    artifact_store_destroy(n->artifacts);
    wipe_bytes(n, sizeof(*n));
    free(n);
}
void node_control_link(node_control *n, bool connected)
{
    if (n->linked && !connected) {
        n->link_losses++;
        lose_owner(n, "disconnect");
        wipe_bytes(n->line, sizeof(n->line));
        n->used = 0;
        n->discard = false;
        n->replies.count = n->events.count = 0;
        n->replies.head = n->events.head = 0;
    }
    n->linked = connected;
}
void node_control_tick(node_control *n)
{
    int64_t time = now(n);
    if (n->owner[0] && time >= n->lease_until)
        lose_owner(n, "lease_expired");
    if (n->clock.control) {
        if (!clock_current(n)) node_control_unbind_clock(n);
        else clock_control_tick(n->clock.control);
    }
    if (n->walkie) walkie_tick(n->walkie, walkie_allowed(n, time));
    if (!n->linked) {
        publish_view(n, time);
        return;
    }
    n->oom=false;
    observation_sync(n);
    memory_observer_tick(&n->memory_watch);
#ifdef LORALAB_VOICE03_CONSUMER_ENABLED
    rf_execution_consumer_tick(&n->rf);
#endif
    rf_execution_tick(&n->rf);
#ifdef LORALAB_CLOCK_LOAD_ENABLED
    if (n->clock.control && n->clock.load.state != CLOCK_LOAD_IDLE) {
        const bool this_arm = !memcmp(n->clock.control->arm.scope.calibration_id.bytes,
                                       n->clock.scope.calibration_id.bytes, 16);
        if (!this_arm || n->clock.control->state == CLOCK_ARMED ||
            n->clock.control->state == CLOCK_MAPPED)
            clock_load_tick(&n->clock.load, n->port.context, n->port.now_us);
        else
            clock_load_stop(&n->clock.load, time);
    }
#endif
    operation *op = &n->op;
    if (!op->active && op->crypto) crypto_benchmark_destroy(&op->crypto);
    if (op->active && time >= op->deadline) {
        finish_operation(n, "failed", "TIMEOUT", "Operation deadline expired");
    } else if (op->active && op->waiting_ptt) {
        if (ptt_gate_step(&op->button, n->port.ptt_pressed(n->port.context), time)) {
            op->waiting_ptt = false;
            if (!n->port.audio.start(n->port.context, op->buffer, op->bytes / 2, true))
                finish_operation(n, "failed", "INTERNAL_ERROR", "PTT capture driver start failed");
        }
    } else if (op->active && op->benchmark) {
        // Pause at bounded queue pressure; never include serial work in a call sample.
        if (n->events.count + 2 <= n->events.capacity) {
            int64_t slice_start = now(n);
            for (unsigned i = 0; i < CRYPTO_BENCH_PAGE; i++) {
                crypto_benchmark_step(op->crypto);
                if (now(n) - slice_start >= 2000) break;
            }
            benchmark_page(n);
            crypto_benchmark_status progress = crypto_benchmark_progress(op->crypto);
            if (progress.failed) finish_operation(n, "failed", "INTERNAL_ERROR", "Benchmark output or timer verification failed");
            else if (progress.finished) finish_operation(n, "completed", NULL, NULL);
        }
    } else if (op->active && op->codec) {
        codec_clip_step(op->clip);
        op->codec_status = codec_clip_progress(op->clip);
        op->completed = op->codec_status.frames_completed;
        if (op->codec_status.error) finish_operation(n, "failed", artifact_error(op->codec_status.error), "Codec work failed before publication");
        else if (op->codec_status.complete) finish_operation(n, "completed", NULL, NULL);
    } else if (op->active && op->audio) {
        n->port.audio.poll(n->port.context, &op->audio_progress);
        if (op->audio_progress.failed)
            finish_operation(n, "failed", "INTERNAL_ERROR", op->audio_progress.underflows ?
                "Audio DMA deadline missed" : "Audio driver failed");
        else if (op->audio_progress.done) {
            if (op->audio_progress.samples == op->bytes / 2)
                finish_operation(n, "completed", NULL, NULL);
            else finish_operation(n, "failed", "INTERNAL_ERROR", "Audio sample count mismatch");
        }
    } else if (op->active) {
        uint32_t end = op->offset + 512;
        if (end > op->bytes)
            end = op->bytes;
        for (uint32_t i = op->offset; i < end; i++) {
            uint8_t pattern = (uint8_t)(i ^ (i >> 8) ^ op->completed);
            if (!op->verifying)
                op->buffer[i] = pattern;
            else if (op->buffer[i] != pattern) {
                finish_operation(n, "failed", "INTERNAL_ERROR",
                                 "Diagnostic memory verification failed");
                break;
            }
        }
        if (op->active) {
            op->offset = end;
            if (end == op->bytes) {
                op->offset = 0;
                if (op->verifying)
                    op->completed++;
                op->verifying = !op->verifying;
                if (op->completed == op->iterations)
                    finish_operation(n, "completed", NULL, NULL);
            }
        }
    }
    observation_sync(n);
    publish_view(n, time);
    if (time >= n->next_health) {
        n->oom = false;
        cJSON *data = health(n);
        emit(n, "health", data, n->op.active && n->op.run_id[0] ? n->op.run_id : rf_execution_busy(&n->rf)?n->rf.plan.run:NULL);
        n->next_health = time + 1000000;
    }
    if (n->diagnostics_pending && time >= n->next_diagnostic) {
        char message[161];
        snprintf(message, sizeof(message),
                 "Rejected input records: %" PRIu64 "; oversized=%" PRIu64 "; json=%" PRIu64
                 "; envelope=%" PRIu64,
                 n->diagnostics_pending, n->oversized, n->rejected_json, n->rejected_envelope);
        n->oom = false;
        cJSON *data = object(n);
        string(n, data, "severity", "warning");
        string(n, data, "code", "INVALID_ARGUMENT");
        string(n, data, "message", message);
        string(n, data, "related_command_id", NULL);
        emit(n, "diagnostic", data, NULL);
        n->diagnostics_pending = 0;
        n->next_diagnostic = time + 1000000;
    }
}
void node_control_feed(node_control *n, const uint8_t *bytes, size_t length)
{
    if (!n->linked)
        return;
    for (size_t i = 0; i < length; i++) {
        uint8_t byte = bytes[i];
        if (byte == '\n') {
            if (!n->discard) {
                if (n->used && n->line[n->used - 1] == '\r')
                    n->used--;
                n->line[n->used] = '\0';
                n->dispatching = true;
                node_control_tick(n); // Expire ownership before dispatch.
                process(n, n->used);
                n->dispatching = false;
            }
            wipe_bytes(n->line, sizeof(n->line));
            n->used = 0;
            n->discard = false;
        } else if (!n->discard) {
            if (n->used < sizeof(n->line) - 1)
                n->line[n->used++] = (char)byte;
            else {
                wipe_bytes(n->line, sizeof(n->line));
                n->used = 0;
                n->discard = true;
                n->oversized++;
                n->diagnostics_pending++;
            }
        }
    }
}
size_t node_control_output(node_control *n, char *destination, size_t capacity)
{
    record_queue *q = &n->replies;
    while (q->count && q->slots[q->head].clock_epoch) {
        record *r = &q->slots[q->head];
        if (clock_record_current(n, r->clock_epoch, r->clock_check, r->clock_pulse)) break;
        // A delayed writer must never release another epoch's record to a new owner.
        wipe_bytes(r, sizeof(*r));
        q->head = (q->head + 1) % q->capacity;
        q->count--;
        n->reply_drops++;
    }
    if (!q->count) q = &n->events;
    if (!q->count || capacity < q->slots[q->head].length)
        return 0;
    record *r = &q->slots[q->head];
    size_t length = r->length;
    memcpy(destination, r->bytes, length);
    q->head = (q->head + 1) % q->capacity;
    q->count--;
    return length;
}
