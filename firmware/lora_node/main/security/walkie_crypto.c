#include <stdlib.h>
#include "mbedtls/platform_util.h"
#include "psa/crypto.h"
#include "security/walkie_crypto.h"

struct walkie_key
{
    mbedtls_svc_key_id_t id;
};

bool walkie_key_import(const uint8_t key[16], walkie_key **owner)
{
    if (!key || !owner || *owner || psa_crypto_init() != PSA_SUCCESS)
        return false;
    walkie_key *imported = calloc(1, sizeof(*imported));
    if (!imported)
        return false;
    psa_key_attributes_t attributes = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_type(&attributes, PSA_KEY_TYPE_AES);
    psa_set_key_bits(&attributes, 128);
    psa_set_key_algorithm(&attributes, PSA_ALG_GCM);
    psa_set_key_usage_flags(&attributes, PSA_KEY_USAGE_ENCRYPT | PSA_KEY_USAGE_DECRYPT);
    psa_set_key_lifetime(&attributes, PSA_KEY_LIFETIME_VOLATILE);
    psa_status_t status = psa_import_key(&attributes, key, 16, &imported->id);
    psa_reset_key_attributes(&attributes);
    if (status != PSA_SUCCESS)
    {
        free(imported);
        return false;
    }
    *owner = imported;
    return true;
}

void walkie_key_destroy(walkie_key **owner)
{
    if (!owner || !*owner)
        return;
    psa_destroy_key((*owner)->id);
    mbedtls_platform_zeroize(*owner, sizeof(**owner));
    free(*owner);
    *owner = NULL;
}

bool walkie_seal(walkie_key *key, const uint8_t header[40], const uint8_t *body, size_t body_bytes,
                 uint8_t *sealed, size_t capacity, size_t *written)
{
    *written = 0;
    return key && psa_aead_encrypt(key->id, PSA_ALG_GCM, header + 8, 12, header, 40, body, body_bytes,
                                   sealed, capacity, written) == PSA_SUCCESS;
}

bool walkie_open(walkie_key *key, const uint8_t header[40], const uint8_t *sealed, size_t sealed_bytes,
                 uint8_t *body, size_t capacity, size_t *written)
{
    *written = 0;
    return key && psa_aead_decrypt(key->id, PSA_ALG_GCM, header + 8, 12, header, 40, sealed, sealed_bytes,
                                   body, capacity, written) == PSA_SUCCESS;
}

void walkie_zeroize(void *bytes, size_t length)
{
    mbedtls_platform_zeroize(bytes, length);
}
