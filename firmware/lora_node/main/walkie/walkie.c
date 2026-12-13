#include <stdio.h>
#include <string.h>
#include "codec2_dependency.h"
#include "generated/walkie_profile.h"
#include "security/walkie_crypto.h"
#include "walkie/walkie.h"

#define PCM_BYTES (WALKIE_MAX_SAMPLES * 2U)
#define ENCODED_MAX ((WALKIE_MAX_SAMPLES / 160U) * 8U)
#define FRAME_MAX (WALKIE_HEADER_BYTES + WALKIE_FRAGMENT_BYTES + WALKIE_TAG_BYTES)
#define DEBOUNCE_US 50000LL
#define CODEC_SLICE_US 15000LL
#define RX_WINDOW_US 5000000U
#define TX_TIMEOUT_US 2000000U
#define RETRY_US 5000000LL
#define PEERS 4U

_Static_assert(ENCODED_MAX <= WALKIE_FRAGMENT_BYTES * WALKIE_MAX_FRAGMENTS, "Fragments must hold a full clip");
_Static_assert(FRAME_MAX <= 255, "Walkie frames must fit one LoRa packet");

typedef struct { bool used; uint32_t sender, boot, counter; } peer;

struct walkie {
    walkie_port port;
    walkie_state state;
    bool paired, active, saved_configured, audio_running, tx_pending, rx_pending;
    walkie_key *key;
    uint8_t pair[8];
    char pair_hex[17];
    node_radio_settings saved;
    uint8_t *pcm, *encoded, *received;
    codec2_clip_state *codec;
    bool raw, pressed;
    int64_t changed_us, retry_us;
    // Local message being encoded/sent, or remote message being decoded/played.
    uint32_t samples, codec_frames, codec_done, frame_counter, message_counter;
    uint8_t fragment, fragments;
    int64_t first_command_us, next_tx_us, busy_us;
    uint8_t frame[FRAME_MAX];
    // Remote message under reassembly.
    uint32_t rx_sender, rx_boot, rx_message;
    uint16_t rx_encoded, rx_samples;
    uint8_t rx_count, rx_have, rx_mask;
    int64_t rx_first_us, rx_last_us, rx_seen_us;
    float rssi_sum, snr_sum;
    unsigned next_peer;
    peer peers[PEERS];
    walkie_counters counters;
    walkie_last last, heard;
};

static int64_t now(walkie *w) { return w->port.now_us(w->port.context); }
static void put16(uint8_t *p, uint32_t v) { p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; }
static void put32(uint8_t *p, uint32_t v) { put16(p, v >> 16); put16(p + 2, v); }
static uint32_t get16(const uint8_t *p) { return (uint32_t)p[0] << 8 | p[1]; }
static uint32_t get32(const uint8_t *p) { return get16(p) << 16 | get16(p + 2); }

size_t walkie_frame_header(uint8_t h[40], const uint8_t pair[8], uint32_t sender, uint32_t boot,
    uint32_t counter, uint32_t message, uint8_t index, uint8_t count, uint16_t encoded,
    uint16_t samples, uint16_t body)
{
    memset(h, 0, WALKIE_HEADER_BYTES);
    memcpy(h, "LWK1", 4);
    h[4] = 1; // Voice fragment.
    h[5] = index;
    h[6] = count;
    put32(h + 8, sender); // Bytes 8-19 are the GCM nonce.
    put32(h + 12, boot);
    put32(h + 16, counter);
    put32(h + 20, message);
    put16(h + 24, encoded);
    put16(h + 26, samples);
    put16(h + 28, body);
    memcpy(h + 30, pair, 8);
    return WALKIE_HEADER_BYTES;
}

// Another owner (for example link-loss cleanup) may stop the radio and consume its event.
static bool radio_lost(const walkie *w)
{
    return !w->port.radio->operation && !w->port.radio->event_pending;
}

static void drain_radio(walkie *w)
{
    node_radio_event ignored;
    if (w->tx_pending || w->rx_pending) node_radio_stop(w->port.radio);
    while (node_radio_poll(w->port.radio, &ignored)) {}
    w->tx_pending = w->rx_pending = false;
}

static void free_buffer(walkie *w, uint8_t **buffer, size_t bytes)
{
    if (!*buffer) return;
    walkie_zeroize(*buffer, bytes);
    w->port.deallocate(w->port.context, *buffer);
    *buffer = NULL;
}

static void forget_partial(walkie *w)
{
    if (w->rx_count) w->counters.rx_incomplete++;
    w->rx_count = w->rx_have = w->rx_mask = 0;
    w->counters.frames_done = w->counters.frames_total = 0;
}

