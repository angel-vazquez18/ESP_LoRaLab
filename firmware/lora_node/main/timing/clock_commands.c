#include "timing/clock_commands.h"
#include <string.h>

static bool same_id(const clock_identifier *a, const clock_identifier *b)
{
    return memcmp(a->bytes, b->bytes, sizeof(a->bytes)) == 0;
}

static bool has_input_port(const clock_control *c)
{
    return c && c->port.now_us && c->port.owned && c->port.start_input && c->port.stop_input &&
           c->port.lock_input && c->port.unlock_input && c->port.tolerance_us &&
           c->port.tolerance_us < CLOCK_CAPTURE_INTERVAL_US / 2 &&
           c->port.method >= CLOCK_EDGE_FIXTURE && c->port.method <= CLOCK_EDGE_HARDWARE_LATCH;
}

// Called only after ticking the controller, which fences a lost or expired owner lease.
static clock_command_status authorize(const clock_control *c, const clock_identifier *owner,
                                      const clock_identifier *id)
{
    if (c->state == CLOCK_UNARMED)
        return CLOCK_COMMAND_NOT_READY;
    if (c->owner_retired || !same_id(owner, &c->arm.scope.owner_id))
        return CLOCK_COMMAND_NOT_OWNER;
    if (!same_id(id, &c->arm.scope.calibration_id))
        return CLOCK_COMMAND_WRONG_CAPTURE;
    return CLOCK_COMMAND_OK;
}

static clock_command_status rejection(const clock_control_report *report)
{
    if (report->cleanup_pending || report->state == CLOCK_PLATFORM_ERROR)
        return CLOCK_COMMAND_PLATFORM_ERROR;
    switch (report->state) {
    case CLOCK_EXPIRED:
        return CLOCK_COMMAND_EXPIRED;
    case CLOCK_INPUT_INVALID:
    case CLOCK_MAPPING_INVALID:
        return CLOCK_COMMAND_INVALID_CAPTURE;
    default:
        return CLOCK_COMMAND_NOT_READY;
    }
}

static uint32_t first_retained(const clock_control *c)
{
    return c->emitted > CLOCK_CAPTURE_BURST ? c->emitted - CLOCK_CAPTURE_BURST : 0;
}

static clock_command_status page(clock_control *c, const clock_command *cmd,
                                 const clock_control_report *snapshot, clock_command_page *out)
{
    uint32_t first = cmd->args.page.first_index;
    uint32_t limit = cmd->args.page.limit;
    if (!limit || limit > CLOCK_COMMAND_PAGE_MAX || first > c->emitted)
        return CLOCK_COMMAND_BAD_ARGUMENT;
    out->first_retained = first_retained(c);
    out->first_index = out->next_index = first;
    out->method = c->port.method;
    if (first < out->first_retained)
        return CLOCK_COMMAND_CURSOR_GAP;

    // The controller's existing history permits retrying retained indexes without consuming twice.
    // Snapshot the upper bound once so a continuously emitting input cannot extend this reply.
    while (out->next_index < snapshot->capture.recorded && out->count < limit) {
        uint32_t index = out->next_index;
        clock_capture_edge edge;
        if (index < c->emitted) {
            edge = c->history[index % CLOCK_CAPTURE_BURST];
        } else {
            clock_control_sample sample;
            if (!clock_control_next(c, &c->arm.scope, &sample))
                return CLOCK_COMMAND_NOT_READY;
            edge = sample.edge;
        }
        if (edge.index != index)
            return CLOCK_COMMAND_CURSOR_GAP;
        out->edges[out->count++] = edge;
        out->next_index++;
    }
    out->first_retained = first_retained(c);
    return CLOCK_COMMAND_OK;
}

