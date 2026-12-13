"""Exercise clock ownership and cleanup with a task, two isolated input ports and a fake source."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_node_control_native import NativeNode
from test_node_control_native import native_library as native_library

HARNESS = r"""
#include <assert.h>
#include <string.h>
#include "timing/clock_commands.h"

typedef struct {
    clock_control control;
    clock_control_scope scope;
    clock_capture *input;
    int64_t now, lease, advance_on_now;
    unsigned revoke_after_checks;
    bool source, reject_start, reject_stop, reject_source;
    unsigned lock_depth, source_stops, input_stops;
} fixture;

static int64_t now(void *p)
{
    fixture *f = p;
    int64_t value = f->now;
    f->now += f->advance_on_now;
    return value;
}
static bool owned(void *p, const clock_control_scope *s)
{
    fixture *f = p;
    if (f->revoke_after_checks && --f->revoke_after_checks == 0)
        f->lease = f->now - 1;
    return f->lease >= f->now && f->scope.role == s->role &&
           !memcmp(&f->scope.owner_id, &s->owner_id, sizeof(s->owner_id)) &&
           !strcmp(f->scope.a.boot_id, s->a.boot_id) && !strcmp(f->scope.b.boot_id, s->b.boot_id) &&
           f->scope.config_revision == s->config_revision;
}
static bool input_start(void *p, clock_capture *capture)
{
    fixture *f = p;
    assert(!f->input);
    f->input = capture;
    return !f->reject_start;
}
static bool input_stop(void *p)
{
    fixture *f = p;
    assert(!f->lock_depth);
    f->input_stops++;
    if (f->reject_stop)
        return false;
    f->input = NULL;
    return true;
}
static void lock(void *p)
{
    fixture *f = p;
    assert(f->input && !f->lock_depth++);
}
static void unlock(void *p)
{
    fixture *f = p;
    assert(f->lock_depth-- == 1);
}
static bool source_start(void *p, uint32_t count, uint32_t interval)
{
    fixture *f = p;
    assert(!f->source && f->input && (count == 0 || count == 32) && interval == 100000);
    f->source = true;
    return !f->reject_source;
}
static bool source_stop(void *p)
{
    fixture *f = p;
    f->source_stops++;
    f->source = false;
    return true;
}
static void init(fixture *f, clock_role role)
{
    *f = (fixture){.now = INT64_C(5000000000), .lease = INT64_C(5100000000)};
    f->scope =
        (clock_control_scope){.role = role,
                              .session_id = 4,
                              .config_revision = 2,
                              .deadline_local_us = INT64_C(5080000000),
                              .configuration_sha256 = {9},
                              .owner_id = {{(uint8_t)(1 + role)}},
                              .run_id = {{3}},
                              .calibration_id = {{4}},
                              .a = {.device_id = "A", .boot_id = "A:1", .capture_id = {{5}}},
                              .b = {.device_id = "B", .boot_id = "B:1", .capture_id = {{6}}}};
    clock_control_init(&f->control, (clock_control_port){.context = f,
                                                         .now_us = now,
                                                         .owned = owned,
                                                         .start_input = input_start,
                                                         .stop_input = input_stop,
                                                         .lock_input = lock,
                                                         .unlock_input = unlock,
                                                         .start_source = source_start,
                                                         .stop_source = source_stop,
                                                         .tolerance_us = 100,
                                                         .method = CLOCK_EDGE_FIXTURE});
}
static void arm(fixture *f, uint32_t count)
{
    assert(clock_control_arm(&f->control, &f->scope, count, 100000));
}
static void pulse(fixture *f)
{
    assert(f->input && !f->lock_depth);
    f->now += 100000;
    clock_capture_record(f->input, f->now);
}
static void drain(fixture *f, unsigned index)
{
    clock_control_sample s;
    assert(clock_control_next(&f->control, &f->scope, &s));
    assert(s.method == CLOCK_EDGE_FIXTURE && s.edge.index == index && s.edge.local_us == f->now);
    assert(s.scope.role == f->scope.role && s.scope.run_id.bytes[0] == 3 &&
           s.scope.calibration_id.bytes[0] == 4 && s.scope.session_id == 4 &&
           !strcmp(s.scope.a.boot_id, "A:1") && !strcmp(s.scope.b.boot_id, "B:1"));
}
static clock_mapping metadata(fixture *f, unsigned index)
{
    return (clock_mapping){.reference_device_id = "A",
                           .reference_boot_id = "A:1",
                           .scale = {1, 1, 10000},
                           .offset_us = {-500001, 1, 3},
                           .pulse_index = index,
                           .update_local_us = f->now,
                           .valid_until_local_us = f->now + 2000000,
                           .uncertainty_us = 1000,
                           .bounds_evidence_sha256 = {7}};
}
static void test_pair(void)
{
    fixture a, b;
    init(&a, CLOCK_ROLE_A);
    init(&b, CLOCK_ROLE_B);
    assert(!clock_control_arm(&a.control, &a.scope, 31, 100000));
    assert(!clock_control_arm(&a.control, &a.scope, 32, 50000));
    arm(&a, 32);
    arm(&b, 32);
    clock_arm_receipt peer;
    assert(clock_control_armed(&b.control, &b.scope, &peer));
    assert(!clock_control_emit(&b.control, &b.scope, &peer));
    clock_arm_receipt stale = peer;
    stale.scope.b.capture_id.bytes[0]++;
    assert(!clock_control_emit(&a.control, &a.scope, &stale) && !a.source);
    stale = peer;
    stale.scope.configuration_sha256[0]++;
    assert(!clock_control_emit(&a.control, &a.scope, &stale));
    stale = peer;
    stale.scope.session_id++;
    assert(!clock_control_emit(&a.control, &a.scope, &stale));
    assert(clock_control_emit(&a.control, &a.scope, &peer));
    assert(!clock_control_emit(&a.control, &a.scope, &peer));
    clock_control_scope wrong = a.scope;
    wrong.owner_id.bytes[0]++;
    assert(!clock_control_stop(&a.control, &wrong) && a.source);
    for (unsigned i = 0; i < 32; i++) {
        pulse(&a);
        pulse(&b);
        drain(&a, i);
        drain(&b, i);
    }
    assert(!clock_control_armed(&b.control, &b.scope, &peer));
    clock_mapping map = metadata(&b, 31), saved;
    assert(clock_control_install(&b.control, &b.scope, &map));
    assert(clock_control_mapping(&b.control, &b.scope, &saved));
    assert(saved.offset_us.whole == -500001 && saved.offset_us.fraction == 1 &&
           saved.offset_us.denominator == 3);
    assert(saved.scale.fraction == 1 && saved.scale.denominator == 10000);
    assert(!clock_control_install(&b.control, &b.scope, &map));
    b.now = map.valid_until_local_us;
    assert(clock_control_mapping(&b.control, &b.scope, &saved));
    b.now++;
    assert(!clock_control_mapping(&b.control, &b.scope, &saved) &&
           b.control.state == CLOCK_EXPIRED);
    assert(!b.input && !clock_control_install(&b.control, &b.scope, &map));
    assert(clock_control_stop(&a.control, &a.scope) && !a.input && !a.source);
    assert(a.input_stops == 1 && a.source_stops == 1);
    assert(clock_control_stop(&a.control, &a.scope) && a.input_stops == 1);
}
static void test_continuous(void)
{
    fixture a;
    init(&a, CLOCK_ROLE_A);
    arm(&a, 0);
    clock_mapping map = metadata(&a, 31), out;
    assert(!clock_control_install(&a.control, &a.scope, &map));
    for (unsigned i = 0; i < 32; i++) {
        pulse(&a);
        drain(&a, i);
    }
    map = metadata(&a, 31);
    map.reference_boot_id[2] = '2';
    assert(!clock_control_install(&a.control, &a.scope, &map));
    map = metadata(&a, 31);
    map.valid_until_local_us++;
    assert(!clock_control_install(&a.control, &a.scope, &map));
    map = metadata(&a, 31);
    map.scale.denominator = 0;
    assert(!clock_control_install(&a.control, &a.scope, &map));
    map = metadata(&a, 31);
    map.update_local_us--;
    assert(!clock_control_install(&a.control, &a.scope, &map));
    for (unsigned i = 32; i < 65; i++) {
        pulse(&a);
        drain(&a, i);
        map = metadata(&a, i);
        assert(clock_control_install(&a.control, &a.scope, &map));
    }
    pulse(&a);
    drain(&a, 65);
    map = metadata(&a, 65);
    map.uncertainty_us = 1001;
    assert(!clock_control_install(&a.control, &a.scope, &map));
    assert(a.control.state == CLOCK_MAPPING_INVALID &&
           !clock_control_mapping(&a.control, &a.scope, &out));
    assert(!clock_control_arm(&a.control, &a.scope, 0, 100000));
    a.scope.calibration_id.bytes[0]++;
    a.scope.a.capture_id.bytes[0]++;
    a.scope.b.capture_id.bytes[0]++;
    arm(&a, 0);
    assert(!clock_control_mapping(&a.control, &a.scope, &out));
    assert(!clock_control_install(&a.control, &a.scope, &map));
    a.now = a.scope.deadline_local_us + 1;
    assert(clock_control_snapshot(&a.control).state == CLOCK_EXPIRED && !a.input);
    assert(clock_control_stop(&a.control, &a.scope));
}
static void test_errors(void)
{
    fixture a, b;
    init(&a, CLOCK_ROLE_A);
    init(&b, CLOCK_ROLE_B);
    arm(&a, 0);
    arm(&b, 0);
    clock_arm_receipt peer;
    assert(clock_control_armed(&b.control, &b.scope, &peer));
    a.reject_source = true;
    assert(!clock_control_emit(&a.control, &a.scope, &peer));
    assert(!a.source && !a.input && a.control.state == CLOCK_PLATFORM_ERROR);
    pulse(&b);
    clock_capture_record(b.input, b.now + 1);
    clock_control_report r = clock_control_snapshot(&b.control);
    assert(r.state == CLOCK_INPUT_INVALID && !b.input &&
           r.capture.state == CLOCK_CAPTURE_BAD_INTERVAL);
    assert(r.capture.has_rejected_edge && r.capture.rejected_edge.index == 1 &&
           r.capture.recorded == 1);
    drain(&b, 0);
    init(&a, CLOCK_ROLE_A);
    a.control.port.lock_input = NULL;
    assert(!clock_control_arm(&a.control, &a.scope, 0, 100000) && !a.input);
    init(&a, CLOCK_ROLE_A);
    a.reject_start = true;
    a.reject_stop = true;
    assert(!clock_control_arm(&a.control, &a.scope, 0, 100000) && a.control.cleanup_pending);
    assert(!clock_control_arm(&a.control, &a.scope, 0, 100000) && a.input);
    a.reject_stop = false;
    assert(clock_control_unlink(&a.control));
    assert(!a.input && !a.control.cleanup_pending && a.control.state == CLOCK_PLATFORM_ERROR);
}
static void test_revoke(void)
{
    for (unsigned scenario = 0; scenario < 5; scenario++) {
        fixture a;
        init(&a, CLOCK_ROLE_A);
        arm(&a, 32);
        pulse(&a);
        clock_control_scope old = a.scope;
        switch (scenario) {
        case 0:
            a.now = a.lease + 1;
            break;
        case 1:
            a.scope.b.boot_id[2]++;
            break;
        case 2:
            a.scope.config_revision++;
            break;
        case 3:
            a.scope.owner_id.bytes[0]++;
            break;
        default:
            assert(clock_control_unlink(&a.control));
            break;
        }
        clock_control_report r = clock_control_snapshot(&a.control);
        assert(r.state == CLOCK_OWNER_LOST && r.owner_retired && !r.cleanup_pending && !a.input);
        assert(r.capture.state == CLOCK_CAPTURE_SHORT_BURST && r.capture.recorded == 1);
        a.scope = old;
        a.lease = a.now + 2000000;
        clock_control_sample out;
        assert(!clock_control_next(&a.control, &a.scope, &out));
        assert(!clock_control_arm(&a.control, &old, 32, 100000));
        a.scope.calibration_id.bytes[0]++;
        a.scope.a.capture_id.bytes[0]++;
        a.scope.b.capture_id.bytes[0]++;
        a.scope.deadline_local_us = a.now + 1000000;
        assert(r.unread == 1 && !clock_control_arm(&a.control, &a.scope, 32, 100000));
        assert(clock_control_archive_next(&a.control, &out));
        assert(out.scope.calibration_id.bytes[0] == old.calibration_id.bytes[0] &&
               out.edge.index == 0);
        assert(clock_control_snapshot(&a.control).unread == 0);
        arm(&a, 32);
        assert(!clock_control_archive_next(&a.control, &out));
        assert(clock_control_unlink(&a.control));
    }
}