// Return the radio and audio exactly as the host left them; free all clip memory.
static void release(walkie *w)
{
    if (w->audio_running) w->port.audio.stop(w->port.context);
    w->audio_running = false;
    drain_radio(w);
    if (w->saved_configured) node_radio_configure(w->port.radio, &w->saved);
    else w->port.radio->configured = false; // The host still owes a configuration.
    if (w->codec) codec2_clip_destroy(w->codec);
    w->codec = NULL;
    free_buffer(w, &w->pcm, PCM_BYTES);
    free_buffer(w, &w->encoded, ENCODED_MAX);
    free_buffer(w, &w->received, ENCODED_MAX);
    forget_partial(w);
    w->active = false;
}

static void listen(walkie *w)
{
    w->state = w->rx_count ? WALKIE_RECEIVING : WALKIE_LISTENING;
    if (w->state == WALKIE_LISTENING) w->counters.frames_done = w->counters.frames_total = 0;
    w->rx_pending = node_radio_rx(w->port.radio, FRAME_MAX, RX_WINDOW_US);
    if (!w->rx_pending) { // The radio refused; rest and reacquire everything.
        release(w);
        w->state = WALKIE_FAILED;
        w->retry_us = now(w) + RETRY_US;
    }
}

static void activate(walkie *w)
{
    node_radio *r = w->port.radio;
    w->pcm = w->port.allocate(w->port.context, PCM_BYTES);
    w->encoded = w->port.allocate(w->port.context, ENCODED_MAX);
    w->received = w->port.allocate(w->port.context, ENCODED_MAX);
    w->saved = r->applied;
    w->saved_configured = r->configured;
    w->active = true;
    node_radio_settings settings = {
        .frequency_hz = WALKIE_FREQUENCY_HZ, .bandwidth_hz = WALKIE_BANDWIDTH_HZ,
        .spreading_factor = WALKIE_SPREADING_FACTOR,
        .coding_rate_denominator = WALKIE_CODING_RATE_DENOMINATOR,
        .tx_power_dbm = WALKIE_TX_POWER_DBM, .preamble_symbols = WALKIE_PREAMBLE_SYMBOLS,
    };
    if (!w->pcm || !w->encoded || !w->received || r->operation || r->event_pending ||
        !node_radio_configure(r, &settings)) {
        release(w);
        w->state = WALKIE_FAILED;
        w->retry_us = now(w) + RETRY_US;
        return;
    }
    // A button already held when walkie resumes must be released first.
    w->raw = w->pressed = w->port.ptt_pressed(w->port.context);
    w->changed_us = now(w);
    listen(w);
}

static bool button(walkie *w, int64_t t)
{
    bool raw = w->port.ptt_pressed(w->port.context);
    if (raw != w->raw) { w->raw = raw; w->changed_us = t; }
    else if (raw != w->pressed && t - w->changed_us >= DEBOUNCE_US) w->pressed = raw;
    return w->pressed;
}

static void start_recording(walkie *w, int64_t t)
{
    if (w->audio_running) w->port.audio.stop(w->port.context); // Talking cuts playback.
    w->audio_running = false;
    drain_radio(w);
    forget_partial(w);
    if (w->codec) codec2_clip_destroy(w->codec);
    w->codec = NULL;
    if (!w->port.audio.start(w->port.context, w->pcm, WALKIE_MAX_SAMPLES, true)) { listen(w); return; }
    w->audio_running = true;
    w->first_command_us = t;
    w->state = WALKIE_RECORDING;
}

static void start_codec(walkie *w, walkie_state state, uint32_t samples)
{
    w->samples = samples;
    w->codec_frames = (samples + 159) / 160;
    w->codec_done = 0;
    w->codec = codec2_clip_create();
    w->state = state;
    if (!w->codec) listen(w);
}

static void record(walkie *w, int64_t t)
{
    node_audio_progress progress;
    w->port.audio.poll(w->port.context, &progress);
    bool held = button(w, t);
    if (held && !progress.done && !progress.failed) return;
    w->port.audio.stop(w->port.context);
    w->audio_running = false;
    if (progress.failed || progress.samples < WALKIE_MIN_SAMPLES) { listen(w); return; }
    uint32_t samples = progress.samples > WALKIE_MAX_SAMPLES ? WALKIE_MAX_SAMPLES : progress.samples;
    uint32_t padded = (samples + 159) / 160 * 160;
    memset(w->pcm + samples * 2, 0, (padded - samples) * 2);
    start_codec(w, WALKIE_ENCODING, samples);
}

