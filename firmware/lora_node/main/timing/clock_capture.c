#include "timing/clock_capture.h"
#include <limits.h>

// ESP32-S3 emits native word loads/stores and memory barriers for these cursors.
// The producer and consumer each own one cursor, so no atomic RMW is needed.
_Static_assert(UINT_MAX == UINT32_MAX && sizeof(atomic_uint) == 4 && _Alignof(atomic_uint) >= 4,
               "Edge capture requires aligned 32-bit atomic cursors");

void clock_capture_reset(clock_capture *c)
{
    atomic_init(&c->published, 0);
    atomic_init(&c->consumed, 0);
    c->state = CLOCK_CAPTURE_IDLE;
    c->count = c->tolerance_us = 0;
    c->last_us = 0;
    c->has_rejected_edge = false;
    c->rejected = (clock_capture_edge){0};
}

bool clock_capture_arm(clock_capture *c, uint32_t count, uint32_t tolerance_us)
{
    if (c->state != CLOCK_CAPTURE_IDLE || (count != 0 && count != CLOCK_CAPTURE_BURST) ||
        tolerance_us == 0 || tolerance_us >= CLOCK_CAPTURE_INTERVAL_US / 2)
        return false;
    c->count = count;
    c->tolerance_us = tolerance_us;
    c->state = CLOCK_CAPTURE_ACTIVE;
    return true;
}

void clock_capture_record(clock_capture *c, int64_t local_us)
{
    if (c->state != CLOCK_CAPTURE_ACTIVE && c->state != CLOCK_CAPTURE_BURST_READY) return;
    uint32_t index = atomic_load_explicit(&c->published, memory_order_relaxed);
    if (c->state == CLOCK_CAPTURE_BURST_READY) {
        c->state = CLOCK_CAPTURE_EXTRA_EDGE;
    } else if (index == UINT32_MAX) {
        c->state = CLOCK_CAPTURE_INDEX_EXHAUSTED;
    } else if (local_us < 0 || (index && local_us <= c->last_us)) {
        c->state = CLOCK_CAPTURE_BAD_TIMESTAMP;
    } else if (index && (local_us - c->last_us < CLOCK_CAPTURE_INTERVAL_US - c->tolerance_us ||
                         local_us - c->last_us > CLOCK_CAPTURE_INTERVAL_US + c->tolerance_us)) {
        c->state = CLOCK_CAPTURE_BAD_INTERVAL;
    } else if (index - atomic_load_explicit(&c->consumed, memory_order_acquire) ==
               CLOCK_CAPTURE_BURST) {
        c->state = CLOCK_CAPTURE_OVERFLOW;
    } else {
        clock_capture_edge *slot = &c->slots[index % CLOCK_CAPTURE_BURST];
        slot->index = index;
        slot->local_us = local_us;
        c->last_us = local_us;
        atomic_store_explicit(&c->published, index + 1, memory_order_release);
        if (c->count == index + 1) c->state = CLOCK_CAPTURE_BURST_READY;
        return;
    }
    // Preserve the first excluded observation alongside the readable valid prefix.
    c->rejected.index = index;
    c->rejected.local_us = local_us;
    c->has_rejected_edge = true;
}

bool clock_capture_pop(clock_capture *c, clock_capture_edge *edge)
{
    uint32_t index = atomic_load_explicit(&c->consumed, memory_order_relaxed);
    if (index == atomic_load_explicit(&c->published, memory_order_acquire)) return false;
    *edge = c->slots[index % CLOCK_CAPTURE_BURST];
    atomic_store_explicit(&c->consumed, index + 1, memory_order_release);
    return true;
}

void clock_capture_stop(clock_capture *c)
{
    if (c->state == CLOCK_CAPTURE_BURST_READY || (c->state == CLOCK_CAPTURE_ACTIVE && !c->count))
        c->state = CLOCK_CAPTURE_STOPPED;
    else if (c->state == CLOCK_CAPTURE_ACTIVE)
        c->state = CLOCK_CAPTURE_SHORT_BURST;
}

clock_capture_report clock_capture_snapshot(const clock_capture *c)
{
    return (clock_capture_report){
        .state = c->state,
        .recorded = atomic_load_explicit(&c->published, memory_order_relaxed),
        .has_rejected_edge = c->has_rejected_edge,
        .rejected_edge = c->rejected,
    };
}