static clock_command command(fixture *f, clock_command_kind kind)
{
    return (clock_command){.kind = kind, .calibration_id = f->scope.calibration_id};
}

static clock_command_status dispatch(fixture *f, clock_command cmd, clock_command_reply *reply)
{
    return clock_commands_execute(&f->control, &f->scope.owner_id, &cmd, reply);
}

static void command_arm(fixture *f, uint32_t count)
{
    clock_command cmd = command(f, CLOCK_CMD_ARM);
    clock_command_reply out;
    cmd.args.arm.scope = &f->scope;
    cmd.args.arm.count = count;
    cmd.args.arm.interval_us = CLOCK_CAPTURE_INTERVAL_US;
    assert(dispatch(f, cmd, &out) == CLOCK_COMMAND_OK);
    assert(out.attributed && out.scope.role == f->scope.role && out.report.input_bound);
}

static clock_command page_from(fixture *f, uint32_t start, uint32_t limit)
{
    clock_command cmd = command(f, CLOCK_CMD_PAGE);
    cmd.args.page.first_index = start;
    cmd.args.page.limit = limit;
    return cmd;
}

static void test_command_pair(void)
{
    fixture a, b;
    init(&a, CLOCK_ROLE_A);
    init(&b, CLOCK_ROLE_B);
    command_arm(&a, CLOCK_CAPTURE_BURST);
    command_arm(&b, CLOCK_CAPTURE_BURST);
    clock_command_reply reply;
    assert(dispatch(&b, command(&b, CLOCK_CMD_ARM_RECEIPT), &reply) == CLOCK_COMMAND_OK);
    clock_arm_receipt peer = reply.result.armed;
    assert(peer.scope.role == CLOCK_ROLE_B && peer.count == 32);
    clock_command emit = command(&a, CLOCK_CMD_EMIT);
    assert(dispatch(&a, emit, &reply) == CLOCK_COMMAND_BAD_ARGUMENT && !a.source);
    emit.args.peer = &peer;
    peer.scope.configuration_sha256[0]++;
    assert(dispatch(&a, emit, &reply) == CLOCK_COMMAND_NOT_READY && !a.source);
    peer.scope.configuration_sha256[0]--;
    assert(dispatch(&b, command(&b, CLOCK_CMD_ARM_RECEIPT), &reply) == CLOCK_COMMAND_OK);
    emit.args.peer = &reply.result.armed;
    assert(dispatch(&a, emit, &reply) == CLOCK_COMMAND_OK && a.source);
    emit.args.peer = &peer;
    assert(dispatch(&a, emit, &reply) == CLOCK_COMMAND_NOT_READY);
    assert(reply.report.capture.recorded == 0 && !b.source);
    assert(dispatch(&b, command(&b, CLOCK_CMD_LOOKUP), &reply) == CLOCK_COMMAND_NOT_READY);
    for (unsigned i = 0; i < CLOCK_CAPTURE_BURST; i++) {
        pulse(&a);
        pulse(&b);
    }
    fixture *nodes[] = {&a, &b};
    for (unsigned n = 0; n < 2; n++) {
        fixture *f = nodes[n];
        assert(dispatch(f, command(f, CLOCK_CMD_ARM_RECEIPT), &reply) == CLOCK_COMMAND_NOT_READY);
        for (unsigned start = 0; start < CLOCK_CAPTURE_BURST; start += CLOCK_COMMAND_PAGE_MAX) {
            clock_command read = page_from(f, start, CLOCK_COMMAND_PAGE_MAX);
            assert(dispatch(f, read, &reply) == CLOCK_COMMAND_OK);
            assert(reply.scope.role == f->scope.role && reply.scope.config_revision == 2 &&
                   reply.scope.session_id == 4 && reply.scope.run_id.bytes[0] == 3 &&
                   reply.scope.calibration_id.bytes[0] == 4 &&
                   reply.scope.configuration_sha256[0] == 9 &&
                   !strcmp(reply.scope.a.boot_id, "A:1") && !strcmp(reply.scope.b.boot_id, "B:1"));
            clock_command_page saved = reply.result.page;
            assert(saved.method == CLOCK_EDGE_FIXTURE && saved.count == CLOCK_COMMAND_PAGE_MAX &&
                   saved.next_index == start + CLOCK_COMMAND_PAGE_MAX);
            for (unsigned j = 0; j < saved.count; j++)
                assert(saved.edges[j].index == start + j &&
                       saved.edges[j].local_us ==
                           INT64_C(5000000000) +
                               (int64_t)(start + j + 1) * CLOCK_CAPTURE_INTERVAL_US);
            assert(dispatch(f, read, &reply) == CLOCK_COMMAND_OK);
            assert(reply.result.page.edges[0].local_us == saved.edges[0].local_us &&
                   reply.result.page.count == saved.count &&
                   f->control.emitted == saved.next_index);
        }
    }
    clock_mapping map = metadata(&b, 31);
    clock_command install = command(&b, CLOCK_CMD_INSTALL);
    install.args.mapping = &map;
    assert(dispatch(&b, install, &reply) == CLOCK_COMMAND_OK && reply.report.state == CLOCK_MAPPED);
    assert(dispatch(&b, command(&b, CLOCK_CMD_LOOKUP), &reply) == CLOCK_COMMAND_OK);
    assert(reply.result.mapping.offset_us.whole == -500001 &&
           reply.result.mapping.pulse_index == 31 &&
           reply.result.mapping.scale.denominator == 10000 &&
           reply.result.mapping.bounds_evidence_sha256[0] == 7);
    // Expire between the core's successful lookup and publication of the reply.
    b.now = map.valid_until_local_us - 1;
    b.advance_on_now = 1;
    assert(dispatch(&b, command(&b, CLOCK_CMD_LOOKUP), &reply) == CLOCK_COMMAND_EXPIRED);
    assert(reply.attributed && reply.report.state == CLOCK_EXPIRED &&
           !reply.result.mapping.scale.denominator);
    assert(dispatch(&b, page_from(&b, 31, 1), &reply) == CLOCK_COMMAND_OK);
    assert(reply.report.state == CLOCK_EXPIRED && reply.result.page.edges[0].index == 31);
    assert(dispatch(&a, command(&a, CLOCK_CMD_STOP), &reply) == CLOCK_COMMAND_OK && !a.source);
    assert(dispatch(&a, command(&a, CLOCK_CMD_STOP), &reply) == CLOCK_COMMAND_OK &&
           a.source_stops == 1);
}

