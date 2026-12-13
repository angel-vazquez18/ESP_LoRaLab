#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "audio/audio_port.h"
#include "radio/node_radio.h"

// Standalone hold-to-talk voice between paired nodes. The owner decides when the
// radio/audio may be used; walkie_tick(..., false) releases both synchronously.
typedef enum {
    WALKIE_UNPAIRED, WALKIE_LISTENING, WALKIE_RECORDING, WALKIE_ENCODING, WALKIE_SENDING,
    WALKIE_RECEIVING, WALKIE_DECODING, WALKIE_PLAYING, WALKIE_PAUSED, WALKIE_FAILED
} walkie_state;

typedef struct {
    void *context;
    int64_t (*now_us)(void *);
    void *(*allocate)(void *, size_t);
    void (*deallocate)(void *, void *);
    bool (*ptt_pressed)(void *);
    node_audio_port audio;
    node_radio *radio;
    uint32_t sender_id, boot_count; // Together with a frame counter: a unique GCM nonce.
} walkie_port;

typedef struct {
    bool valid, tx;
    uint32_t message_id, sender_id, samples, encoded_bytes, frames;
    int64_t span_us, radio_busy_us, completed_us;
    float rssi_dbm, snr_db;
} walkie_last;

typedef struct {
    uint32_t tx_messages, rx_messages, rx_rejected, rx_incomplete;
    uint8_t frames_done, frames_total; // Progress of the current send/receive.
} walkie_counters;

typedef struct walkie walkie;
walkie *walkie_create(walkie_port port);
void walkie_destroy(walkie **owner);
// Imports the paired key as a volatile handle; the caller wipes its copy.
bool walkie_pair(walkie *, const uint8_t key[16], const char pair_id[17]);
void walkie_unpair(walkie *);
void walkie_tick(walkie *, bool allowed);
walkie_state walkie_get_state(const walkie *);
const char *walkie_state_name(walkie_state);
const char *walkie_pair_id(const walkie *); // Empty when unpaired.
walkie_counters walkie_get_counters(const walkie *);
const walkie_last *walkie_last_message(const walkie *);
const walkie_last *walkie_last_heard(const walkie *); // Latest received message.

// Frame layout helpers, exposed for checks.
#define WALKIE_NONCE_OFFSET 8U
size_t walkie_frame_header(uint8_t header[40], const uint8_t pair[8], uint32_t sender,
    uint32_t boot, uint32_t counter, uint32_t message, uint8_t index, uint8_t count,
    uint16_t encoded, uint16_t samples, uint16_t body);