static void codec_slice(walkie *w, int64_t t)
{
    bool decoding = w->state == WALKIE_DECODING;
    while (w->codec_done < w->codec_frames && now(w) - t < CODEC_SLICE_US) {
        short frame[160];
        uint8_t *pcm = w->pcm + w->codec_done * 320;
        bool ok;
        if (decoding) {
            ok = codec2_decode_frame(w->codec, w->received + w->codec_done * 8, 8, frame, 160);
            for (unsigned i = 0; ok && i < 160; i++) {
                pcm[i * 2] = (uint8_t)((uint16_t)frame[i] & 255);
                pcm[i * 2 + 1] = (uint8_t)((uint16_t)frame[i] >> 8);
            }
        } else {
            for (unsigned i = 0; i < 160; i++)
                frame[i] = (short)(int16_t)(pcm[i * 2] | (uint16_t)pcm[i * 2 + 1] << 8);
            ok = codec2_encode_frame(w->codec, frame, 160, w->encoded + w->codec_done * 8, 8);
        }
        if (!ok) { codec2_clip_destroy(w->codec); w->codec = NULL; listen(w); return; }
        w->codec_done++;
    }
    if (w->codec_done < w->codec_frames) return;
    codec2_clip_destroy(w->codec);
    w->codec = NULL;
    if (decoding) {
        if (!w->port.audio.start(w->port.context, w->pcm, w->samples, false)) { listen(w); return; }
        w->audio_running = true;
        w->state = WALKIE_PLAYING;
        return;
    }
    uint32_t encoded = w->codec_frames * 8;
    w->fragments = (uint8_t)((encoded + WALKIE_FRAGMENT_BYTES - 1) / WALKIE_FRAGMENT_BYTES);
    w->fragment = 0;
    w->busy_us = 0;
    w->first_command_us = -1;
    w->next_tx_us = t;
    w->message_counter++;
    w->counters.frames_done = 0;
    w->counters.frames_total = w->fragments;
    w->state = WALKIE_SENDING;
}

static void send(walkie *w, int64_t t)
{
    uint32_t encoded = w->codec_frames * 8;
    node_radio_event event;
    if (w->tx_pending) {
        if (!node_radio_poll(w->port.radio, &event)) {
            if (radio_lost(w)) { w->tx_pending = false; listen(w); }
            return;
        }
        w->tx_pending = false;
        if (event.status != RADIO_DONE) { listen(w); return; }
        w->busy_us += event.done_us - event.command_us;
        if (w->first_command_us < 0) w->first_command_us = event.command_us;
        w->next_tx_us = event.done_us + WALKIE_GUARD_US;
        w->counters.frames_done = ++w->fragment;
        if (w->fragment == w->fragments) {
            w->counters.tx_messages++;
            w->last = (walkie_last){.valid = true, .tx = true, .message_id = w->message_counter,
                .sender_id = w->port.sender_id, .samples = w->samples, .encoded_bytes = encoded,
                .frames = w->fragments, .span_us = event.done_us - w->first_command_us,
                .radio_busy_us = w->busy_us, .completed_us = event.done_us};
            listen(w);
        }
        return;
    }
    if (t < w->next_tx_us) return;
    if (w->frame_counter == UINT32_MAX) { listen(w); return; } // Never reuse a nonce.
    uint32_t offset = (uint32_t)w->fragment * WALKIE_FRAGMENT_BYTES;
    uint32_t body = encoded - offset > WALKIE_FRAGMENT_BYTES ? WALKIE_FRAGMENT_BYTES : encoded - offset;
    walkie_frame_header(w->frame, w->pair, w->port.sender_id, w->port.boot_count, ++w->frame_counter,
        w->message_counter, w->fragment, w->fragments, (uint16_t)encoded, (uint16_t)w->samples,
        (uint16_t)body);
    size_t written = 0;
    bool sealed = walkie_seal(w->key, w->frame, w->encoded + offset, body,
        w->frame + WALKIE_HEADER_BYTES, sizeof(w->frame) - WALKIE_HEADER_BYTES, &written);
    node_radio_reference reference = {.session_id = (uint64_t)w->port.sender_id << 32 | w->port.boot_count,
        .frame_seq = w->frame_counter, .message_id = w->message_counter,
        .fragment_index = w->fragment, .attempt_index = 1};
    if (!sealed || written != body + WALKIE_TAG_BYTES ||
        !node_radio_tx(w->port.radio, w->frame, WALKIE_HEADER_BYTES + written, &reference, TX_TIMEOUT_US)) {
        listen(w);
        return;
    }
    w->tx_pending = true;
}