static clock_command_status execute(clock_control *c, const clock_identifier *owner,
                                    const clock_command *cmd, clock_command_reply *out)
{
    if (!has_input_port(c))
        return CLOCK_COMMAND_UNSUPPORTED;
    if (!owner)
        return CLOCK_COMMAND_NOT_OWNER;
    if (!cmd || cmd->kind < CLOCK_CMD_ARM || cmd->kind > CLOCK_CMD_STOP)
        return CLOCK_COMMAND_BAD_ARGUMENT;

    clock_command_status status = CLOCK_COMMAND_OK;
    clock_control_report report = clock_control_snapshot(c);
    bool accepted = false;
    if (cmd->kind == CLOCK_CMD_ARM) {
        const clock_control_scope *scope = cmd->args.arm.scope;
        if (!scope || !same_id(&cmd->calibration_id, &scope->calibration_id) ||
            (cmd->args.arm.count != 0 && cmd->args.arm.count != CLOCK_CAPTURE_BURST) ||
            cmd->args.arm.interval_us != CLOCK_CAPTURE_INTERVAL_US)
            return CLOCK_COMMAND_BAD_ARGUMENT;
        if (!same_id(owner, &scope->owner_id))
            return CLOCK_COMMAND_NOT_OWNER;
        if (c->port.now_us(c->port.context) >= scope->deadline_local_us)
            return CLOCK_COMMAND_EXPIRED;
        accepted = clock_control_arm(c, scope, cmd->args.arm.count, cmd->args.arm.interval_us);
    } else {
        status = authorize(c, owner, &cmd->calibration_id);
        if (status != CLOCK_COMMAND_OK)
            return status;
        const clock_control_scope *scope = &c->arm.scope;
        switch (cmd->kind) {
        case CLOCK_CMD_ARM_RECEIPT:
            accepted = clock_control_armed(c, scope, &out->result.armed);
            break;
        case CLOCK_CMD_EMIT:
            if (!c->port.start_source || !c->port.stop_source)
                return CLOCK_COMMAND_UNSUPPORTED;
            if (!cmd->args.peer)
                return CLOCK_COMMAND_BAD_ARGUMENT;
            accepted = clock_control_emit(c, scope, cmd->args.peer);
            break;
        case CLOCK_CMD_INSTALL:
            if (!cmd->args.mapping)
                return CLOCK_COMMAND_BAD_ARGUMENT;
            accepted = clock_control_install(c, scope, cmd->args.mapping);
            break;
        case CLOCK_CMD_LOOKUP:
            accepted = clock_control_mapping(c, scope, &out->result.mapping);
            break;
        case CLOCK_CMD_PAGE:
            status = page(c, cmd, &report, &out->result.page);
            accepted = status == CLOCK_COMMAND_OK;
            break;
        case CLOCK_CMD_STOP:
            accepted = clock_control_stop(c, scope);
            break;
        default:
            return CLOCK_COMMAND_BAD_ARGUMENT;
        }
    }

    // Recheck before publishing. A lease may have expired during a partial page or platform call.
    report = clock_control_snapshot(c);
    clock_command_status auth = authorize(c, owner, &cmd->calibration_id);
    if (auth != CLOCK_COMMAND_OK) {
        memset(out, 0, sizeof(*out));
        return auth;
    }
    if (accepted && cmd->kind != CLOCK_CMD_PAGE && cmd->kind != CLOCK_CMD_STOP) {
        if (report.state != CLOCK_ARMED && report.state != CLOCK_MAPPED)
            accepted = false;
        if (cmd->kind == CLOCK_CMD_ARM_RECEIPT && report.capture.recorded)
            accepted = false;
        if (!accepted)
            memset(&out->result, 0, sizeof(out->result));
    }
    out->attributed = true;
    out->scope = c->arm.scope;
    out->report = report;
    if (status != CLOCK_COMMAND_OK)
        return status;
    return accepted ? CLOCK_COMMAND_OK : rejection(&report);
}

clock_command_status clock_commands_execute(clock_control *c, const clock_identifier *owner,
                                            const clock_command *cmd, clock_command_reply *out)
{
    if (!out)
        return CLOCK_COMMAND_BAD_ARGUMENT;
    // Keep the previous receipt or mapping usable as input while reusing the reply buffer.
    clock_command_reply next = {0};
    clock_command_status status = execute(c, owner, cmd, &next);
    *out = next;
    return status;
}
