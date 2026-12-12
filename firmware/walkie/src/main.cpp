#include <Arduino.h>
#include <algorithm>
#include <esp_mac.h>
#include <esp_heap_caps.h>
#include <nvs_flash.h>
#include <mbedtls/platform_util.h>
#include "audio_diagnostics.h"
#include "display.h"
#include "link.h"
#include "ptt.h"
#include "sound.h"
extern "C" {
#include "codec2_dependency.h"
// Arduino normally erases and reformats NVS on these two init failures.
// Never reformat the lab's identity partition from this standalone image.
esp_err_t __real_nvs_flash_init();
esp_err_t __wrap_nvs_flash_init() {
    const auto err = __real_nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND)
        return ESP_FAIL;
    return err;
}
}

namespace {
constexpr unsigned Samples = 24000, Bytes = Samples * 2;
constexpr uint8_t NodeA[] = {0x8c,0xfd,0x49,0xb5,0xb7,0x8c};
constexpr uint8_t NodeB[] = {0x44,0x1b,0xf6,0x6f,0x99,0xe4};
uint8_t role, encoded[1200];
unsigned sent, played;
bool healthy, haveCapture, haveDecoded, haveMonitor, haveStimulus;
int16_t *capture, *decoded, *monitor, *stimulus;
char command[104];
size_t position;
bool discard;
uint32_t lastByte;
bool receiving;
int64_t peerPlayingUntil;

void idle(const char *text = nullptr) {
    Ptt::rearm();
    receiving = false;
    Panel::show(Link::ready() ? VIEW_WAIT_PTT : VIEW_UNCLAIMED, sent, played,
                text ? text : Link::ready() ? "PRESS TO RECORD 3 S" : "PAIR BOTH OVER USB");
}

void status() {
    Link::status();
    Serial.printf("NODE C5 role=%c ok=%d oled=%d ptt_high=%d sent=%u played=%u heap=%u stack=%u\n",
        role ? 'A'+role-1 : '?', healthy, Panel::working(), !Ptt::pressed(), sent, played,
        (unsigned)ESP.getFreeHeap(), (unsigned)uxTaskGetStackHighWaterMark(nullptr));
}

// Gain is constant across the entire clip. No wrapping, and no unlimited gain in quiet rooms.
bool convert(const int16_t *source) {
    const bool encode = source != nullptr;
    const uint32_t start = millis();
    codec2_clip_state *state = codec2_clip_create();
    if (!state) return false;
    bool ok = true;
    int32_t mean = 0;
    float gain = 1;
    if (encode) {
        for (unsigned i = 0; i < Samples; ++i) mean += source[i];
        mean /= int32_t(Samples);
        int32_t peak = 0;
        for (unsigned i = 0; i < Samples; ++i) peak = std::max(peak, int32_t(abs(source[i]-mean)));
        gain = std::min(64.f, 14500.f / std::max<int32_t>(peak, 1));
        Serial.printf("INPUT gain=%.2f\n", gain);
    }
    for (unsigned f = 0; f < 150 && ok; ++f) {
        short block[160] = {};
        if (encode) {
            for (unsigned j = 0; j < 160; ++j)
                block[j] = short((source[160*f+j] - mean) * gain);
            ok = codec2_encode_frame(state, block, 160, encoded + 8*f, 8);
        } else {
            ok = codec2_decode_frame(state, encoded + 8*f, 8, block, 160);
            if (ok) memcpy(decoded + 160*f, block, sizeof block);
        }
        if (f % 10 == 9) delay(1);
    }
    codec2_clip_destroy(state);
    Serial.printf("CODEC %s %s ms=%lu\n", encode ? "ENCODE" : "DECODE",
                  ok ? "OK" : "FAIL", (unsigned long)(millis()-start));
    return ok;
}

enum class Source { Mic, Usb, Tone };

void talk(Source mode = Source::Mic) {
    const bool reference = mode != Source::Mic;
    if (!healthy || !Link::ready() || Link::busy()) {
        Serial.println("PTT NOT READY");
        return;
    }
    Link::suspend();
    haveCapture = false;
    if (mode == Source::Tone) {
        haveStimulus = false;
        Sound::makeTone(stimulus);
        Serial.println("SOURCE GENERATED TONE");
    } else if (reference) {
        if (!haveStimulus) { Serial.println("NO CLIP"); idle(); return; }
        Serial.println("SOURCE USB REFERENCE");
    } else {
        Panel::show(VIEW_CAPTURE, sent, played, "SPEAK NOW  3 SECONDS");
        haveCapture = Sound::record(capture);
        if (!haveCapture) { Serial.println("MIC FAIL"); idle("MIC ERROR"); return; }
    }
    const int16_t *source = reference ? stimulus : capture;
    Sound::stats(source);
    auto limits = std::minmax_element(source, source + Samples);
    if (*limits.first == *limits.second) {
        Serial.println("INPUT CONSTANT TX BLOCKED");
        idle(reference ? "EMPTY REFERENCE" : "MIC NO DATA");
        return;
    }
    Panel::show(VIEW_ENCODE, sent, played, mode == Source::Tone ? "TEST TONE  CODEC 2" :
                reference ? "USB TEST  CODEC 2" : "CODEC 2  3200");
    if (!convert(source)) { idle("CODEC ERROR"); return; }
    // A second press may finish encoding before the receiver drains its speaker.
    if (esp_timer_get_time() < peerPlayingUntil) {
        Panel::show(VIEW_PREPARING, sent, played, "WAIT FOR PLAYBACK");
        while (esp_timer_get_time() < peerPlayingUntil) delay(5);
    }
    Panel::show(VIEW_TX, sent, played, "LORA  AES GCM");
    bool ok = Link::sendClip(encoded);
    if (ok) {
        ++sent;
        peerPlayingUntil = esp_timer_get_time() + 5300000;
    }
    idle(ok ? "DELIVERED" : "NO ACK  TRY AGAIN");
}

void playback() {
    if (!haveDecoded) { Serial.println("NO CLIP"); return; }
    Link::suspend();
    Panel::show(VIEW_PLAY, sent, played, "RECEIVED  3 SECONDS");
    Serial.println("PLAY START");
    bool ok = Sound::play(decoded);
    if (ok) ++played;
    Serial.println(ok ? "PLAY OK samples=24000" : "PLAY FAIL");
    idle(ok ? "PRESS TO RECORD 3 S" : "SPEAKER ERROR");
}

bool provision(const char *hex) {
    if (strlen(hex) != 80) return false;
    uint8_t material[40] = {};
    bool ok = true;
    for (unsigned i = 0; i < 80; ++i) {
        int c = hex[i];
        if (c >= '0' && c <= '9') c -= '0';
        else if (c >= 'a' && c <= 'f') c -= 'a' - 10;
        else { ok = false; break; }
        material[i/2] = (material[i/2] << 4) | c;
    }
    uint64_t session = 0;
    for (unsigned i = 0; i < 8; ++i) session = (session << 8) | material[i];
    if (ok) ok = Link::provision(session, material+8, material+24);
    mbedtls_platform_zeroize(material, sizeof material);
    if (ok) {
        haveCapture = haveDecoded = haveMonitor = haveStimulus = false;
        peerPlayingUntil = 0;
        idle();
    }
    return ok;
}

void dump(const int16_t *pcm, bool valid) {
    if (!valid) { Serial.println("NO CLIP"); return; }
    auto bytes = reinterpret_cast<const uint8_t *>(pcm);
    Serial.printf("DATA 48000 %08lx\n", (unsigned long)AudioDiagnostics::crc32(bytes, Bytes));
    for (unsigned i = 0; i < Bytes; i+= 240) {
        if (Serial.write(bytes+i, 240) != 240) return;
        uint8_t ack;
        if (Serial.readBytes(&ack, 1) != 1 || ack != '+') return;
    }
    Serial.println("DATA END");
}

// Only STIMULUS and the explicit REFERENCE test use these bytes. PTT always records.
bool loadStimulus(const char *checksum) {
    char *end;
    unsigned long crc = strtoul(checksum, &end, 16);
    if (end-checksum != 8 || *end) return false;
    auto bytes = reinterpret_cast<uint8_t *>(stimulus);
    Serial.println("LOAD READY");
    for (unsigned i=0; i < Bytes; i+= 240) {
        if (Serial.readBytes(bytes+i, 240) != 240) return false;
        Serial.write('+');
    }
    return AudioDiagnostics::crc32(bytes, Bytes) == crc;
}

void dispatch() {
    if (!strcmp(command, "STATUS")) { status(); return; }
    if (!strcmp(command, "PADS")) {
        Sound::reportStartup();
        Serial.println("PADS END");
        return;
    }
    if (!healthy || Link::busy() || Ptt::testing()) { Serial.println("UNAVAILABLE"); return; }
    if (!strncmp(command, "PAIR ", 5)) {
        Serial.println(provision(command+5) ? "PAIR OK" : "PAIR FAIL");
    } else if (!strcmp(command, "DIAG")) {
        Link::suspend();
        Panel::show(VIEW_DIAGNOSTIC, sent, played, "CHECKING MIC CLOCKS");
        if (!Sound::diagnose()) {
            healthy = false;
            idle("RESET THEN PAIR AGAIN");
        } else idle();
    } else if (!strcmp(command, "BIAS")) {
        Link::suspend();
        Panel::show(VIEW_DIAGNOSTIC, sent, played, "CHECKING MIC INPUT");
        haveMonitor = false;
        Sound::biasTest(monitor);
        idle();
    } else if (!strcmp(command, "PROBE SD")) {
        Link::suspend();
        Panel::show(VIEW_DIAGNOSTIC, sent, played, "CHECK SD AT U2");
        if (Sound::probeData()) {
            Serial.println("PROBE END");
            idle();
        } else {
            Serial.println("PROBE FAIL");
            idle("CHECK MIC CLOCKS");
        }
    } else if (!strcmp(command, "BUTTON")) {
        Ptt::exercise();
    } else if (!strcmp(command, "DROP FINAL ACK")) {
        Serial.println(Link::testDropFinalAck() ? "DROP OK" : "DROP FAIL");
    } else if (!strcmp(command, "PTT")) {
        if (!Link::ready() || !Ptt::startPress()) Serial.println("PTT NOT READY");
    } else if (!strcmp(command, "REFERENCE")) {
        if (Ptt::exercise()) talk(Source::Usb);
    } else if (!strcmp(command, "SEND TONE")) {
        talk(Source::Tone);
    } else if (!strcmp(command, "SELF")) {
        Link::suspend();
        Panel::show(VIEW_DIAGNOSTIC, sent, played, "LISTEN FOR TONES");
        haveMonitor = Sound::listenToTone(monitor);
        if (haveMonitor) Sound::stats(monitor);
        Serial.println(haveMonitor ? "MONITOR OK" : "MONITOR FAIL");
        idle();
    } else if (!strcmp(command, "REPLAY")) {
        playback();
    } else if (!strcmp(command, "MONITOR")) {
        Link::suspend();
        haveMonitor = Sound::record(monitor);
        if (haveMonitor) Sound::stats(monitor);
        Serial.println(haveMonitor ? "MONITOR OK" : "MONITOR FAIL");
        idle();
    } else if (!strcmp(command, "TONE") || !strcmp(command, "STIMULUS")) {
        Link::suspend();
        Panel::show(VIEW_PLAY, sent, played, "LOCAL SPEAKER TEST");
        bool ok = *command == 'T' ? Sound::tone() : (haveStimulus && Sound::play(stimulus));
        Serial.println(ok ? "STIMULUS OK" : "STIMULUS FAIL");
        idle();
    } else if (!strncmp(command, "LOAD ", 5)) {
        Link::suspend();
        haveStimulus = loadStimulus(command+5);
        Serial.println(haveStimulus ? "LOAD OK" : "LOAD FAIL");
    } else if (!strcmp(command, "GET CAPTURE")) dump(capture, haveCapture);
    else if (!strcmp(command, "GET DECODED")) dump(decoded, haveDecoded);
    else if (!strcmp(command, "GET MONITOR")) dump(monitor, haveMonitor);
    else Serial.println("INVALID");
}

void usb() {
    if (position && millis()-lastByte > 1500) {
        mbedtls_platform_zeroize(command, sizeof command);
        position = 0;
        discard = true;
    }
    for (int i=0; i<128 && Serial.available(); ++i) {
        int c = Serial.read();
        lastByte = millis();
        if (c == '\r') continue;
        if (c == '\n') {
            command[position] = 0;
            if (position && !discard) dispatch();
            mbedtls_platform_zeroize(command, sizeof command);
            position = 0;
            discard = false;
            break;
        }
        if (position+1 >= sizeof command || c < 32 || c > 126) discard = true;
        if (!discard) command[position++] = char(c);
    }
}
}

