#pragma once

#include "security/crypto_benchmark.h"
#include <stdint.h>

enum {
    CLOCK_LOAD_PERIOD_US = 100000,
    CLOCK_LOAD_LATE_US = 25000,
    CLOCK_LOAD_BYTES = 160,
    CLOCK_LOAD_CALLS = 16,
    CLOCK_LOAD_RING = 32,
    CLOCK_LOAD_PAGE = 8,
    CLOCK_LOAD_MAX_BATCHES = 1251,
};

typedef enum {
    CLOCK_LOAD_IDLE,
    CLOCK_LOAD_RUNNING,
    CLOCK_LOAD_STOPPED,
    CLOCK_LOAD_FAILED,
} clock_load_state;

typedef struct {
    int64_t scheduled, started, finished;
} clock_load_batch;

typedef struct {
    crypto_benchmark *worker;
    clock_load_state state;
    int64_t started, deadline, terminal, next;
    uint32_t produced, drained;
    uint8_t profile[32];
    clock_load_batch batches[CLOCK_LOAD_RING];
} clock_load;

bool clock_load_start(clock_load *, int64_t now, int64_t deadline, const uint8_t profile[32],
                      void *context, int64_t (*now_us)(void *));
bool clock_load_stop(clock_load *, int64_t now);
void clock_load_tick(clock_load *, void *context, int64_t (*now_us)(void *));