static bool fresh(walkie *w, uint32_t sender, uint32_t boot, uint32_t counter)
{
    for (unsigned i = 0; i < PEERS; i++) {
        peer *p = &w->peers[i];
        if (!p->used || p->sender != sender) continue;
        if (boot < p->boot || (boot == p->boot && counter <= p->counter)) return false;
        p->boot = boot;
        p->counter = counter;
        return true;
    }
    w->peers[w->next_peer++ % PEERS] = (peer){true, sender, boot, counter};
    return true;
}

static void receive(walkie *w, const node_radio_event *e, int64_t t)
{
    const uint8_t *h = e->bytes;
    size_t length = e->frame_bytes;
    if (length < WALKIE_HEADER_BYTES + WALKIE_TAG_BYTES + 8 || length > FRAME_MAX ||
        memcmp(h, "LWK1", 4) || memcmp(h + 30, w->pair, 8))
        return; // Not this pairing's traffic.
    uint32_t index = h[5], count = h[6], sender = get32(h + 8), boot = get32(h + 12);
    uint32_t counter = get32(h + 16), message = get32(h + 20), encoded = get16(h + 24);
    uint32_t samples = get16(h + 26), body = get16(h + 28);
    uint32_t expected = encoded > index * WALKIE_FRAGMENT_BYTES ? encoded - index * WALKIE_FRAGMENT_BYTES : 0;
    if (expected > WALKIE_FRAGMENT_BYTES) expected = WALKIE_FRAGMENT_BYTES;
    if (h[4] != 1 || h[7] || h[38] || h[39] || sender == w->port.sender_id || !counter || !message ||
        !samples || samples > WALKIE_MAX_SAMPLES || encoded != (samples + 159) / 160 * 8 ||
        count != (encoded + WALKIE_FRAGMENT_BYTES - 1) / WALKIE_FRAGMENT_BYTES || index >= count ||
        !body || body != expected || length != WALKIE_HEADER_BYTES + body + WALKIE_TAG_BYTES) {
        w->counters.rx_rejected++;
        return;
    }
    uint8_t plain[WALKIE_FRAGMENT_BYTES];
    size_t opened = 0;
    if (!walkie_open(w->key, h, h + WALKIE_HEADER_BYTES, body + WALKIE_TAG_BYTES, plain, sizeof(plain), &opened) ||
        opened != body || !fresh(w, sender, boot, counter)) {
        w->counters.rx_rejected++;
        return;
    }
    if (!w->rx_count || sender != w->rx_sender || boot != w->rx_boot || message != w->rx_message) {
        forget_partial(w);
        w->rx_sender = sender;
        w->rx_boot = boot;
        w->rx_message = message;
        w->rx_encoded = (uint16_t)encoded;
        w->rx_samples = (uint16_t)samples;
        w->rx_count = (uint8_t)count;
        w->rx_first_us = e->done_us;
        w->rssi_sum = w->snr_sum = 0;
    } else if (encoded != w->rx_encoded || samples != w->rx_samples || count != w->rx_count) {
        w->counters.rx_rejected++;
        return;
    }
    if (!(w->rx_mask & 1U << index)) {
        memcpy(w->received + index * WALKIE_FRAGMENT_BYTES, plain, body);
        w->rx_mask |= (uint8_t)(1U << index);
        w->rx_have++;
        w->rssi_sum += e->rssi_dbm;
        w->snr_sum += e->snr_db;
    }
    walkie_zeroize(plain, sizeof(plain));
    w->rx_last_us = e->done_us;
    w->rx_seen_us = t;
    w->counters.frames_done = w->rx_have;
    w->counters.frames_total = w->rx_count;
    if (w->rx_have < w->rx_count) return;
    w->counters.rx_messages++;
    w->last = (walkie_last){.valid = true, .message_id = message, .sender_id = sender,
        .samples = samples, .encoded_bytes = encoded, .frames = count,
        .span_us = w->rx_last_us - w->rx_first_us, .radio_busy_us = -1,
        .rssi_dbm = w->rssi_sum / (float)w->rx_have, .snr_db = w->snr_sum / (float)w->rx_have,
        .completed_us = e->done_us};
    w->heard = w->last;
    w->rx_count = w->rx_have = w->rx_mask = 0;
    start_codec(w, WALKIE_DECODING, samples);
}

