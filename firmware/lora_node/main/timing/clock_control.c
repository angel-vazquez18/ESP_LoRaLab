#include "timing/clock_control.h"
#include <string.h>

#define MAX_MAPPING_AGE_US 2000000
#define MAX_UNCERTAINTY_US 1000

static bool nonzero(const uint8_t *data, size_t length)
{
    for (size_t i = 0; i < length; i++)
        if (data[i])
            return true;
    return false;
}

static bool identifier_equal(clock_identifier a, clock_identifier b)
{
    return memcmp(a.bytes, b.bytes, sizeof(a.bytes)) == 0;
}

static bool terminated(const char *text, size_t capacity)
{
    return text[0] && memchr(text, 0, capacity);
}

static bool valid_endpoint(const clock_endpoint *e)
{
    return terminated(e->device_id, sizeof(e->device_id)) &&
           terminated(e->boot_id, sizeof(e->boot_id)) &&
           nonzero(e->capture_id.bytes, sizeof(e->capture_id.bytes));
}

static bool valid_scope(const clock_control_scope *s)
{
    return s && (s->role == CLOCK_ROLE_A || s->role == CLOCK_ROLE_B) &&
           nonzero(s->owner_id.bytes, sizeof(s->owner_id.bytes)) &&
           nonzero(s->run_id.bytes, sizeof(s->run_id.bytes)) &&
           nonzero(s->configuration_sha256, sizeof(s->configuration_sha256)) &&
           nonzero(s->calibration_id.bytes, sizeof(s->calibration_id.bytes)) &&
           valid_endpoint(&s->a) && valid_endpoint(&s->b) && strcmp(s->a.device_id, s->b.device_id);
}

static bool same_endpoint(const clock_endpoint *a, const clock_endpoint *b)
{
    return !strcmp(a->device_id, b->device_id) && !strcmp(a->boot_id, b->boot_id) &&
           identifier_equal(a->capture_id, b->capture_id);
}

static bool same_epoch(const clock_control_scope *a, const clock_control_scope *b)
{
    return !memcmp(a->configuration_sha256, b->configuration_sha256,
                   sizeof(a->configuration_sha256)) &&
           a->session_id == b->session_id && identifier_equal(a->run_id, b->run_id) &&
           identifier_equal(a->calibration_id, b->calibration_id) && same_endpoint(&a->a, &b->a) &&
           same_endpoint(&a->b, &b->b);
}

static bool matches(const clock_control *c, const clock_control_scope *s)
{
    const clock_control_scope *held = &c->arm.scope;
    return valid_scope(s) && same_epoch(held, s) && held->role == s->role &&
           held->config_revision == s->config_revision &&
           held->deadline_local_us == s->deadline_local_us &&
           identifier_equal(held->owner_id, s->owner_id);
}

static bool active(const clock_control *c)
{
    return c->state == CLOCK_ARMED || c->state == CLOCK_MAPPED;
}

static clock_capture_report input_report(clock_control *c)
{
    if (c->input_bound)
        c->port.lock_input(c->port.context);
    clock_capture_report report = clock_capture_snapshot(&c->capture);
    if (c->input_bound)
        c->port.unlock_input(c->port.context);
    return report;
}

static void retire(clock_control *c, clock_control_state reason)
{
    // Keep the initial cause and raw prefix even if a peripheral takes another stop attempt.
    c->state = reason;
    if (c->source_bound && c->port.stop_source(c->port.context))
        c->source_bound = false;
    if (c->input_bound && c->port.stop_input(c->port.context)) {
        c->input_bound = false;
        clock_capture_stop(&c->capture);
    }
    c->cleanup_pending = c->source_bound || c->input_bound;
}

void clock_control_init(clock_control *c, clock_control_port port)
{
    *c = (clock_control){.port = port, .state = CLOCK_UNARMED};
    clock_capture_reset(&c->capture);
}

bool clock_control_unlink(clock_control *c)
{
    if (c->state == CLOCK_UNARMED)
        return true;
    c->owner_retired = true;
    retire(c, active(c) ? CLOCK_OWNER_LOST : c->state);
    return !c->cleanup_pending;
}

