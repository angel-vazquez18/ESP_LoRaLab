#ifdef ESP_PLATFORM
#include "sdkconfig.h"
#endif
#include "pcm_samples.h"
#include "generated/audio_profile.h"

int16_t pcm_input_sample(uint32_t slot)
{
    int32_t value = slot >> 16; // 24-bit MSB-aligned input: discard its low eight data bits.
    if (value & 0x8000) value -= 65536;
    value *= AUDIO_INPUT_GAIN; // Declared profile gain; saturate rather than wrap.
    if (value > INT16_MAX) value = INT16_MAX;
    if (value < INT16_MIN) value = INT16_MIN;
    return (int16_t)value;
}

int16_t pcm_output_sample(const uint8_t *source)
{
    int32_t value = source[0] | ((uint32_t)source[1] << 8);
    if (value & 0x8000) value -= 65536;
    return (int16_t)(value / AUDIO_OUTPUT_GAIN_DENOMINATOR);
}

void pcm_output_stereo(const uint8_t *source, int16_t *target, uint32_t samples)
{
    for (uint32_t i = 0; i < samples; i++)
        target[i * 2] = target[i * 2 + 1] = pcm_output_sample(source + i * 2);
}
