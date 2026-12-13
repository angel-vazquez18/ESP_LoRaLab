#pragma once
#include <stdbool.h>
#include <stdint.h>
#include "memory/buffers.h"

typedef struct {
    uint32_t samples, dma_frames, underflows;
    bool done, failed;
    uint32_t raw_left_nonzero, raw_right_nonzero, raw_left_or, raw_right_or;
    // Microphone pad readback; nonzero only in the pin diagnostic image.
    uint32_t pin_reads, sck_transitions, ws_transitions, sd_transitions, sd_low_reads;
} node_audio_progress;

// stop must quiesce DMA before its borrowed buffer can be released.
typedef struct {
    bool playback, capture;
    bool (*start)(void *context, uint8_t *pcm, uint32_t samples, bool capture);
    void (*poll)(void *context, node_audio_progress *progress);
    void (*stop)(void *context);
    void (*memory_buffers)(void *context, node_memory_inventory *);
    const char *(*playback_start_error)(void);
} node_audio_port;