void clock_control_tick(clock_control *c)
{
    if (c->state != CLOCK_UNARMED && !c->owner_retired &&
        !c->port.owned(c->port.context, &c->arm.scope)) {
        clock_control_unlink(c);
        return;
    }
    if (c->cleanup_pending) {
        retire(c, c->state);
        return;
    }
    if (!active(c))
        return;
    int64_t now = c->port.now_us(c->port.context);
    if (now < c->last_poll_us) {
        retire(c, CLOCK_INPUT_INVALID);
        return;
    }
    c->last_poll_us = now;
    clock_capture_state state = input_report(c).state;
    if (state != CLOCK_CAPTURE_ACTIVE && state != CLOCK_CAPTURE_BURST_READY)
        retire(c, CLOCK_INPUT_INVALID);
    else if (now > c->arm.scope.deadline_local_us ||
             (c->state == CLOCK_MAPPED && now > c->mapping.valid_until_local_us))
        retire(c, CLOCK_EXPIRED);
}

bool clock_control_arm(clock_control *c, const clock_control_scope *s, uint32_t count,
                       uint32_t interval_us)
{
    clock_control_tick(c);
    if (!valid_scope(s) || active(c) || c->cleanup_pending || !c->port.now_us || !c->port.owned ||
        !c->port.start_input || !c->port.stop_input || !c->port.lock_input ||
        !c->port.unlock_input || !c->port.owned(c->port.context, s) ||
        interval_us != CLOCK_CAPTURE_INTERVAL_US || (count != 0 && count != CLOCK_CAPTURE_BURST) ||
        !c->port.tolerance_us || c->port.tolerance_us >= interval_us / 2 ||
        c->port.method < CLOCK_EDGE_FIXTURE || c->port.method > CLOCK_EDGE_HARDWARE_LATCH)
        return false;
    if (c->state != CLOCK_UNARMED &&
        (c->emitted != input_report(c).recorded ||
         identifier_equal(c->arm.scope.calibration_id, s->calibration_id) ||
         identifier_equal(c->arm.scope.a.capture_id, s->a.capture_id) ||
         identifier_equal(c->arm.scope.b.capture_id, s->b.capture_id)))
        return false;
    int64_t now = c->port.now_us(c->port.context);
    if (now < 0 || now >= s->deadline_local_us)
        return false;
    clock_capture_reset(&c->capture);
    if (!clock_capture_arm(&c->capture, count, c->port.tolerance_us))
        return false;
    c->arm = (clock_arm_receipt){.scope = *s, .count = count, .interval_us = interval_us};
    c->last_poll_us = now;
    c->emitted = 0;
    c->owner_retired = false;
    c->mapping = (clock_mapping){0};
    c->mapping_activation = (clock_mapping_activation){0};
    c->had_mapping = false;
    c->state = CLOCK_ARMED;
    c->input_bound = true; // A failed start may already have touched its peripheral.
    if (!c->port.start_input(c->port.context, &c->capture)) {
        retire(c, CLOCK_PLATFORM_ERROR);
        return false;
    }
    return true;
}

bool clock_control_armed(clock_control *c, const clock_control_scope *s, clock_arm_receipt *receipt)
{
    clock_control_tick(c);
    if (!receipt || c->state != CLOCK_ARMED || !matches(c, s) || input_report(c).recorded)
        return false;
    *receipt = c->arm;
    return true;
}

bool clock_control_emit(clock_control *c, const clock_control_scope *s,
                        const clock_arm_receipt *peer)
{
    clock_control_tick(c);
    if (c->state != CLOCK_ARMED || !matches(c, s) || s->role != CLOCK_ROLE_A || c->source_bound ||
        !c->port.start_source || !c->port.stop_source || !peer || !valid_scope(&peer->scope) ||
        peer->scope.role != CLOCK_ROLE_B || !same_epoch(s, &peer->scope) ||
        peer->count != c->arm.count || peer->interval_us != c->arm.interval_us ||
        input_report(c).recorded != 0)
        return false;
    c->source_bound = true;
    if (!c->port.start_source(c->port.context, c->arm.count, c->arm.interval_us)) {
        retire(c, CLOCK_PLATFORM_ERROR);
        return false;
    }
    return true;
}

static bool take_sample(clock_control *c, clock_control_sample *out)
{
    if (!out || !clock_capture_pop(&c->capture, &out->edge))
        return false;
    out->scope = c->arm.scope;
    out->method = c->port.method;
    c->history[out->edge.index % CLOCK_CAPTURE_BURST] = out->edge;
    c->emitted = out->edge.index + 1;
    return true;
}

