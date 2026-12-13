#pragma once

#include "cJSON.h"
#include "timing/clock_commands.h"

// The serialized main dispatcher has already checked the strict JSON envelope, target,
// command-id replay and current lease. Never build these authorities from command args.
// Resolve the prepared scope and current B arm receipt independently for this request.
typedef struct {
    const clock_identifier *lease_owner;
    const clock_control_scope *prepared;
    const clock_arm_receipt *peer_receipt;
} clock_wire_authority;

// Synchronously encode/enqueue the borrowed result in the dispatcher's ordinary reply envelope.
// Return false on encoding or delivery failure. A failed delivery must not re-execute a command.
typedef bool (*clock_wire_publish)(void *, clock_command_status, const cJSON *result);

typedef struct {
    clock_command_status status;
    bool dispatched, output_failed;
} clock_wire_outcome;

typedef enum { CLOCK_WIRE_UNKNOWN, CLOCK_WIRE_READ, CLOCK_WIRE_MUTATION } clock_wire_access;
clock_wire_access clock_wire_classify(const char *name);

typedef struct {
    const char *code, *message, *field;
} clock_wire_error;
clock_wire_error clock_wire_error_for(clock_command_status);

clock_wire_outcome clock_command_wire(clock_control *, const clock_wire_authority *,
                                      const cJSON *strict_envelope, clock_wire_publish, void *);

// Bootstrap only. The main control dispatcher supplies the current local lease
// owner and checks the parsed epoch against the actual protected RF session.
bool clock_wire_parse_epoch(const cJSON *, const char *owner, clock_control_scope *);
bool clock_wire_parse_peer(const cJSON *, const char *peer_owner, const clock_control_scope *,
                           clock_arm_receipt *);
cJSON *clock_wire_epoch(const clock_control_scope *);
