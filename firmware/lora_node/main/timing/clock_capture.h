#pragma once

#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>

enum { CLOCK_CAPTURE_BURST = 32, CLOCK_CAPTURE_INTERVAL_US = 100000 };

typedef struct {
    uint32_t index;
    int64_t local_us;
} clock_capture_edge;

typedef enum {
    CLOCK_CAPTURE_IDLE,
    CLOCK_CAPTURE_ACTIVE,
    CLOCK_CAPTURE_BURST_READY,
    CLOCK_CAPTURE_STOPPED,
    CLOCK_CAPTURE_SHORT_BURST,
    CLOCK_CAPTURE_EXTRA_EDGE,
    CLOCK_CAPTURE_BAD_TIMESTAMP,
    CLOCK_CAPTURE_BAD_INTERVAL,
    CLOCK_CAPTURE_OVERFLOW,
    CLOCK_CAPTURE_INDEX_EXHAUSTED,
} clock_capture_state;

typedef struct {
    clock_capture_state state;
    uint32_t recorded;
    bool has_rejected_edge;
    clock_capture_edge rejected_edge;
} clock_capture_report;

// One instance per node/boot/capture identity. The consuming task also owns
// arm, stop, snapshot and reset, and quiesces the edge IRQ before each of them.
// One ISR may record concurrently with pop. Drain retained evidence before
// reset, which discards it. Reset once before the first arm.
typedef struct {
    clock_capture_edge slots[CLOCK_CAPTURE_BURST];
    atomic_uint published, consumed;
    clock_capture_state state;
    uint32_t count, tolerance_us;
    int64_t last_us;
    clock_capture_edge rejected;
    bool has_rejected_edge;
} clock_capture;

void clock_capture_reset(clock_capture *capture);
// Count is 32 for a finite burst or zero for continuous capture. The inclusive
// interval tolerance is 1..49999 us on either side of the 100000 us period.
bool clock_capture_arm(clock_capture *capture, uint32_t count, uint32_t tolerance_us);
// Pass the physical rising-edge timestamp from the same monotonic domain as RF.
// Index zero is the first observed edge. Pair peer counts/indexes before fitting.
void clock_capture_record(clock_capture *capture, int64_t local_us);
bool clock_capture_pop(clock_capture *capture, clock_capture_edge *edge);
void clock_capture_stop(clock_capture *capture);
clock_capture_report clock_capture_snapshot(const clock_capture *capture);
