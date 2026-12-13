#pragma once

#include "timing/clock_control.h"

enum { CLOCK_COMMAND_PAGE_MAX = 8 };

typedef enum {
    CLOCK_CMD_ARM,
    CLOCK_CMD_ARM_RECEIPT,
    CLOCK_CMD_EMIT,
    CLOCK_CMD_INSTALL,
    CLOCK_CMD_LOOKUP,
    CLOCK_CMD_PAGE,
    CLOCK_CMD_STOP
} clock_command_kind;

typedef struct {
    clock_command_kind kind;
    clock_identifier calibration_id;
    union {
        struct {
            const clock_control_scope *scope;
            uint32_t count, interval_us;
        } arm;
        const clock_arm_receipt *peer;
        const clock_mapping *mapping;
        struct {
            uint32_t first_index, limit;
        } page;
    } args;
} clock_command;

typedef enum {
    CLOCK_COMMAND_OK,
    CLOCK_COMMAND_UNSUPPORTED,
    CLOCK_COMMAND_BAD_ARGUMENT,
    CLOCK_COMMAND_NOT_OWNER,
    CLOCK_COMMAND_WRONG_CAPTURE,
    CLOCK_COMMAND_NOT_READY,
    CLOCK_COMMAND_EXPIRED,
    CLOCK_COMMAND_INVALID_CAPTURE,
    CLOCK_COMMAND_PLATFORM_ERROR,
    CLOCK_COMMAND_CURSOR_GAP
} clock_command_status;

typedef struct {
    uint32_t first_retained, first_index, next_index, count;
    clock_capture_method method;
    clock_capture_edge edges[CLOCK_COMMAND_PAGE_MAX];
} clock_command_page;

typedef struct {
    // Only an authenticated, still-owned epoch may expose the report or result.
    bool attributed;
    clock_control_scope scope;
    clock_control_report report;
    union {
        clock_arm_receipt armed;
        clock_mapping mapping;
        clock_command_page page;
    } result;
} clock_command_reply;

// Serialized task-side call. The dispatcher supplies the authenticated local lease owner
// independently of the request. Build arm.scope from validated parameters and trusted node
// state. For emit, the coordinator must supply the current, authenticated B arm receipt.
// A NULL control denotes an unsupported target. The reply may be reused across calls.
clock_command_status clock_commands_execute(clock_control *control,
                                            const clock_identifier *authenticated_owner,
                                            const clock_command *command,
                                            clock_command_reply *reply);
