#include "display.h"
#include <Arduino.h>
#include <Wire.h>
extern "C" {
#include "generated/oled_board.h"
#include "display/oled_panel.h"
}

namespace Panel {
static char label;
static bool online;
static bool send(void *, const uint8_t *data, size_t n, unsigned) {
    Wire.beginTransmission(OLED_I2C_ADDRESS);
    size_t written = Wire.write(data, n);
    return Wire.endTransmission() == 0 && written == n;
}
static const oled_panel_port port{nullptr, send};
bool begin(char role) {
    label = role;
    pinMode(OLED_POWER_GPIO, OUTPUT);
    digitalWrite(OLED_POWER_GPIO, OLED_POWER_ON_LEVEL);
    pinMode(OLED_RESET_GPIO, OUTPUT);
    digitalWrite(OLED_RESET_GPIO, HIGH);
    delay(20);
    digitalWrite(OLED_RESET_GPIO, LOW);
    delay(10);
    digitalWrite(OLED_RESET_GPIO, HIGH);
    delay(20);
    Wire.setBufferSize(160);
    Wire.setTimeOut(15);
    online = Wire.begin(OLED_SDA_GPIO, OLED_SCL_GPIO, 400000) && oled_panel_initialize(port);
    return online;
}
bool working() { return online; }

bool show(node_view_state state, unsigned tx, unsigned rx, const char *detail) {
    if (!online) return false;
    node_view view{};
    view.role = label;
    view.state = state;
    view.tx_attempts = tx;
    view.delivered = rx;
    // Use the existing bitmap font and select only the relevant display rows.
    snprintf(view.error_code, sizeof view.error_code, "%s", detail);
    uint8_t rows[OLED_FRAME_BYTES], frame[OLED_FRAME_BYTES] = {};
    node_view_bitmap(&view, rows);
    memcpy(frame, rows, 128);
    memcpy(frame + 5*128, rows + 5*128, 128);
    memcpy(frame + 7*128, rows + 3*128, 128);
    for (int col = 0; col < 64; ++col) {
        uint16_t tall = 0;
        for (int b = 0; b < 8; ++b)
            if (rows[128 + col] & (1 << b)) tall |= 3U << (2*b);
        for (int i = 0; i < 2; ++i) {
            frame[2*128 + 2*col + i] = tall & 255;
            frame[3*128 + 2*col + i] = tall >> 8;
        }
    }
    online = oled_panel_frame(port, frame);
    return online;
}
}
