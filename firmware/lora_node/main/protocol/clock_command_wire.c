#include "protocol/clock_command_wire.h"
#include "protocol/strict_json.h"
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#define SAFE_INTEGER UINT64_C(9007199254740991)
#define GET(o, k) cJSON_GetObjectItemCaseSensitive((o), (k))
#define TEXT(o, k) cJSON_GetStringValue(GET((o), (k)))
#define LEN(a) (sizeof(a) / sizeof((a)[0]))

enum { ACTIVATION_RECEIPT_VERSION = 1 };

static bool keys(const cJSON *o, const char *const names[], size_t n)
{
    if (!cJSON_IsObject(o) || cJSON_GetArraySize(o) != (int)n)
        return false;
    for (size_t i = 0; i < n; ++i)
        if (!GET(o, names[i]))
            return false;
    return true;
}

static int hex(char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    return -1;
}

static bool hexadecimal(const char *s, uint8_t *out, size_t bytes, bool uuid)
{
    if (!s || strlen(s) != bytes * 2 + (uuid ? 4 : 0))
        return false;
    for (size_t i = 0; i < bytes; ++i) {
        if (uuid && (i == 4 || i == 6 || i == 8 || i == 10) && *s++ != '-')
            return false;
        int a = hex(*s++), b = hex(*s++);
        if (a < 0 || b < 0)
            return false;
        out[i] = (uint8_t)(a * 16 + b);
    }
    return true;
}

static bool id_matches(const char *s, const clock_identifier *id)
{
    clock_identifier value;
    return hexadecimal(s, value.bytes, sizeof(value.bytes), true) &&
           !memcmp(value.bytes, id->bytes, sizeof(value.bytes));
}

static bool endpoint_valid(const clock_endpoint *e)
{
    if (!memchr(e->device_id, 0, sizeof(e->device_id)) || strlen(e->device_id) != 16 ||
        strncmp(e->device_id, "esp-", 4) || !memchr(e->boot_id, 0, sizeof(e->boot_id)) ||
        strncmp(e->boot_id, e->device_id, 16) || e->boot_id[16] != ':' || e->boot_id[17] < '1' ||
        e->boot_id[17] > '9')
        return false;
    for (size_t i = 4; i < 16; ++i)
        if (hex(e->device_id[i]) < 0)
            return false;
    uint64_t boot = 0;
    for (const char *p = e->boot_id + 17; *p; ++p) {
        if (*p < '0' || *p > '9')
            return false;
        boot = boot * 10 + (unsigned)(*p - '0');
        if (boot > UINT32_MAX)
            return false;
    }
    return true;
}

static bool same_endpoint(const clock_endpoint *a, const clock_endpoint *b)
{
    return !strcmp(a->device_id, b->device_id) && !strcmp(a->boot_id, b->boot_id) &&
           !memcmp(&a->capture_id, &b->capture_id, sizeof(a->capture_id));
}

// A prepared epoch can change without changing the client identifier or calibration selector.
static bool same_scope(const clock_control_scope *a, const clock_control_scope *b)
{
    return a->role == b->role && a->config_revision == b->config_revision &&
           a->session_id == b->session_id && a->deadline_local_us == b->deadline_local_us &&
           !memcmp(&a->owner_id, &b->owner_id, sizeof(a->owner_id)) &&
           !memcmp(&a->run_id, &b->run_id, sizeof(a->run_id)) &&
           !memcmp(&a->calibration_id, &b->calibration_id, sizeof(a->calibration_id)) &&
           !memcmp(a->configuration_sha256, b->configuration_sha256, 32) &&
           same_endpoint(&a->a, &b->a) && same_endpoint(&a->b, &b->b);
}

