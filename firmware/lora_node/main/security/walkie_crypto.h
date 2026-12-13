#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// AES-128-GCM for paired walkie frames: nonce = header[8:20], AAD = whole header.
typedef struct walkie_key walkie_key;
bool walkie_key_import(const uint8_t key[16], walkie_key **owner); // *owner starts NULL.
void walkie_key_destroy(walkie_key **owner);
bool walkie_seal(walkie_key *, const uint8_t header[40], const uint8_t *body, size_t body_bytes,
                 uint8_t *sealed, size_t capacity, size_t *written);
bool walkie_open(walkie_key *, const uint8_t header[40], const uint8_t *sealed, size_t sealed_bytes,
                 uint8_t *body, size_t capacity, size_t *written);
void walkie_zeroize(void *bytes, size_t length);
