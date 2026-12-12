#pragma once

#include <stdint.h>

// All clips are exactly three seconds of signed 8 kHz mono PCM.
namespace Sound {
bool begin();
void reportStartup();
void biasTest(int16_t* scratch);
bool diagnose();
bool record(int16_t* pcm);
bool listenToTone(int16_t* pcm);
bool probeData();
void makeTone(int16_t* pcm);
bool play(const int16_t* pcm);
bool tone();
void stats(const int16_t* pcm);
}  // namespace Sound