static bool magnitude(const cJSON *v, bool wide, bool *negative, uint64_t *value)
{
    if (strict_json_integer(v)) {
        double d = v->valuedouble;
        if (!isfinite(d) || fabs(d) > (double)SAFE_INTEGER || (d == 0 && signbit(d)))
            return false;
        *negative = d < 0;
        *value = (uint64_t)fabs(d);
        return true;
    }
    const char *p = cJSON_GetStringValue(v);
    if (!wide || !p)
        return false;
    *negative = *p == '-';
    if (*negative)
        ++p;
    if (*p < '1' || *p > '9')
        return false;
    uint64_t n = 0;
    do {
        if (*p < '0' || *p > '9')
            return false;
        unsigned digit = (unsigned)(*p - '0');
        if (n > (UINT64_MAX - digit) / 10)
            return false;
        n = n * 10 + digit;
    } while (*++p);
    if (n <= SAFE_INTEGER)
        return false;
    *value = n;
    return true;
}

static bool unsigned_value(const cJSON *v, bool wide, uint64_t *value)
{
    bool negative;
    return magnitude(v, wide, &negative, value) && !negative;
}

static bool counter(const cJSON *o, const char *key, uint32_t *out)
{
    uint64_t value;
    if (!unsigned_value(GET(o, key), false, &value) || value > UINT32_MAX)
        return false;
    *out = (uint32_t)value;
    return true;
}

static bool tick(const cJSON *o, const char *key, int64_t *out)
{
    uint64_t value;
    if (!unsigned_value(GET(o, key), false, &value))
        return false;
    *out = (int64_t)value;
    return true;
}

static bool reduced(clock_coefficient c)
{
    if (!c.denominator || c.fraction >= c.denominator)
        return false;
    uint64_t a = c.denominator, b = c.fraction;
    while (b) {
        uint64_t r = a % b;
        a = b;
        b = r;
    }
    return a == 1;
}

static bool coefficient(const cJSON *v, clock_coefficient *c)
{
    static const char *const fields[] = {"whole", "fraction", "denominator"};
    uint64_t n;
    bool negative;
    if (!keys(v, fields, LEN(fields)) || !magnitude(GET(v, "whole"), true, &negative, &n) ||
        n > (uint64_t)INT64_MAX + negative ||
        !unsigned_value(GET(v, "fraction"), true, &c->fraction) ||
        !unsigned_value(GET(v, "denominator"), true, &c->denominator))
        return false;
    c->whole = n > INT64_MAX ? INT64_MIN : negative ? -(int64_t)n : (int64_t)n;
    return reduced(*c);
}

static bool mapping(const cJSON *args, const clock_endpoint *ref, clock_mapping *m,
                    bool *activation_requested)
{
    static const char *const fields[] = {
        "calibration_id",  "reference_device_id",   "reference_boot_id", "scale",
        "offset_us",       "uncertainty_us",        "valid_until_us",    "pulse_index",
        "update_local_us", "bounds_evidence_sha256", "activation_receipt_version"};
    const cJSON *version = GET(args, "activation_receipt_version");
    if (version &&
        (!strict_json_integer(version) || version->valuedouble != ACTIVATION_RECEIPT_VERSION))
        return false;
    const char *device = TEXT(args, "reference_device_id"), *boot = TEXT(args, "reference_boot_id");
    if (!keys(args, fields, version ? LEN(fields) : LEN(fields) - 1) || !device || !boot ||
        strcmp(device, ref->device_id) || strcmp(boot, ref->boot_id))
        return false;
    *activation_requested = version != NULL;
    memcpy(m->reference_device_id, ref->device_id, sizeof(m->reference_device_id));
    memcpy(m->reference_boot_id, ref->boot_id, sizeof(m->reference_boot_id));
    return coefficient(GET(args, "scale"), &m->scale) &&
           coefficient(GET(args, "offset_us"), &m->offset_us) &&
           counter(args, "uncertainty_us", &m->uncertainty_us) &&
           counter(args, "pulse_index", &m->pulse_index) &&
           tick(args, "valid_until_us", &m->valid_until_local_us) &&
           tick(args, "update_local_us", &m->update_local_us) &&
           hexadecimal(TEXT(args, "bounds_evidence_sha256"), m->bounds_evidence_sha256, 32, false);
}

