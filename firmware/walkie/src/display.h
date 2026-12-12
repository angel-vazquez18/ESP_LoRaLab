#pragma once
extern "C" {
#include "display/node_view.h"
}

namespace Panel {
bool begin(char role);
bool show(node_view_state state, unsigned tx, unsigned rx, const char *detail);
bool working();
}