bool clock_control_next(clock_control *c, const clock_control_scope *s, clock_control_sample *out)
{
    clock_control_tick(c);
    return c->state != CLOCK_UNARMED && !c->owner_retired && matches(c, s) &&
           c->port.owned(c->port.context, s) && take_sample(c, out);
}

bool clock_control_archive_next(clock_control *c, clock_control_sample *out)
{
    clock_control_tick(c);
    return c->state != CLOCK_UNARMED && !active(c) && !c->cleanup_pending && take_sample(c, out);
}

static bool coefficient_valid(clock_coefficient v)
{
    return v.denominator && v.fraction < v.denominator;
}

bool clock_control_install(clock_control *c, const clock_control_scope *s, const clock_mapping *map)
{
    clock_control_tick(c);
    if (!active(c) || !matches(c, s) || !map || c->emitted < CLOCK_CAPTURE_BURST ||
        map->pulse_index < CLOCK_CAPTURE_BURST - 1 || map->pulse_index >= c->emitted ||
        c->emitted - map->pulse_index > CLOCK_CAPTURE_BURST ||
        (c->had_mapping && map->pulse_index <= c->mapping.pulse_index) ||
        !terminated(map->reference_device_id, sizeof(map->reference_device_id)) ||
        !terminated(map->reference_boot_id, sizeof(map->reference_boot_id)) ||
        strcmp(map->reference_device_id, s->a.device_id) ||
        strcmp(map->reference_boot_id, s->a.boot_id) || !coefficient_valid(map->scale) ||
        map->scale.whole < 0 || (!map->scale.whole && !map->scale.fraction) ||
        !coefficient_valid(map->offset_us) ||
        !nonzero(map->bounds_evidence_sha256, sizeof(map->bounds_evidence_sha256)))
        return false;
    clock_capture_edge update = c->history[map->pulse_index % CLOCK_CAPTURE_BURST];
    if (update.index != map->pulse_index || update.local_us != map->update_local_us ||
        map->update_local_us > c->last_poll_us ||
        map->valid_until_local_us < map->update_local_us ||
        map->valid_until_local_us > s->deadline_local_us ||
        map->valid_until_local_us - map->update_local_us > MAX_MAPPING_AGE_US)
        return false;
    // Recheck after validation. The successful poll is the install's serialized
    // effective tick. Independent events stamped at that tick need causal ordering.
    clock_control_tick(c);
    if (!active(c))
        return false;
    if (map->valid_until_local_us < c->last_poll_us || !map->uncertainty_us ||
        map->uncertainty_us > MAX_UNCERTAINTY_US) {
        retire(c,
               map->valid_until_local_us < c->last_poll_us ? CLOCK_EXPIRED : CLOCK_MAPPING_INVALID);
        return false;
    }
    uint32_t previous_pulse = c->had_mapping ? c->mapping.pulse_index : UINT32_MAX;
    c->mapping_activation = (clock_mapping_activation){.effective_local_us = c->last_poll_us,
                                                       .pulse_index = map->pulse_index,
                                                       .previous_pulse_index = previous_pulse};
    c->mapping = *map;
    c->had_mapping = true;
    c->state = CLOCK_MAPPED;
    return true;
}

bool clock_control_mapping(clock_control *c, const clock_control_scope *s, clock_mapping *out)
{
    clock_control_tick(c);
    if (!out || c->state != CLOCK_MAPPED || !matches(c, s))
        return false;
    *out = c->mapping;
    return true;
}

bool clock_control_stop(clock_control *c, const clock_control_scope *s)
{
    clock_control_tick(c);
    if (c->state == CLOCK_UNARMED || c->owner_retired || !matches(c, s) ||
        !c->port.owned(c->port.context, s))
        return false;
    if (active(c))
        retire(c, CLOCK_STOPPED);
    return !c->cleanup_pending;
}

clock_control_report clock_control_snapshot(clock_control *c)
{
    clock_control_tick(c);
    clock_capture_report capture = input_report(c);
    clock_control_report report = {.state = c->state,
                                   .unread = capture.recorded - c->emitted,
                                   .cleanup_pending = c->cleanup_pending,
                                   .input_bound = c->input_bound,
                                   .source_bound = c->source_bound,
                                   .owner_retired = c->owner_retired,
                                   .capture = capture};
    if (c->state == CLOCK_MAPPED)
        report.mapping_activation = c->mapping_activation;
    return report;
}