static void test_command_pages(void)
{
    fixture a;
    init(&a, CLOCK_ROLE_A);
    command_arm(&a, 0);
    clock_command_reply reply;
    assert(dispatch(&a, page_from(&a, 0, 8), &reply) == CLOCK_COMMAND_OK &&
           !reply.result.page.count);
    assert(dispatch(&a, page_from(&a, 0, 0), &reply) == CLOCK_COMMAND_BAD_ARGUMENT);
    assert(dispatch(&a, page_from(&a, 0, 9), &reply) == CLOCK_COMMAND_BAD_ARGUMENT);
    assert(dispatch(&a, page_from(&a, 1, 1), &reply) == CLOCK_COMMAND_BAD_ARGUMENT);
    for (unsigned i = 0; i < 35; i++) {
        pulse(&a);
        assert(dispatch(&a, page_from(&a, i, 2), &reply) == CLOCK_COMMAND_OK);
        assert(reply.result.page.count == 1 && reply.result.page.edges[0].index == i);
        assert(reply.result.page.first_retained == (i >= 32 ? i - 31 : 0));
    }
    assert(dispatch(&a, page_from(&a, 0, 8), &reply) == CLOCK_COMMAND_CURSOR_GAP);
    assert(reply.attributed && !reply.result.page.count && reply.result.page.first_retained == 3);
    assert(dispatch(&a, page_from(&a, 3, 8), &reply) == CLOCK_COMMAND_OK &&
           reply.result.page.edges[7].index == 10);
    // A malformed edge invalidates the live capture. The same owner can retain its raw prefix.
    clock_capture_record(a.input, a.now + 1);
    assert(dispatch(&a, page_from(&a, 34, 2), &reply) == CLOCK_COMMAND_OK);
    assert(reply.report.state == CLOCK_INPUT_INVALID && reply.report.capture.has_rejected_edge &&
           reply.report.capture.rejected_edge.index == 35 &&
           reply.result.page.edges[0].index == 34);
    assert(dispatch(&a, command(&a, CLOCK_CMD_LOOKUP), &reply) == CLOCK_COMMAND_INVALID_CAPTURE);
}

