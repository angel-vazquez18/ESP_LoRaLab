#include "timing/clock_load.h"

#include <string.h>

bool clock_load_start(clock_load *load, int64_t now, int64_t deadline,
                      const uint8_t profile[32], void *context, int64_t (*now_us)(void *))
{
    if (load->state != CLOCK_LOAD_IDLE || load->worker || now < 0 || deadline <= now)
        return false;
    crypto_benchmark *worker = crypto_benchmark_create(
        CLOCK_LOAD_BYTES, CRYPTO_BENCH_MAX_ITERATIONS, context, now_us);
    if (!worker)
        return false;
    *load = (clock_load){.worker = worker, .state = CLOCK_LOAD_RUNNING,
                         .started = now, .deadline = deadline, .next = now};
    memcpy(load->profile, profile, sizeof(load->profile));
    return true;
}

bool clock_load_stop(clock_load *load, int64_t now)
{
    if (load->state == CLOCK_LOAD_RUNNING) {
        load->state = CLOCK_LOAD_STOPPED;
        load->terminal = now;
    }
    return crypto_benchmark_destroy(&load->worker);
}

static void fail(clock_load *load, int64_t now)
{
    load->state = CLOCK_LOAD_FAILED;
    load->terminal = now;
    clock_load_stop(load, now);
}

void clock_load_tick(clock_load *load, void *context, int64_t (*now_us)(void *))
{
    if (load->state != CLOCK_LOAD_RUNNING) {
        clock_load_stop(load, now_us(context));
        return;
    }
    const int64_t start = now_us(context);
    if (start >= load->deadline) {
        clock_load_stop(load, start);
        return;
    }
    if (start < load->next)
        return;
    if (start - load->next > CLOCK_LOAD_LATE_US || load->produced >= CLOCK_LOAD_MAX_BATCHES ||
        load->produced - load->drained == CLOCK_LOAD_RING) {
        fail(load, start);
        return;
    }
    int64_t first = -1, last = -1;
    for (unsigned n = 0; n < CLOCK_LOAD_CALLS; n++) {
        // Execute the existing verified public-vector worker. Each internal page
        // contains a real checked call. Only its local execution span is retained.
        crypto_benchmark_step(load->worker);
        const crypto_benchmark_page *page = crypto_benchmark_pending(load->worker);
        const crypto_benchmark_sample *sample = page ? &page->samples[0] : NULL;
        if (!sample || page->count != 1 || !sample->checked || page->path >= 3 ||
            sample->start_us > INT64_MAX || sample->end_us > INT64_MAX ||
            (int64_t)sample->start_us < start || (int64_t)sample->start_us < last ||
            (int64_t)sample->end_us >= load->deadline) {
            fail(load, now_us(context));
            return;
        }
        if (first < 0)
            first = (int64_t)sample->start_us;
        last = (int64_t)sample->end_us;
        crypto_benchmark_ack(load->worker);
    }
    load->batches[load->produced++ % CLOCK_LOAD_RING] = (clock_load_batch){
        .scheduled = load->next, .started = first, .finished = last};
    load->next += CLOCK_LOAD_PERIOD_US;
}
