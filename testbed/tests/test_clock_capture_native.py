"""Exercise the portable edge recorder with an isolated clock and interrupt producer."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def run_capture(tmp_path):
    compiler = shutil.which("clang") or shutil.which("cc")
    assert compiler, "Native clock capture checks require a C compiler"
    toolchain = ["xcrun", "--sdk", "macosx", "clang"] if sys.platform == "darwin" else [compiler]
    main = Path(__file__).resolve().parents[2] / "firmware/lora_node/main"

    def run(body, helpers=""):
        program = f"""
#include <assert.h>
#include <pthread.h>
#include "timing/clock_capture.h"
static const int64_t start_us = INT64_C(5000000000);
{helpers}
int main(void) {{
    clock_capture capture;
    clock_capture_reset(&capture);
    (void)start_us;
    {body}
    return 0;
}}
"""
        binary = tmp_path / "capture"
        subprocess.run(
            [
                *toolchain,
                "-std=c11",
                "-O2",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-pthread",
                "-I",
                str(main),
                str(main / "timing/clock_capture.c"),
                "-x",
                "c",
                "-",
                "-o",
                str(binary),
            ],
            input=program,
            text=True,
            timeout=30,
            check=True,
        )
        subprocess.run([str(binary)], timeout=10, check=True)

    return run


def test_finite_burst_preserves_every_index_and_actual_timestamp(run_capture):
    run_capture("""
    assert(!clock_capture_arm(&capture, 31, 100));
    assert(!clock_capture_arm(&capture, 32, 0));
    assert(!clock_capture_arm(&capture, 32, 50000));
    assert(clock_capture_arm(&capture, 32, 100));
    for (unsigned i = 0; i < 32; i++)
        clock_capture_record(&capture, start_us + i * 100000 + (i % 2) * 100);
    clock_capture_report report = clock_capture_snapshot(&capture);
    assert(report.state == CLOCK_CAPTURE_BURST_READY && report.recorded == 32);
    assert(!report.has_rejected_edge && !clock_capture_arm(&capture, 0, 100));
    clock_capture_stop(&capture);
    clock_capture_record(&capture, start_us + 3200000);
    clock_capture_edge edge;
    for (unsigned i = 0; i < 32; i++) {
        assert(clock_capture_pop(&capture, &edge));
        assert(edge.index == i && edge.local_us == start_us + i * 100000 + (i % 2) * 100);
    }
    assert(!clock_capture_pop(&capture, &edge));
    assert(clock_capture_snapshot(&capture).state == CLOCK_CAPTURE_STOPPED);
    """)


@pytest.mark.parametrize(
    "local_delta,error",
    [
        (99900 - 1, "CLOCK_CAPTURE_BAD_INTERVAL"),
        (100100 + 1, "CLOCK_CAPTURE_BAD_INTERVAL"),
        (200000, "CLOCK_CAPTURE_BAD_INTERVAL"),
        (0, "CLOCK_CAPTURE_BAD_TIMESTAMP"),
        (-1, "CLOCK_CAPTURE_BAD_TIMESTAMP"),
    ],
)
def test_first_invalid_edge_is_retained_without_renumbering(run_capture, local_delta, error):
    run_capture(f"""
    assert(clock_capture_arm(&capture, 0, 100));
    clock_capture_record(&capture, start_us);
    clock_capture_record(&capture, start_us + ({local_delta}));
    clock_capture_record(&capture, start_us + 300000);
    clock_capture_stop(&capture);
    clock_capture_report report = clock_capture_snapshot(&capture);
    assert(report.state == {error} && report.recorded == 1);
    assert(report.has_rejected_edge && report.rejected_edge.index == 1);
    assert(report.rejected_edge.local_us == start_us + ({local_delta}));
    clock_capture_edge edge;
    assert(clock_capture_pop(&capture, &edge) && edge.index == 0 && edge.local_us == start_us);
    assert(!clock_capture_pop(&capture, &edge));
    """)


@pytest.mark.parametrize(
    "count,error",
    [(0, "CLOCK_CAPTURE_OVERFLOW"), (32, "CLOCK_CAPTURE_EXTRA_EDGE")],
)
def test_undrained_or_extra_edges_keep_the_original_burst(run_capture, count, error):
    run_capture(f"""
    assert(clock_capture_arm(&capture, {count}, 100));
    for (unsigned i = 0; i < 34; i++)
        clock_capture_record(&capture, start_us + i * 100000);
    clock_capture_report report = clock_capture_snapshot(&capture);
    assert(report.state == {error} && report.recorded == 32);
    assert(report.has_rejected_edge && report.rejected_edge.index == 32);
    assert(report.rejected_edge.local_us == start_us + 3200000);
    clock_capture_edge edge;
    for (unsigned i = 0; i < 32; i++) {{
        assert(clock_capture_pop(&capture, &edge));
        assert(edge.index == i && edge.local_us == start_us + i * 100000);
    }}
    assert(!clock_capture_pop(&capture, &edge));
    """)


def test_invalid_first_timestamp_and_reset_discard_previous_observations(run_capture):
    run_capture("""
    assert(clock_capture_arm(&capture, 0, 49999));
    clock_capture_record(&capture, -1);
    clock_capture_report report = clock_capture_snapshot(&capture);
    assert(report.state == CLOCK_CAPTURE_BAD_TIMESTAMP && report.recorded == 0);
    assert(report.has_rejected_edge && report.rejected_edge.index == 0);
    assert(report.rejected_edge.local_us == -1);
    clock_capture_reset(&capture);
    assert(clock_capture_arm(&capture, 32, 1));
    clock_capture_record(&capture, 123);
    clock_capture_reset(&capture);
    clock_capture_edge edge;
    assert(!clock_capture_pop(&capture, &edge));
    report = clock_capture_snapshot(&capture);
    assert(report.state == CLOCK_CAPTURE_IDLE && !report.has_rejected_edge && report.recorded == 0);
    """)


def test_short_burst_retains_prefix_and_reset_starts_a_new_epoch(run_capture):
    run_capture("""
    assert(clock_capture_arm(&capture, 32, 1));
    clock_capture_record(&capture, start_us);
    clock_capture_stop(&capture);
    clock_capture_stop(&capture);
    clock_capture_record(&capture, start_us + 100000);
    clock_capture_report report = clock_capture_snapshot(&capture);
    assert(report.state == CLOCK_CAPTURE_SHORT_BURST && report.recorded == 1);
    assert(!report.has_rejected_edge && !clock_capture_arm(&capture, 0, 1));
    clock_capture_edge edge;
    assert(clock_capture_pop(&capture, &edge) && edge.local_us == start_us);
    clock_capture_reset(&capture);
    clock_capture_record(&capture, start_us + 200000);
    assert(!clock_capture_pop(&capture, &edge));
    assert(clock_capture_arm(&capture, 0, 1));
    clock_capture_record(&capture, 0);
    assert(clock_capture_pop(&capture, &edge) && edge.index == 0 && edge.local_us == 0);
    clock_capture_stop(&capture);
    assert(clock_capture_snapshot(&capture).state == CLOCK_CAPTURE_STOPPED);
    """)


def test_continuous_capture_drains_concurrently_across_slot_reuse(run_capture):
    run_capture(
        """
    assert(clock_capture_arm(&capture, 0, 100));
    struct batch batch = { .capture = &capture, .start = 0 };
    append_batch(&batch);
    clock_capture_edge edge;
    for (unsigned base = 0; base < 1024; base += 16) {
        batch.start = base + 16;
        pthread_t producer;
        assert(pthread_create(&producer, NULL, append_batch, &batch) == 0);
        for (unsigned i = base; i < base + 16; i++) {
            assert(clock_capture_pop(&capture, &edge));
            assert(edge.index == i && edge.local_us == start_us + i * 100000);
        }
        assert(pthread_join(producer, NULL) == 0);
    }
    clock_capture_stop(&capture);
    for (unsigned i = 1024; i < 1040; i++) {
        assert(clock_capture_pop(&capture, &edge));
        assert(edge.index == i && edge.local_us == start_us + i * 100000);
    }
    assert(!clock_capture_pop(&capture, &edge));
    clock_capture_report report = clock_capture_snapshot(&capture);
    assert(report.state == CLOCK_CAPTURE_STOPPED && report.recorded == 1040);
    """,
        helpers="""
