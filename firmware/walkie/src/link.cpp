#include "link.h"

#include <Arduino.h>
#include <esp_timer.h>
#include <mbedtls/gcm.h>
#include <mbedtls/platform_util.h>
#include <mbedtls/sha256.h>
#include <string.h>

extern "C" {
#include "radio/esp32_radio.h"
#include "radio/rf_fragments.h"
}

namespace Link {
namespace {
constexpr size_t Clip = 1200, Chunk = 160, Header = 40, Tag = RF_TAG_BYTES;
constexpr unsigned Pieces = (Clip + Chunk - 1) / Chunk;
constexpr unsigned Attempts = 3;
constexpr uint32_t TxUs = 250000, AckUs = 220000, RxUs = 10000000;
constexpr int64_t AckDelay = 20000, ReceiveGap = 1500000, FinalGrace = 800000;
constexpr node_radio_settings Modem = {915000000, 500000, 7, 5, 2, 16};
static_assert(Header + Chunk + Tag <= 255, "SX1262 packet capacity");

node_radio *radio;
uint8_t role;
uint64_t sessionId;
mbedtls_gcm_context txKey, rxKey;
bool keyed, sending;
// DATA and ACK share the sequence space of their transmitting peer. Never
// recycle a sequence on failure. Retries send the original sealed packet.
uint32_t txSequence, rxSequence, txMessage, rxMessage;
uint32_t badTags, rejected, duplicates, received, sent, ackFailures;
int64_t dropTestUntil;

enum class AckState { Idle, Delayed, Sending };
struct Assembly {
    uint8_t payload[Clip];
    unsigned count;
    int64_t dropFinalAckUntil;
    uint32_t firstSequence;
    uint8_t previous[Header + Chunk + Tag];
    size_t previousSize;
    int64_t expires, ackDue;
    AckState ack;
    float rssi, snr;
} input;

uint32_t get32(const uint8_t *p) {
    return uint32_t(p[0]) << 24 | uint32_t(p[1]) << 16 | uint32_t(p[2]) << 8 | p[3];
}
void put32(uint8_t *p, uint32_t x) {
    for (int i = 3; i >= 0; --i, x >>= 8) p[i] = uint8_t(x);
}
void reportHash(const uint8_t *encoded) {
    uint8_t digest[32];
    if (mbedtls_sha256(encoded, Clip, digest, 0) != 0) {
        Serial.println("unavailable");
        return;
    }
    const char digits[] = "0123456789abcdef";
    char hex[65] = {};
    for (unsigned i = 0; i < sizeof digest; ++i) {
        hex[2*i] = digits[digest[i] >> 4];
        hex[2*i+1] = digits[digest[i] & 15];
    }
    Serial.println(hex);
}

// v2 uses the session ID and frame sequence as the 96-bit GCM nonce.
// Authenticate all header bytes, including the ACK reference and geometry.
bool seal(uint8_t *wire, const uint8_t *plain, size_t n) {
    uint8_t empty = 0, unused = 0;
    return mbedtls_gcm_crypt_and_tag(&txKey, MBEDTLS_GCM_ENCRYPT, n, wire + 8, 12,
        wire, Header, n ? plain : &empty, n ? wire + Header : &unused,
        Tag, wire + Header + n) == 0;
}
bool openFrame(const uint8_t *wire, uint8_t *plain, size_t n) {
    uint8_t empty = 0, unused = 0;
    if (mbedtls_gcm_auth_decrypt(&rxKey, n, wire + 8, 12, wire, Header,
            wire + Header + n, Tag, n ? wire + Header : &empty, n ? plain : &unused) == 0)
        return true;
    ++badTags;
    return false;
}
void stopRadio() {
    if (!radio) return;
    if (radio->operation) node_radio_stop(radio);
    node_radio_event discard;
    node_radio_poll(radio, &discard);
}
void clearAssembly() {
    mbedtls_platform_zeroize(&input, sizeof input);
}
bool waitEvent(node_radio_event &event) {
    // The driver programs a finite chip timeout and checks a software deadline.
    while (radio->operation || radio->event_pending) {
        if (node_radio_poll(radio, &event)) return true;
        delay(1);
    }
    return false;
}
bool awaitAck(const uint8_t *data) {
    const int64_t until = esp_timer_get_time() + AckUs;
    for (;;) {
        const int64_t left = until - esp_timer_get_time();
        if (left <= 0 || !node_radio_rx(radio, Header + Tag, uint32_t(left))) return false;
        node_radio_event e;
        if (!waitEvent(e) || e.status == RADIO_TIMEOUT || e.status == RADIO_FAILED) return false;
        if (e.status != RADIO_DONE || !e.crc_ok || e.frame_bytes != Header + Tag) continue;
        const uint8_t *a = e.bytes;
        // Compare every invariant field with the exact outstanding DATA header.
        if (memcmp(a, data, 3) || a[3] != 2 || a[4] != 1 || a[5] != data[6] ||
            a[6] != data[5] || memcmp(a+7, data+7, 9) || get32(a+16) <= rxSequence ||
            memcmp(a+20, data+20, 12) || a[32] || a[33] ||
            memcmp(a+34, data+16, 4) || a[38] || a[39] || !openFrame(a, nullptr, 0)) {
            ++rejected;
            continue;
        }
        rxSequence = get32(a+16);
        return true;
    }
}
bool transmit(const uint8_t *encoded, const rf_message_plan &plan, unsigned &attempts,
              unsigned &acked) {
    const int64_t deadline = esp_timer_get_time() + 13000000;
    for (uint16_t i = 0; i < Pieces; ++i) {
        uint8_t wire[Header + Chunk + Tag];
        const size_t offset = i * Chunk, n = Clip - offset < Chunk ? Clip - offset : Chunk;
        if (rf_message_header(&plan, i, wire) != Header || !seal(wire, encoded + offset, n))
            return false;
        for (uint8_t attempt = 1; attempt <= Attempts; ++attempt) {
            if (esp_timer_get_time() >= deadline) return false;
            if (attempt > 1) delay(24 + role * 5);
            node_radio_reference ref{sessionId, plan.first_sequence + i, plan.message_id, i, attempt};
            if (!node_radio_tx(radio, wire, Header + n + Tag, &ref, TxUs)) return false;
            ++attempts;
            node_radio_event tx;
            if (!waitEvent(tx) || tx.status == RADIO_FAILED) return false;
            if (tx.status == RADIO_DONE && awaitAck(wire)) {
                ++acked;
                // Let the peer return to RX after observing its TX-done IRQ.
                if (i + 1 < Pieces) delay(16);
                break;
            }
            if (attempt == Attempts || !ready()) return false;
        }
    }
    return acked == Pieces;
}

bool startAck() {
    if (txSequence == UINT32_MAX) return false;
    uint8_t ack[Header + Tag];
    memcpy(ack, input.previous, Header);
    ack[3] = 2;
    ack[4] = 1;
    ack[5] = role;
    ack[6] = 3 - role;
    memcpy(ack + 34, ack + 16, 4);
    put32(ack + 16, ++txSequence);
    ack[32] = ack[33] = 0;
    if (!seal(ack, nullptr, 0)) return false;
    const node_radio_reference ref{sessionId, txSequence, rxMessage, uint16_t(input.count-1), 1};
    return node_radio_tx(radio, ack, sizeof ack, &ref, TxUs);
}
bool acceptData(const node_radio_event &e) {
    rf_data_view h;
    if (!rf_data_inspect(e.bytes, e.frame_bytes, Chunk, &h) || h.session != sessionId ||
        h.source != 3 - role || h.destination != role || h.flags != 3 || h.content != 1 ||
        h.message_bytes != Clip || h.fragment_count != Pieces) return false;

    if (h.frame_sequence <= rxSequence) {
        // Only the exact last authenticated packet can solicit another ACK.
        // Never reinsert its data, restart the deadline or deliver it twice.
        if (!input.count || e.frame_bytes != input.previousSize ||
            memcmp(input.previous, e.bytes, e.frame_bytes)) return false;
        ++duplicates;
    } else {
        if (input.count == Pieces) return false;
        const bool first = h.fragment_index == 0 && h.message_id > rxMessage;
        if (!first && (!input.count || h.message_id != rxMessage ||
                       h.fragment_index != input.count ||
                       h.frame_sequence != input.firstSequence + input.count)) return false;
        uint8_t plain[Chunk];
        if (!openFrame(e.bytes, plain, h.body_bytes)) return false;
        if (first) {
            clearAssembly();
            input.dropFinalAckUntil = dropTestUntil;
            dropTestUntil = 0;
            rxMessage = h.message_id;
            input.firstSequence = h.frame_sequence;
        }
        memcpy(input.payload + input.count * Chunk, plain, h.body_bytes);
        mbedtls_platform_zeroize(plain, sizeof plain);
        rxSequence = h.frame_sequence;
        memcpy(input.previous, e.bytes, e.frame_bytes);
        input.previousSize = e.frame_bytes;
        input.rssi = e.rssi_dbm;
        input.snr = e.snr_db;
        ++input.count;
        input.expires = e.done_us + (input.count == Pieces ? FinalGrace : ReceiveGap);
        if (input.count == Pieces && e.done_us < input.dropFinalAckUntil) {
            // Consume only the first ACK. An identical retry still follows the
            // duplicate path above and cannot append or publish the clip twice.
            input.dropFinalAckUntil = 0;
            Serial.printf("LINK TEST FINAL ACK SKIPPED msg=%lu\n", (unsigned long)rxMessage);
            return true;
        }
    }
    input.ackDue = e.done_us + AckDelay;
    input.ack = AckState::Delayed;
    return true;
}
} // namespace

bool begin(uint8_t localRole) {
    if (radio || (localRole != 1 && localRole != 2)) return false;
    role = localRole;
    radio = esp32_radio_init();
    const bool ok = radio && radio->available && node_radio_configure(radio, &Modem);
    if (!ok) status();
    return ok;
}

bool ready() { return radio && radio->available && radio->configured && keyed; }
bool faulted() {
    if (radio && radio->available && radio->configured) return false;
    suspend();
    keyed = false;
    mbedtls_gcm_free(&txKey);
    mbedtls_gcm_free(&rxKey);
    status();
    return true;
}
bool busy() { return sending || input.count != 0; }

bool testDropFinalAck() {
    const int64_t now = esp_timer_get_time();
    if (!ready() || busy() || now < dropTestUntil) return false;
    dropTestUntil = now + 10000000;
    return true;
}

bool provision(uint64_t session, const uint8_t *keyA, const uint8_t *keyB) {
    if (!radio || !radio->configured || !session || session == sessionId || busy() ||
        !keyA || !keyB || !memcmp(keyA, keyB, 16)) return false;
    suspend();
    keyed = false;
    mbedtls_gcm_free(&txKey);
    mbedtls_gcm_free(&rxKey);
    mbedtls_gcm_init(&txKey);
    mbedtls_gcm_init(&rxKey);
    if (!radio->available ||
        mbedtls_gcm_setkey(&txKey, MBEDTLS_CIPHER_ID_AES, role == 1 ? keyA : keyB, 128) ||
        mbedtls_gcm_setkey(&rxKey, MBEDTLS_CIPHER_ID_AES, role == 1 ? keyB : keyA, 128)) {
        mbedtls_gcm_free(&txKey);
        mbedtls_gcm_free(&rxKey);
        return false;
    }
    sessionId = session;
    txSequence = rxSequence = txMessage = rxMessage = 0;
    keyed = true;
    return true;
}

void suspend() {
    stopRadio();
    clearAssembly();
    dropTestUntil = 0;
}

bool sendClip(const uint8_t *encoded) {
    if (!ready() || busy() || !encoded || txSequence > UINT32_MAX - Pieces) return false;
    suspend();
    rf_message_plan plan;
    if (!rf_message_plan_init(&plan, sessionId, txSequence + 1, ++txMessage,
                              role, 3-role, 1, true, true, Clip, Chunk)) return false;
    txSequence += Pieces;
    sending = true;
    unsigned attempts = 0, acked = 0;
    const bool ok = transmit(encoded, plan, attempts, acked);
    stopRadio();
    sending = false;
    if (ok) ++sent;
    Serial.printf("LINK TX %s msg=%lu fragments=%u acks=%u attempts=%u bytes=%u sha256=",
        ok ? "OK" : "FAIL", (unsigned long)txMessage, Pieces, acked, attempts, unsigned(Clip));
    reportHash(encoded);
    return ok;
}

bool pollClip(uint8_t *encoded) {
    if (!ready() || sending || !encoded) return false;
    const int64_t now = esp_timer_get_time();
    if (input.ack == AckState::Delayed) {
        if (now >= input.ackDue) {
            if (startAck()) input.ack = AckState::Sending;
            else { ++ackFailures; input.ack = AckState::Idle; }
        }
        return false;
    }
    if (input.ack == AckState::Sending) {
        node_radio_event ack;
        if (!node_radio_poll(radio, &ack)) return false;
        if (ack.status != RADIO_DONE) ++ackFailures;
        input.ack = AckState::Idle;
    }
    if (input.count && now >= input.expires) {
        stopRadio();
        dropTestUntil = 0;
        const bool complete = input.count == Pieces;
        if (complete) {
            memcpy(encoded, input.payload, Clip);
            ++received;
            Serial.printf("LINK RX OK msg=%lu fragments=%u authenticated=%u bytes=%u sha256=",
                (unsigned long)rxMessage, Pieces, Pieces, unsigned(Clip));
            reportHash(encoded);
            Serial.printf("LINK SIGNAL last_rssi_dbm=%.1f last_snr_db=%.2f\n", input.rssi, input.snr);
        } else {
            Serial.printf("LINK RX EXPIRED msg=%lu fragments=%u\n", (unsigned long)rxMessage, input.count);
        }
        clearAssembly();
        return complete;
    }
    node_radio_event e;
    if (node_radio_poll(radio, &e) && e.status == RADIO_DONE && e.crc_ok) {
        if (acceptData(e)) return false;
        ++rejected;
    }
    if (ready() && !radio->operation && !radio->event_pending && !node_radio_rx(radio, 255, RxUs))
        status();
    return false;
}

void status() {
    Serial.printf("LINK STATUS role=%u radio=%u ready=%u busy=%u tx=%lu rx=%lu bad_tags=%lu "
                  "rejected=%lu duplicates=%lu ack_errors=%lu error=%s\n",
        unsigned(role), unsigned(radio && radio->configured), unsigned(ready()), unsigned(busy()),
        (unsigned long)sent, (unsigned long)received, (unsigned long)badTags,
        (unsigned long)rejected, (unsigned long)duplicates, (unsigned long)ackFailures,
        radio && radio->error ? radio->error : "none");
}
} // namespace Link
