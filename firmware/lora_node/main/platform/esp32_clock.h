#pragma once

#include "timing/clock_control.h"

typedef bool (*esp32_clock_owner)(void *, const clock_control_scope *);

// Called once by the serialized controller. Pin approval is provided by the
// board composition. Initialization leaves both pins untouched.
clock_control *esp32_clock_init(int input_gpio, int source_gpio, uint32_t tolerance_us,
                               esp32_clock_owner owned, void *owner_context);
