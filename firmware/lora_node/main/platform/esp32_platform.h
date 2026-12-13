#pragma once
#include "control/node_control.h"

// Call once per boot; metadata strings remain valid for the firmware lifetime.
void esp32_platform_init(node_platform *platform);
// Optionally install the exact reviewed build preset before enrollment.
bool esp32_platform_install_clock(node_control *);
