#include "ptt.h"
#include "pins.h"
#include <driver/gpio.h>
#include <esp_timer.h>
extern "C" {
#include "input/ptt_gate.h"
}

namespace Ptt {
static_assert(Pins::PTT_BUTTON == GPIO_NUM_39, "Carrier C5 PTT");
static ptt_gate gate;
static int64_t testStart;
static bool testingLow;

bool pressed() { return gpio_get_level(Pins::PTT_BUTTON) == 0; }
void rearm() { ptt_gate_arm(&gate, pressed(), esp_timer_get_time()); }
static bool step() { return ptt_gate_step(&gate, pressed(), esp_timer_get_time()); }

bool testing() { return testStart != 0; }

bool startPress() {
    if (testing() || pressed()) return false;
    rearm();
    testStart = esp_timer_get_time();
    return true;
}

void cancelPress() {
    if (!testing()) return;
    gpio_set_pull_mode(Pins::PTT_BUTTON, GPIO_PULLUP_ONLY);
    testStart = 0;
    testingLow = false;
    rearm();
    Serial.println("PTT TEST FAIL cancelled or timed out");
}

bool trigger() {
    if (testing()) {
        const auto elapsed = esp_timer_get_time() - testStart;
        if (elapsed > 300000 || (!testingLow && pressed())) {
            cancelPress();
            return false;
        }
        if (!testingLow && elapsed >= 80000) {
            if (gpio_set_pull_mode(Pins::PTT_BUTTON, GPIO_PULLDOWN_ONLY) != ESP_OK) {
                cancelPress();
                return false;
            }
            testingLow = true;
        }
    }
    if (!step()) return false;
    if (!testing()) return true;
    const bool restored = gpio_set_pull_mode(Pins::PTT_BUTTON, GPIO_PULLUP_ONLY) == ESP_OK;
    delay(2);
    if (!restored || pressed()) {
        cancelPress();
        return false;
    }
    testStart = 0;
    testingLow = false;
    Serial.println("PTT TEST gpio=39 idle=1 edges=1 OK main_loop=1");
    return true;
}

void begin() {
    pinMode(Pins::PTT_BUTTON, INPUT_PULLUP);
    rearm();
}

bool exercise() {
    if (pressed()) {
        Serial.println("PTT TEST gpio=39 idle=0 edges=0 FAIL");
        return false;
    }
    rearm();
    unsigned edges = 0;
    auto hold = [&](bool low, uint32_t ms) {
        if (gpio_set_pull_mode(Pins::PTT_BUTTON, low ? GPIO_PULLDOWN_ONLY : GPIO_PULLUP_ONLY)
            != ESP_OK) return false;
        delay(2);
        uint32_t start = millis();
        do {
            if (pressed() != low) return false;
            edges += step();
            delay(2);
        } while (millis() - start < ms);
        return true;
    };
    bool passed = hold(false, 70) && hold(true, 12) && hold(false, 70) && edges == 0
        && hold(true, 125) && edges == 1;
    gpio_set_pull_mode(Pins::PTT_BUTTON, GPIO_PULLUP_ONLY);
    delay(3);
    passed = passed && !pressed();
    Serial.printf("PTT TEST gpio=39 idle=%d edges=%u %s\n", !pressed(), edges,
                  passed ? "OK" : "FAIL");
    rearm();
    return passed;
}
}