static void listening(walkie *w, int64_t t)
{
    bool was = w->pressed;
    if (button(w, t) && !was) { start_recording(w, t); return; }
    if (w->rx_count && t - w->rx_seen_us > WALKIE_RX_TIMEOUT_US) {
        forget_partial(w);
        w->state = WALKIE_LISTENING;
    }
    node_radio_event event;
    if (!w->rx_pending || !node_radio_poll(w->port.radio, &event)) {
        if (!w->rx_pending || radio_lost(w)) { w->rx_pending = false; listen(w); }
        return;
    }
    w->rx_pending = false;
    if (event.kind == RADIO_EVENT_RX && event.status == RADIO_DONE && event.crc_ok) receive(w, &event, t);
    if (w->state == WALKIE_LISTENING || w->state == WALKIE_RECEIVING) listen(w);
}

static void playing(walkie *w, int64_t t)
{
    bool was = w->pressed;
    if (button(w, t) && !was) { start_recording(w, t); return; }
    node_audio_progress progress;
    w->port.audio.poll(w->port.context, &progress);
    if (!progress.done && !progress.failed) return;
    w->port.audio.stop(w->port.context);
    w->audio_running = false;
    listen(w);
}

void walkie_tick(walkie *w, bool allowed)
{
    if (!w) return;
    if (!w->paired || !allowed) {
        if (w->active) release(w);
        w->state = w->paired ? WALKIE_PAUSED : WALKIE_UNPAIRED;
        return;
    }
    int64_t t = now(w);
    if (!w->active) {
        if (w->state == WALKIE_FAILED && t < w->retry_us) return;
        activate(w);
        return;
    }
    switch (w->state) {
    case WALKIE_LISTENING: case WALKIE_RECEIVING: listening(w, t); break;
    case WALKIE_RECORDING: record(w, t); break;
    case WALKIE_ENCODING: case WALKIE_DECODING: codec_slice(w, t); break;
    case WALKIE_SENDING: send(w, t); break;
    case WALKIE_PLAYING: playing(w, t); break;
    default: break;
    }
}

walkie *walkie_create(walkie_port port)
{
    if (!port.now_us || !port.allocate || !port.deallocate || !port.ptt_pressed || !port.radio ||
        !port.audio.start || !port.audio.poll || !port.audio.stop) return NULL;
    walkie *w = port.allocate(port.context, sizeof(*w));
    if (!w) return NULL;
    memset(w, 0, sizeof(*w));
    w->port = port;
    w->state = WALKIE_UNPAIRED;
    return w;
}

static void drop_key(walkie *w)
{
    walkie_key_destroy(&w->key);
    w->paired = false;
    memset(w->pair, 0, sizeof(w->pair));
    w->pair_hex[0] = 0;
}

bool walkie_pair(walkie *w, const uint8_t key[16], const char pair_id[17])
{
    uint8_t pair[8];
    if (!w || !key || !pair_id || strlen(pair_id) != 16) return false;
    for (unsigned i = 0; i < 8; i++) {
        unsigned value;
        if (sscanf(pair_id + i * 2, "%2x", &value) != 1) return false;
        pair[i] = (uint8_t)value;
    }
    walkie_key *imported = NULL;
    if (!walkie_key_import(key, &imported)) return false;
    if (w->active) release(w);
    drop_key(w);
    w->key = imported;
    w->paired = true;
    memcpy(w->pair, pair, sizeof(pair));
    memcpy(w->pair_hex, pair_id, 17);
    memset(w->peers, 0, sizeof(w->peers)); // A new pairing starts a new replay domain.
    w->state = WALKIE_PAUSED;
    return true;
}

void walkie_unpair(walkie *w)
{
    if (!w) return;
    if (w->active) release(w);
    drop_key(w);
    w->state = WALKIE_UNPAIRED;
}

void walkie_destroy(walkie **owner)
{
    if (!owner || !*owner) return;
    walkie *w = *owner;
    walkie_unpair(w);
    walkie_port port = w->port;
    walkie_zeroize(w, sizeof(*w));
    port.deallocate(port.context, w);
    *owner = NULL;
}

walkie_state walkie_get_state(const walkie *w) { return w ? w->state : WALKIE_UNPAIRED; }
const char *walkie_pair_id(const walkie *w) { return w ? w->pair_hex : ""; }
walkie_counters walkie_get_counters(const walkie *w) { return w ? w->counters : (walkie_counters){0}; }
const walkie_last *walkie_last_message(const walkie *w) { return w && w->last.valid ? &w->last : NULL; }
const walkie_last *walkie_last_heard(const walkie *w) { return w && w->heard.valid ? &w->heard : NULL; }

const char *walkie_state_name(walkie_state state)
{
    static const char *const names[] = {"unpaired", "listening", "recording", "encoding", "sending",
        "receiving", "decoding", "playing", "paused", "failed"};
    return (unsigned)state < sizeof(names) / sizeof(names[0]) ? names[state] : "failed";
}