void setup() {
    Serial.begin(115200);
    Serial.setTimeout(900);
    uint8_t mac[6];
    if (esp_efuse_mac_get_default(mac) != ESP_OK) return;
    role = !memcmp(mac, NodeA, 6) ? 1 : !memcmp(mac, NodeB, 6) ? 2 : 0;
    if (!role) return;
    const bool soundOk = Sound::begin();
    Ptt::begin();
    Panel::begin('A' + role - 1);
    Panel::show(VIEW_PREPARING, 0, 0, "C5  AUDIO AND RADIO");
    for (auto slot : {&capture, &decoded, &monitor, &stimulus}) {
        *slot = static_cast<int16_t *>(heap_caps_calloc(1, Bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT));
        if (!*slot) { Serial.println("PSRAM FAIL"); return; }
    }
    codec2_frame_format format{};
    healthy = soundOk && Link::begin(role) && codec2_dependency_query(3200, &format);
    idle(healthy ? nullptr : "STARTUP FAILURE");
    status();
}

void loop() {
    usb();
    if (healthy && Link::faulted()) {
        Ptt::cancelPress();
        healthy = false;
        idle("RESET THEN PAIR AGAIN");
    }
    if (healthy && Link::ready()) {
        if (Link::pollClip(encoded)) {
            Panel::show(VIEW_DECODE, sent, played, "8 AUTHENTICATED FRAMES");
            haveDecoded = convert(nullptr);
            if (haveDecoded) { Sound::stats(decoded); playback(); }
            else idle("DECODE ERROR");
        } else if (Link::busy()) {
            Ptt::cancelPress();
            if (!receiving) {
                receiving = true;
                Panel::show(VIEW_RX, sent, played, "LORA  AES GCM");
            }
        } else {
            if (receiving) idle("INCOMPLETE MESSAGE");
            if (Ptt::trigger()) talk();
        }
    }
    delay(2);
}