static const char *const names[] = {
    [CLOCK_CMD_ARM] = "clock.arm",       [CLOCK_CMD_ARM_RECEIPT] = "clock.receipt",
    [CLOCK_CMD_EMIT] = "clock.emit",     [CLOCK_CMD_INSTALL] = "clock.install",
    [CLOCK_CMD_LOOKUP] = "clock.lookup", [CLOCK_CMD_PAGE] = "clock.page",
    [CLOCK_CMD_STOP] = "clock.stop"};

static bool find_kind(const char *name, clock_command_kind *kind)
{
    for (size_t i = 0; name && i < LEN(names); ++i) {
        if (!strcmp(name, names[i])) {
            *kind = (clock_command_kind)i;
            return true;
        }
    }
    return false;
}

clock_wire_access clock_wire_classify(const char *name)
{
    clock_command_kind kind;
    if (!find_kind(name, &kind))
        return CLOCK_WIRE_UNKNOWN;
    return kind == CLOCK_CMD_ARM_RECEIPT || kind == CLOCK_CMD_PAGE || kind == CLOCK_CMD_LOOKUP
               ? CLOCK_WIRE_READ
               : CLOCK_WIRE_MUTATION;
}

clock_wire_error clock_wire_error_for(clock_command_status status)
{
    static const clock_wire_error errors[] = {
        [CLOCK_COMMAND_OK] = {NULL, NULL, NULL},
        [CLOCK_COMMAND_UNSUPPORTED] = {"MISSING_CAPABILITY", "Clock capture unavailable", NULL},
        [CLOCK_COMMAND_BAD_ARGUMENT] = {"INVALID_ARGUMENT", "Invalid clock parameters", "args"},
        [CLOCK_COMMAND_NOT_OWNER] = {"NOT_OWNER", "Clock lease no longer current", NULL},
        [CLOCK_COMMAND_WRONG_CAPTURE] = {"CLOCK_INVALID", "Clock capture epoch mismatch", NULL},
        [CLOCK_COMMAND_NOT_READY] = {"INVALID_STATE", "Clock operation unavailable in this state",
                                     NULL},
        [CLOCK_COMMAND_EXPIRED] = {"CLOCK_INVALID", "Clock validity interval expired", NULL},
        [CLOCK_COMMAND_INVALID_CAPTURE] = {"CLOCK_INVALID", "Invalid capture or mapping", NULL},
        [CLOCK_COMMAND_PLATFORM_ERROR] = {"IO_ERROR", "Clock port failed or cleanup pending", NULL},
        [CLOCK_COMMAND_CURSOR_GAP] = {"OFFSET_MISMATCH", "Capture edges are no longer retained",
                                      "first_index"},
    };
    if ((size_t)status < LEN(errors))
        return errors[status];
    return (clock_wire_error){"INTERNAL_ERROR", "Unrecognized clock status", NULL};
}

