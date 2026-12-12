#pragma once

namespace Ptt {
void begin();
bool pressed();
void rearm();
bool trigger();
// Test a press through the normal loop. Stop as soon as the gate fires.
bool startPress();
bool testing();
void cancelPress();
// Exercise the pad using only weak input bias. Never drive a closed switch high.
bool exercise();
}