struct batch { clock_capture *capture; unsigned start; };
static void *append_batch(void *arg) {
    struct batch *batch = arg;
    for (unsigned i = batch->start; i < batch->start + 16; i++)
        clock_capture_record(batch->capture, start_us + i * 100000);
    return NULL;
}
""",
    )


def test_continuous_index_exhaustion_keeps_the_last_representable_count(run_capture):
    run_capture("""
    assert(clock_capture_arm(&capture, 0, 100));
    // Place the quiescent cursors one edge before exhaustion instead of waiting years.
    atomic_store(&capture.published, UINT32_MAX - 1);
    atomic_store(&capture.consumed, UINT32_MAX - 1);
    capture.last_us = start_us - 100000;
    clock_capture_record(&capture, start_us);
    clock_capture_record(&capture, start_us + 100000);
    clock_capture_report report = clock_capture_snapshot(&capture);
    assert(report.state == CLOCK_CAPTURE_INDEX_EXHAUSTED && report.recorded == UINT32_MAX);
    assert(report.has_rejected_edge && report.rejected_edge.index == UINT32_MAX);
    clock_capture_edge edge;
    assert(clock_capture_pop(&capture, &edge) && edge.index == UINT32_MAX - 1);
    assert(!clock_capture_pop(&capture, &edge));
    """)