static clock_command_status decode(const cJSON *env, const clock_wire_authority *auth,
                                   clock_control *c, clock_command *cmd, clock_mapping *m,
                                   bool *activation_requested)
{
    if (!find_kind(TEXT(env, "name"), &cmd->kind))
        return CLOCK_COMMAND_UNSUPPORTED;
    if (!c || !c->port.owned)
        return CLOCK_COMMAND_UNSUPPORTED;
    if (!auth || !auth->lease_owner || !auth->prepared ||
        !id_matches(TEXT(env, "client_id"), auth->lease_owner))
        return CLOCK_COMMAND_NOT_OWNER;
    const clock_control_scope *s = auth->prepared;
    if (!endpoint_valid(&s->a) || !endpoint_valid(&s->b) ||
        (s->role != CLOCK_ROLE_A && s->role != CLOCK_ROLE_B) ||
        memcmp(auth->lease_owner, &s->owner_id, sizeof(s->owner_id)))
        return CLOCK_COMMAND_NOT_OWNER;
    if (!c->port.owned(c->port.context, s)) {
        // Fence only the actually held epoch if its independent lease has also expired.
        clock_control_tick(c);
        return CLOCK_COMMAND_NOT_OWNER;
    }
    if (s->deadline_local_us <= 0 || (uint64_t)s->deadline_local_us > SAFE_INTEGER)
        return CLOCK_COMMAND_BAD_ARGUMENT;
    const char *boot = TEXT(env, "target_boot_id");
    if (!boot || strcmp(boot, s->role == CLOCK_ROLE_A ? s->a.boot_id : s->b.boot_id) ||
        !id_matches(TEXT(env, "run_id"), &s->run_id))
        return CLOCK_COMMAND_WRONG_CAPTURE;
    const cJSON *args = GET(env, "args");
    if (!id_matches(TEXT(args, "calibration_id"), &s->calibration_id))
        return CLOCK_COMMAND_WRONG_CAPTURE;
    if (cmd->kind != CLOCK_CMD_ARM && c->state != CLOCK_UNARMED && !same_scope(&c->arm.scope, s))
        return CLOCK_COMMAND_WRONG_CAPTURE;
    cmd->calibration_id = s->calibration_id;
    static const char *const simple[] = {"calibration_id"};
    static const char *const burst[] = {"calibration_id", "count", "interval_us"};
    static const char *const page[] = {"calibration_id", "first_index", "limit"};
    switch (cmd->kind) {
    case CLOCK_CMD_ARM:
    case CLOCK_CMD_EMIT: {
        uint32_t count, interval;
        if (!keys(args, burst, LEN(burst)) || !counter(args, "count", &count) ||
            !counter(args, "interval_us", &interval) ||
            (count != 0 && count != CLOCK_CAPTURE_BURST) || interval != CLOCK_CAPTURE_INTERVAL_US)
            return CLOCK_COMMAND_BAD_ARGUMENT;
        if (cmd->kind == CLOCK_CMD_ARM) {
            cmd->args.arm.scope = s;
            cmd->args.arm.count = count;
            cmd->args.arm.interval_us = interval;
        } else {
            if (!auth->peer_receipt || auth->peer_receipt->count != count ||
                auth->peer_receipt->interval_us != interval)
                return CLOCK_COMMAND_NOT_READY;
            cmd->args.peer = auth->peer_receipt;
        }
        break;
    }
    case CLOCK_CMD_INSTALL:
        if (!mapping(args, &s->a, m, activation_requested))
            return CLOCK_COMMAND_BAD_ARGUMENT;
        cmd->args.mapping = m;
        break;
    case CLOCK_CMD_PAGE:
        if (!keys(args, page, LEN(page)) ||
            !counter(args, "first_index", &cmd->args.page.first_index) ||
            !counter(args, "limit", &cmd->args.page.limit) || !cmd->args.page.limit ||
            cmd->args.page.limit > CLOCK_COMMAND_PAGE_MAX)
            return CLOCK_COMMAND_BAD_ARGUMENT;
        break;
    default:
        if (!keys(args, simple, LEN(simple)))
            return CLOCK_COMMAND_BAD_ARGUMENT;
    }
    return CLOCK_COMMAND_OK;
}

static bool put(cJSON *o, const char *key, cJSON *v)
{
    if (o && v && cJSON_AddItemToObjectCS(o, key, v))
        return true;
    cJSON_Delete(v);
    return false;
}

static cJSON *finished(cJSON *o, bool ok)
{
    if (ok)
        return o;
    cJSON_Delete(o);
    return NULL;
}

static cJSON *integer(uint64_t n, bool negative, bool wide)
{
    char s[22];
    if (n > SAFE_INTEGER && !wide)
        return NULL;
    snprintf(s, sizeof(s), "%s%" PRIu64, negative ? "-" : "", n);
    // cJSON's numeric printer may use exponent notation. Strict consumers require integer tokens.
    return n > SAFE_INTEGER ? cJSON_CreateString(s) : cJSON_CreateRaw(s);
}

static cJSON *signed_integer(int64_t n, bool wide)
{
    return integer(n < 0 ? (uint64_t)(-(n + 1)) + 1 : (uint64_t)n, n < 0, wide);
}