static void test_command_ownership(void)
{
    fixture a;
    init(&a, CLOCK_ROLE_A);
    clock_command_reply reply;
    clock_command read = page_from(&a, 0, 2);
    memset(&reply, 0xA5, sizeof(reply));
    assert(clock_commands_execute(NULL, &a.scope.owner_id, &read, &reply) ==
           CLOCK_COMMAND_UNSUPPORTED);
    assert(!reply.attributed && !reply.result.page.count && !reply.scope.session_id);
    command_arm(&a, 32);
    pulse(&a);
    pulse(&a);
    clock_identifier stranger = {{77}};
    assert(clock_commands_execute(&a.control, &stranger, &read, &reply) == CLOCK_COMMAND_NOT_OWNER);
    assert(!reply.attributed && !reply.result.page.count && !reply.scope.session_id &&
           !a.control.emitted);
    read.calibration_id.bytes[0]++;
    assert(dispatch(&a, read, &reply) == CLOCK_COMMAND_WRONG_CAPTURE && !reply.attributed);
    read.calibration_id = a.scope.calibration_id;
    a.revoke_after_checks = 5; // One sample can be consumed before revocation is detected.
    assert(dispatch(&a, read, &reply) == CLOCK_COMMAND_NOT_OWNER);
    assert(!reply.attributed && !reply.result.page.count && !reply.scope.session_id &&
           a.control.owner_retired && a.control.emitted == 1 && !a.input);
    a.scope.owner_id = stranger;
    a.lease = a.now + 9000000;
    assert(dispatch(&a, read, &reply) == CLOCK_COMMAND_NOT_OWNER && !reply.attributed);
    clock_control_sample archived;
    assert(clock_control_archive_next(&a.control, &archived) && archived.edge.index == 1);
    a.scope.calibration_id.bytes[0]++;
    a.scope.a.capture_id.bytes[0]++;
    a.scope.b.capture_id.bytes[0]++;
    command_arm(&a, 32);
    assert(dispatch(&a, read, &reply) == CLOCK_COMMAND_WRONG_CAPTURE && !reply.attributed);
    assert(dispatch(&a, page_from(&a, 0, 8), &reply) == CLOCK_COMMAND_OK &&
           !reply.result.page.count && !reply.report.capture.recorded);
    a.control.port.start_source = NULL;
    assert(dispatch(&a, command(&a, CLOCK_CMD_EMIT), &reply) == CLOCK_COMMAND_UNSUPPORTED);
}

