#pragma once

#include <stdint.h>

// One owner calls this API from the main loop. Both clip buffers are 1200 bytes.
namespace Link {
bool begin(uint8_t role);
// Supply a fresh, nonzero session ID and independent 16-byte keys for A and B.
bool provision(uint64_t session, const uint8_t *keyA, const uint8_t *keyB);
bool ready();
bool faulted();
bool busy();
// Bench only. Omit the first final ACK of the next clip within 10 seconds.
bool testDropFinalAck();
bool sendClip(const uint8_t *encoded);
// Poll even while busy. Only a complete authenticated clip changes the output.
bool pollClip(uint8_t *encoded);
void suspend();
void status();
}