static cJSON *hex_text(const uint8_t *bytes, size_t n, bool uuid)
{
    static const char alphabet[] = "0123456789abcdef";
    char s[65], *p = s;
    for (size_t i = 0; i < n; ++i) {
        if (uuid && (i == 4 || i == 6 || i == 8 || i == 10))
            *p++ = '-';
        *p++ = alphabet[bytes[i] >> 4];
        *p++ = alphabet[bytes[i] & 15];
    }
    *p = 0;
    return cJSON_CreateString(s);
}

static cJSON *endpoint(const clock_endpoint *e)
{
    cJSON *o = cJSON_CreateObject();
    return finished(o, put(o, "device_id", cJSON_CreateString(e->device_id)) &&
                           put(o, "boot_id", cJSON_CreateString(e->boot_id)) &&
                           put(o, "capture_id", hex_text(e->capture_id.bytes, 16, true)));
}

cJSON *clock_wire_epoch(const clock_control_scope *s)
{
    cJSON *o = cJSON_CreateObject();
    char session[17];
    snprintf(session, sizeof(session), "%016" PRIx64, s->session_id);
    return finished(
        o, put(o, "run_id", hex_text(s->run_id.bytes, 16, true)) &&
               put(o, "calibration_id", hex_text(s->calibration_id.bytes, 16, true)) &&
               put(o, "role", cJSON_CreateString(s->role == CLOCK_ROLE_A ? "A" : "B")) &&
               put(o, "session_id",
                   s->session_id ? cJSON_CreateString(session) : cJSON_CreateNull()) &&
               put(o, "config_revision", integer(s->config_revision, false, false)) &&
               put(o, "configuration_sha256", hex_text(s->configuration_sha256, 32, false)) &&
               put(o, "deadline_local_us", signed_integer(s->deadline_local_us, false)) &&
               put(o, "a", endpoint(&s->a)) && put(o, "b", endpoint(&s->b)));
}

static bool parse_endpoint(const cJSON *o, clock_endpoint *e)
{
    static const char *const fields[] = {"device_id", "boot_id", "capture_id"};
    const char *device = TEXT(o, "device_id"), *boot = TEXT(o, "boot_id");
    if (!keys(o, fields, LEN(fields)) || !device || !boot ||
        strlen(device) >= sizeof(e->device_id) || strlen(boot) >= sizeof(e->boot_id) ||
        !hexadecimal(TEXT(o, "capture_id"), e->capture_id.bytes, 16, true))
        return false;
    strcpy(e->device_id, device);
    strcpy(e->boot_id, boot);
    return endpoint_valid(e);
}

static bool nonzero(const uint8_t *data, size_t size)
{
    for (size_t i = 0; i < size; i++) {
        if (data[i])
            return true;
    }
    return false;
}

bool clock_wire_parse_epoch(const cJSON *o, const char *owner, clock_control_scope *s)
{
    static const char *const fields[] = {
        "run_id", "session_id", "calibration_id", "role", "configuration_sha256",
        "config_revision", "deadline_local_us", "a", "b"};
    *s = (clock_control_scope){0};
    const char *role = TEXT(o, "role");
    uint8_t session[8];
    if (!keys(o, fields, LEN(fields)) || !role ||
        (strcmp(role, "A") && strcmp(role, "B")) ||
        !hexadecimal(owner, s->owner_id.bytes, 16, true) ||
        !hexadecimal(TEXT(o, "run_id"), s->run_id.bytes, 16, true) ||
        !hexadecimal(TEXT(o, "calibration_id"), s->calibration_id.bytes, 16, true) ||
        !hexadecimal(TEXT(o, "configuration_sha256"), s->configuration_sha256, 32, false) ||
        !hexadecimal(TEXT(o, "session_id"), session, sizeof(session), false) ||
        !counter(o, "config_revision", &s->config_revision) || !s->config_revision ||
        !tick(o, "deadline_local_us", &s->deadline_local_us) || !s->deadline_local_us ||
        !parse_endpoint(GET(o, "a"), &s->a) || !parse_endpoint(GET(o, "b"), &s->b))
        return false;
    s->role = *role == 'A' ? CLOCK_ROLE_A : CLOCK_ROLE_B;
    for (size_t i = 0; i < sizeof(session); i++)
        s->session_id = (s->session_id << 8) | session[i];
    return s->session_id && strcmp(s->a.device_id, s->b.device_id) &&
           memcmp(s->a.capture_id.bytes, s->b.capture_id.bytes, 16) &&
           nonzero(s->owner_id.bytes, 16) && nonzero(s->run_id.bytes, 16) &&
           nonzero(s->calibration_id.bytes, 16) && nonzero(s->configuration_sha256, 32) &&
           nonzero(s->a.capture_id.bytes, 16) && nonzero(s->b.capture_id.bytes, 16);
}