static void test_command_faults(void)
{
    fixture b;
    init(&b, CLOCK_ROLE_B);
    clock_command arm_cmd = command(&b, CLOCK_CMD_ARM);
    arm_cmd.args.arm.scope = &b.scope;
    arm_cmd.args.arm.count = 31;
    arm_cmd.args.arm.interval_us = CLOCK_CAPTURE_INTERVAL_US;
    clock_command_reply reply;
    assert(dispatch(&b, arm_cmd, &reply) == CLOCK_COMMAND_BAD_ARGUMENT && !b.input);
    arm_cmd.args.arm.count = 32;
    b.scope.deadline_local_us = b.now;
    assert(dispatch(&b, arm_cmd, &reply) == CLOCK_COMMAND_EXPIRED && !b.input && !reply.attributed);
    b.scope.deadline_local_us = b.now + 10000000;
    b.reject_start = b.reject_stop = true;
    assert(dispatch(&b, arm_cmd, &reply) == CLOCK_COMMAND_PLATFORM_ERROR &&
           reply.report.cleanup_pending && b.input);
    b.reject_stop = false;
    assert(dispatch(&b, command(&b, CLOCK_CMD_STOP), &reply) == CLOCK_COMMAND_OK &&
           !reply.report.cleanup_pending && !b.input && reply.report.state == CLOCK_PLATFORM_ERROR);
    for (unsigned reset_peer = 0; reset_peer < 2; reset_peer++) {
        init(&b, CLOCK_ROLE_B);
        command_arm(&b, 0);
        pulse(&b);
        if (reset_peer)
            b.scope.a.boot_id[2]++;
        else
            b.scope.b.boot_id[2]++;
        assert(dispatch(&b, page_from(&b, 0, 2), &reply) == CLOCK_COMMAND_NOT_OWNER &&
               !reply.attributed && !reply.result.page.count);
        clock_control_sample preserved;
        assert(clock_control_archive_next(&b.control, &preserved) && preserved.edge.index == 0 &&
               !strcmp(preserved.scope.a.boot_id, "A:1") &&
               !strcmp(preserved.scope.b.boot_id, "B:1"));
        b.scope.calibration_id.bytes[0]++;
        b.scope.a.capture_id.bytes[0]++;
        b.scope.b.capture_id.bytes[0]++;
        command_arm(&b, 0);
        pulse(&b);
        assert(dispatch(&b, page_from(&b, 0, 2), &reply) == CLOCK_COMMAND_OK && reply.attributed &&
               reply.result.page.count == 1 && reply.result.page.edges[0].index == 0 &&
               !strcmp(reply.scope.a.boot_id, b.scope.a.boot_id) &&
               !strcmp(reply.scope.b.boot_id, b.scope.b.boot_id));
        assert(dispatch(&b, command(&b, CLOCK_CMD_LOOKUP), &reply) == CLOCK_COMMAND_NOT_READY);
    }
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    if (!strcmp(argv[1], "pair"))
        test_pair();
    else if (!strcmp(argv[1], "continuous"))
        test_continuous();
    else if (!strcmp(argv[1], "errors"))
        test_errors();
    else if (!strcmp(argv[1], "revoke"))
        test_revoke();
    else if (!strcmp(argv[1], "command_pair"))
        test_command_pair();
    else if (!strcmp(argv[1], "command_pages"))
        test_command_pages();
    else if (!strcmp(argv[1], "command_ownership"))
        test_command_ownership();
    else if (!strcmp(argv[1], "command_faults"))
        test_command_faults();
    else
        return 1;
    return 0;
}
"""


@pytest.fixture(scope="module")
def controller(tmp_path_factory):
    compiler = shutil.which("clang") or shutil.which("cc")
    assert compiler, "Native clock control tests require a C compiler"
    tools = ["xcrun", "--sdk", "macosx", "clang"] if sys.platform == "darwin" else [compiler]
    main = Path(__file__).resolve().parents[2] / "firmware/lora_node/main"
    binary = tmp_path_factory.mktemp("clock-control") / "controller"
    subprocess.run(
        [
            *tools,
            "-std=c11",
            "-O2",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(main),
            str(main / "timing/clock_capture.c"),
            str(main / "timing/clock_control.c"),
            str(main / "timing/clock_commands.c"),
            "-x",
            "c",
            "-",
            "-o",
            str(binary),
        ],
        input=HARNESS,
        text=True,
        check=True,
        timeout=30,
    )
    return binary


@pytest.mark.parametrize(
    "scenario",
    [
        "pair",
        "continuous",
        "errors",
        "revoke",
        "command_pair",
        "command_pages",
        "command_ownership",
        "command_faults",
    ],
)
def test_portable_clock_lifecycle(controller, scenario):
    subprocess.run([str(controller), scenario], check=True, timeout=10)


def test_unbound_node_has_no_public_clock_commands(native_library):
    node = NativeNode(native_library)
    try:
        assert node.request("hello")["result"]["capabilities"]["clock_sync"] is False
        node.claim()
        assert (
            node.request("status.get")["result"]["capability_availability"]["clock_sync"] is False
        )
        for command in ("clock.arm", "clock.emit", "clock.install", "clock.stop"):
            reply = node.request(command)
            assert not reply["ok"] and reply["error"]["code"] == "MISSING_CAPABILITY"
    finally:
        node.close()
