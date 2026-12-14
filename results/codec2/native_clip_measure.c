/* Host harness for the integrated codec_clip worker and committed artifact store. */
#include <CommonCrypto/CommonDigest.h>
#include <inttypes.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "audio/codec_clip.h"
#include "protocol/chunk_bytes.h"

static const char owner[] = "00000000-0000-4000-8000-000000000000";
static const char source_id[] = "00000000-0000-4000-8000-000000000001";
static const char encoded_id[] = "00000000-0000-4000-8000-000000000002";
static const char decoded_id[] = "00000000-0000-4000-8000-000000000003";

static void require(bool condition, const char *message)
{
    if (!condition) {
        fprintf(stderr, "%s\n", message);
        exit(EXIT_FAILURE);
    }
}

static void *allocate(void *context, size_t size)
{
    (void)context;
    return malloc(size);
}

static void deallocate(void *context, void *bytes)
{
    (void)context;
    free(bytes);
}

static bool sha256(void *context, const void *bytes, size_t size, uint8_t digest[32])
{
    (void)context;
    return size <= UINT_MAX && CC_SHA256(bytes, (CC_LONG)size, digest) == digest;
}

static int64_t now_us(void *context)
{
    (void)context;
    const uint64_t nanoseconds = clock_gettime_nsec_np(CLOCK_MONOTONIC);
    require(nanoseconds != 0, "Unable to read host monotonic time");
    return (int64_t)(nanoseconds / 1000);
}

static void measure(artifact_store *store, unsigned run, bool decode)
{
    const char *input_id = decode ? encoded_id : source_id;
    const char *output_id = decode ? decoded_id : encoded_id;
    codec_clip *clip = NULL;
    const codec_clip_port port = {
        .allocate = allocate, .deallocate = deallocate, .sha256 = sha256, .now_us = now_us,
    };
    const int64_t started = now_us(NULL);
    require(codec_clip_create(store, owner, input_id, output_id, decode, port, &clip) ==
                ARTIFACT_OK, "Unable to start clip operation");
    codec_clip_status status;
    for (unsigned step = 0; step < 151; ++step) {
        codec_clip_step(clip);
        status = codec_clip_progress(clip);
        require(status.error == ARTIFACT_OK, "Clip worker reported an error");
        if (status.complete)
            break;
    }
    const int64_t elapsed = now_us(NULL) - started;
    require(status.complete && status.frames_completed == 150 && status.padded_samples == 0 &&
                status.samples_completed == 24000, "Wrong clip completion geometry");
    codec_clip_destroy(&clip);

    const artifact_manifest *manifest = artifact_store_find(store, output_id);
    const void *bytes = NULL;
    size_t length = 0;
    require(manifest && manifest->state == ARTIFACT_COMMITTED, "Output was not committed");
    require(artifact_store_acquire(store, output_id, &bytes, &length) == ARTIFACT_OK &&
                length == manifest->length_bytes, "Output length disagrees with manifest");
    uint8_t digest[32];
    char digest_hex[65];
    require(sha256(NULL, bytes, length, digest), "Could not hash output readback");
    for (size_t index = 0; index < sizeof(digest); ++index)
        snprintf(digest_hex + 2 * index, 3, "%02x", (unsigned)digest[index]);
    require(strcmp(manifest->sha256, digest_hex) == 0, "Output readback hash disagrees with manifest");
    artifact_store_release(store, output_id);

    printf("%u,%s,%u,%u,%zu,%s,%" PRIu64 ",%" PRIu64 ",%" PRIu64 ",%" PRIu64
           ",%" PRId64 "\n", run, decode ? "decode" : "encode",
           status.samples_completed, status.frames_completed, length, digest_hex,
           status.setup_us, status.conversion_us, status.codec_us, status.finalize_us, elapsed);
}

int main(int argc, char **argv)
{
    require(argc == 3 && strlen(argv[1]) == 64, "Expected PCM SHA-256 and repetition count");
    char *end = NULL;
    const unsigned long runs = strtoul(argv[2], &end, 10);
    require(end && !*end && runs > 0 && runs <= 1000, "Repetition count must be in 1..1000");

    uint8_t input[48000];
    require(fread(input, 1, sizeof(input), stdin) == sizeof(input) && fgetc(stdin) == EOF &&
                !ferror(stdin), "Expected exactly 48,000 raw PCM bytes on stdin");
    artifact_store *store = artifact_store_create(NULL, allocate, deallocate);
    require(store != NULL, "Unable to allocate store");
    const artifact_spec source = {
        .artifact_id = source_id, .kind = "source", .sha256 = argv[1],
        .format = "pcm_s16le_8000_mono", .length_bytes = sizeof(input),
    };
    require(artifact_store_begin(store, owner, &source) == ARTIFACT_OK, "Unable to reserve input");
    for (size_t offset = 0; offset < sizeof(input);) {
        size_t block = sizeof(input) - offset;
        if (block > ARTIFACT_CHUNK_BYTES)
            block = ARTIFACT_CHUNK_BYTES;
        require(artifact_store_put(store, source_id, offset, input + offset, block,
                                   chunk_crc32(input + offset, block)) == ARTIFACT_OK,
                "Unable to upload input block");
        offset += block;
    }
    require(artifact_store_prepare_commit(store, source_id, sha256, NULL) == ARTIFACT_OK,
            "Input does not match expected PCM hash");
    artifact_store_accept_commit(store, source_id);

    puts("repetition,operation,samples,frames,output_bytes,output_sha256,setup_us,"
         "conversion_us,codec_us,finalize_us,operation_elapsed_us");
    for (unsigned run = 1; run <= runs; ++run) {
        measure(store, run, false);
        measure(store, run, true);
        require(artifact_store_delete(store, decoded_id) == ARTIFACT_OK &&
                    artifact_store_delete(store, encoded_id) == ARTIFACT_OK,
                "Unable to retire derived artifacts");
    }
    artifact_store_destroy(store);
    return EXIT_SUCCESS;
}