bool clock_wire_parse_peer(const cJSON *o, const char *owner, const clock_control_scope *local,
                           clock_arm_receipt *peer)
{
    static const char *const fields[] = {"epoch", "count", "interval_us", "report"};
    static const char *const report_fields[] = {
        "state", "cleanup_pending", "input_bound", "source_bound", "capture_state",
        "recorded", "unread", "rejected_edge"};
    const cJSON *status = GET(o, "report");
    const char *state = TEXT(status, "state"), *capture = TEXT(status, "capture_state");
    uint32_t recorded, unread;
    if (!keys(o, fields, LEN(fields)) || !keys(status, report_fields, LEN(report_fields)) ||
        !state || strcmp(state, "armed") || !capture || strcmp(capture, "active") ||
        !cJSON_IsFalse(GET(status, "cleanup_pending")) || !cJSON_IsTrue(GET(status, "input_bound")) ||
        !cJSON_IsFalse(GET(status, "source_bound")) || !cJSON_IsNull(GET(status, "rejected_edge")) ||
        !counter(status, "recorded", &recorded) || recorded ||
        !counter(status, "unread", &unread) || unread ||
        !clock_wire_parse_epoch(GET(o, "epoch"), owner, &peer->scope) ||
        !counter(o, "count", &peer->count) ||
        (peer->count && peer->count != CLOCK_CAPTURE_BURST) ||
        !counter(o, "interval_us", &peer->interval_us) ||
        peer->interval_us != CLOCK_CAPTURE_INTERVAL_US)
        return false;
    // The peer's lease UUID, configuration revision and deadline are local to B.
    const clock_control_scope *s = &peer->scope;
    return local->role == CLOCK_ROLE_A && s->role == CLOCK_ROLE_B &&
           local->session_id == s->session_id &&
           !memcmp(local->calibration_id.bytes, s->calibration_id.bytes, 16) &&
           !memcmp(local->run_id.bytes, s->run_id.bytes, 16) &&
           !memcmp(local->configuration_sha256, s->configuration_sha256, 32) &&
           same_endpoint(&local->a, &s->a) && same_endpoint(&local->b, &s->b);
}

static cJSON *edge(clock_capture_edge e)
{
    cJSON *o = cJSON_CreateObject();
    return finished(o, put(o, "pulse_index", integer(e.index, false, false)) &&
                           put(o, "capture_us", signed_integer(e.local_us, false)));
}

static cJSON *report(const clock_control_report *r)
{
    static const char *const states[] = {"unarmed",    "armed",         "mapped",
                                         "expired",    "input_invalid", "mapping_invalid",
                                         "owner_lost", "stopped",       "platform_error"};
    static const char *const capture[] = {
        "idle",       "active",        "burst_ready",  "stopped",  "short_burst",
        "extra_edge", "bad_timestamp", "bad_interval", "overflow", "index_exhausted"};
    if ((size_t)r->state >= LEN(states) || (size_t)r->capture.state >= LEN(capture))
        return NULL;
    cJSON *o = cJSON_CreateObject();
    return finished(o, put(o, "state", cJSON_CreateString(states[r->state])) &&
                           put(o, "cleanup_pending", cJSON_CreateBool(r->cleanup_pending)) &&
                           put(o, "input_bound", cJSON_CreateBool(r->input_bound)) &&
                           put(o, "source_bound", cJSON_CreateBool(r->source_bound)) &&
                           put(o, "capture_state", cJSON_CreateString(capture[r->capture.state])) &&
                           put(o, "recorded", integer(r->capture.recorded, false, false)) &&
                           put(o, "unread", integer(r->unread, false, false)) &&
                           put(o, "rejected_edge",
                               r->capture.has_rejected_edge ? edge(r->capture.rejected_edge)
                                                            : cJSON_CreateNull()));
}

