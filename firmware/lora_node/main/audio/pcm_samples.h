#pragma once
#include <stdint.h>
// Signed high 16 bits of a 32-bit slot, times the profile's saturating input gain.
int16_t pcm_input_sample(uint32_t slot);
// Signed little-endian sample divided toward zero by the profile's output denominator.
int16_t pcm_output_sample(const uint8_t *source);
// Mono to equal stereo slots using pcm_output_sample.
void pcm_output_stereo(const uint8_t *source, int16_t *target, uint32_t samples);