static cJSON *coefficient_result(clock_coefficient c)
{
    if (!reduced(c))
        return NULL;
    cJSON *o = cJSON_CreateObject();
    return finished(o, put(o, "whole", signed_integer(c.whole, true)) &&
                           put(o, "fraction", integer(c.fraction, false, true)) &&
                           put(o, "denominator", integer(c.denominator, false, true)));
}

static cJSON *mapping_result(const clock_mapping *m)
{
    cJSON *o = cJSON_CreateObject();
    return finished(
        o, put(o, "reference_device_id", cJSON_CreateString(m->reference_device_id)) &&
               put(o, "reference_boot_id", cJSON_CreateString(m->reference_boot_id)) &&
               put(o, "scale", coefficient_result(m->scale)) &&
               put(o, "offset_us", coefficient_result(m->offset_us)) &&
               put(o, "uncertainty_us", integer(m->uncertainty_us, false, false)) &&
               put(o, "pulse_index", integer(m->pulse_index, false, false)) &&
               put(o, "update_local_us", signed_integer(m->update_local_us, false)) &&
               put(o, "valid_until_us", signed_integer(m->valid_until_local_us, false)) &&
               put(o, "bounds_evidence_sha256", hex_text(m->bounds_evidence_sha256, 32, false)));
}

static cJSON *edges(const clock_command_page *page)
{
    cJSON *a = cJSON_CreateArray();
    if (!a)
        return NULL;
    for (size_t i = 0; i < page->count; ++i) {
        cJSON *v = edge(page->edges[i]);
        if (!v || !cJSON_AddItemToArray(a, v)) {
            cJSON_Delete(v);
            cJSON_Delete(a);
            return NULL;
        }
    }
    return a;
}

static cJSON *page_result(const clock_command_page *p)
{
    static const char *const methods[] = {NULL, "fixture", "isr_timestamp", "hardware_latch"};
    if ((size_t)p->method >= LEN(methods) || !methods[p->method] ||
        p->count > CLOCK_COMMAND_PAGE_MAX)
        return NULL;
    cJSON *o = cJSON_CreateObject();
    return finished(o, put(o, "first_retained", integer(p->first_retained, false, false)) &&
                           put(o, "first_index", integer(p->first_index, false, false)) &&
                           put(o, "next_index", integer(p->next_index, false, false)) &&
                           put(o, "capture_method", cJSON_CreateString(methods[p->method])) &&
                           put(o, "edges", edges(p)));
}

static cJSON *activation_result(const clock_control_report *r, const clock_mapping *m,
                                uint32_t previous_pulse)
{
    const clock_mapping_activation *a = &r->mapping_activation;
    if (r->state != CLOCK_MAPPED || !r->input_bound || r->cleanup_pending ||
        a->pulse_index != m->pulse_index || a->previous_pulse_index != previous_pulse ||
        a->effective_local_us < m->update_local_us ||
        a->effective_local_us > m->valid_until_local_us)
        return NULL;
    cJSON *o = cJSON_CreateObject();
    return finished(
        o, put(o, "version", integer(ACTIVATION_RECEIPT_VERSION, false, false)) &&
               put(o, "activated_local_us", signed_integer(a->effective_local_us, false)) &&
               put(o, "pulse_index", integer(a->pulse_index, false, false)) &&
               put(o, "previous_pulse_index",
                   previous_pulse == UINT32_MAX ? cJSON_CreateNull()
                                                : integer(previous_pulse, false, false)));
}

static cJSON *result(clock_command_kind kind, const clock_command_reply *reply)
{
    cJSON *o = cJSON_CreateObject();
    // Main v2 retains mutation replies in a 1024-byte cache. Detailed evidence is read separately.
    bool detailed =
        kind == CLOCK_CMD_ARM_RECEIPT || kind == CLOCK_CMD_LOOKUP || kind == CLOCK_CMD_PAGE;
    bool ok = (detailed ? put(o, "epoch", clock_wire_epoch(&reply->scope))
                        : put(o, "calibration_id",
                              hex_text(reply->scope.calibration_id.bytes, 16, true))) &&
              put(o, "report", report(&reply->report));
    if (ok && kind == CLOCK_CMD_ARM_RECEIPT) {
        ok = put(o, "count", integer(reply->result.armed.count, false, false)) &&
             put(o, "interval_us", integer(reply->result.armed.interval_us, false, false));
    } else if (ok && kind == CLOCK_CMD_LOOKUP) {
        ok = put(o, "mapping", mapping_result(&reply->result.mapping));
    } else if (ok && kind == CLOCK_CMD_PAGE) {
        ok = put(o, "page", page_result(&reply->result.page));
    }
    return finished(o, ok);
}

clock_wire_outcome clock_command_wire(clock_control *c, const clock_wire_authority *auth,
                                      const cJSON *env, clock_wire_publish publish, void *user)
{
    clock_wire_outcome outcome = {.status = CLOCK_COMMAND_BAD_ARGUMENT};
    if (!publish) {
        outcome.output_failed = true;
        return outcome;
    }
    clock_command cmd = {0};
    clock_mapping m = {0};
    bool activation_requested = false;
    outcome.status = decode(env, auth, c, &cmd, &m, &activation_requested);
    cJSON *body = NULL;
    if (outcome.status == CLOCK_COMMAND_OK) {
        clock_command_reply reply;
        uint32_t previous_pulse = c->state == CLOCK_MAPPED ? c->mapping.pulse_index : UINT32_MAX;
        outcome.dispatched = true;
        outcome.status = clock_commands_execute(c, auth->lease_owner, &cmd, &reply);
        if (outcome.status == CLOCK_COMMAND_OK) {
            if (reply.attributed && same_scope(&reply.scope, auth->prepared))
                body = result(cmd.kind, &reply);
            if (body && activation_requested)
                body = finished(body, put(body, "activation",
                                           activation_result(&reply.report, &m, previous_pulse)));
            if (!body) {
                outcome.output_failed = true;
                return outcome;
            }
            // Encoding can span an interrupt or deadline. Check a new activation by lookup,
            // without repeating the install or changing the already serialized tick.
            if (activation_requested) {
                clock_command lookup = {.kind = CLOCK_CMD_LOOKUP,
                                        .calibration_id = cmd.calibration_id};
                outcome.status = clock_commands_execute(c, auth->lease_owner, &lookup, &reply);
            } else if (cmd.kind == CLOCK_CMD_ARM_RECEIPT || cmd.kind == CLOCK_CMD_LOOKUP) {
                outcome.status = clock_commands_execute(c, auth->lease_owner, &cmd, &reply);
            }
            if (outcome.status == CLOCK_COMMAND_OK && !same_scope(&reply.scope, auth->prepared))
                outcome.status = CLOCK_COMMAND_WRONG_CAPTURE;
            if (outcome.status == CLOCK_COMMAND_OK &&
                (memcmp(auth->lease_owner, &reply.scope.owner_id, sizeof(reply.scope.owner_id)) ||
                 !c->port.owned(c->port.context, &reply.scope))) {
                clock_control_tick(c);
                outcome.status = CLOCK_COMMAND_NOT_OWNER;
            }
            if (outcome.status != CLOCK_COMMAND_OK) {
                cJSON_Delete(body);
                body = NULL;
            }
        }
    }
    outcome.output_failed = !publish(user, outcome.status, body);
    cJSON_Delete(body);
    return outcome;
}
