"""TIME-02 candidate wire projection with the native main frame parser, reply and queue."""

import ctypes
import json
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

import pytest
from test_node_control_native import NativeNode
from test_node_control_native import native_library as native_library

from lora_testbed.v2 import Reply

ROOT = Path(__file__).resolve().parents[2]
A = "esp-fffffffffff1"
B = "esp-fffffffffff2"
BOOT_A = f"{A}:4294967295"
BOOT_B = f"{B}:4294967295"
OWNER = str(UUID(bytes=bytes([0x11]) * 16))
RUN = str(UUID(bytes=bytes([0x22]) * 16))
CAL = str(UUID(bytes=bytes([0x33]) * 16))
ARM = {"count": 32, "interval_us": 100_000}
BASE = 5_000_000_000
SAFE = 2**53 - 1

HARNESS = r"""
#include "control/node_control.c"
#include "protocol/clock_command_wire.h"
#define API __attribute__((visibility("default")))
static node_control node;
static clock_control ctrl, second;
static clock_control_scope peer_scope;
static clock_control_scope scope;
static clock_identifier lease;
static clock_arm_receipt peer;
static clock_capture *input;
static const cJSON *current;
static int mode, starts, nsource, output_limit, late_alloc;
static int64_t local;
static bool lease_live, fail_fence;
static long live, until_fail, revoke_on_alloc, invalidate_on_alloc;
static char frame[NODE_RECORD_BYTES+1];
static void *allocate_json(size_t n) {
    if (invalidate_on_alloc > 0 && --invalidate_on_alloc == 0) {
        if (mode==18) local=scope.deadline_local_us+1;
        if (mode==19 && input) clock_capture_record(input,local);
        if (mode==21) scope.config_revision--;
    }
    if (revoke_on_alloc > 0 && --revoke_on_alloc == 0) lease_live=false;
    if (until_fail >= 0 && until_fail-- == 0) return NULL;
    void *p=malloc(n); if (p) ++live; return p;
}
static void free_json(void *p) { if (p) --live; free(p); }
static int64_t ticks(void *unused) { (void)unused; return local; }
static bool owner(void *unused, const clock_control_scope *s) {
    (void)unused;
    return lease_live && !memcmp(&lease,&s->owner_id,sizeof(lease)) &&
           !memcmp(scope.configuration_sha256,s->configuration_sha256,32);

}
static bool start_input(void *unused, clock_capture *c) {
    (void)unused; if(input) abort(); input=c; ++starts; return true;
}
static bool stop_input(void *unused) {
    (void)unused; if(fail_fence) return false; input=NULL; return true;
}
static void lock_input(void *unused) { (void)unused; }
static bool start_source(void *unused, uint32_t n, uint32_t period) {
    (void)unused; (void)n; (void)period; ++nsource; return true;
}
static bool stop_source(void *unused) { (void)unused; return true; }
static bool peer_owned(void *context, const clock_control_scope *s) {
    const clock_control_scope *prepared=context;
    return s->role==CLOCK_ROLE_B && !memcmp(&prepared->owner_id,&s->owner_id,sizeof(s->owner_id));
}
static bool peer_start(void *unused, clock_capture *c) { (void)unused; return c!=NULL; }
static bool peer_stop(void *unused) { (void)unused; return true; }
API void reset_wire(int role) {
    cJSON_Hooks hooks={.malloc_fn=allocate_json,.free_fn=free_json};
    cJSON_InitHooks(&hooks);
    if(live) abort();
    memset(&node,0,sizeof(node));
    scope=(clock_control_scope){.role=role,.config_revision=UINT32_MAX,
      .deadline_local_us=INT64_C(5009000000),.session_id=UINT64_MAX,
      .a={.device_id="esp-fffffffffff1",.boot_id="esp-fffffffffff1:4294967295"},
      .b={.device_id="esp-fffffffffff2",.boot_id="esp-fffffffffff2:4294967295"}};
    memset(scope.owner_id.bytes,0x11,16); memset(scope.run_id.bytes,0x22,16);
    memset(scope.calibration_id.bytes,0x33,16);
    memset(scope.a.capture_id.bytes,0x44,16); memset(scope.b.capture_id.bytes,0x55,16);
    memset(scope.configuration_sha256,0x66,32); lease=scope.owner_id;
    clock_control_init(&ctrl,(clock_control_port){.now_us=ticks,.owned=owner,.start_input=start_input,
      .stop_input=stop_input,.lock_input=lock_input,.unlock_input=lock_input,.start_source=start_source,
      .stop_source=stop_source,.tolerance_us=100,.method=CLOCK_EDGE_FIXTURE});
    mode=starts=nsource=0; local=INT64_C(5000000000); input=NULL; lease_live=true;
    fail_fence=false; frame[0]=0; output_limit=4096;
    late_alloc=-1; until_fail=-1; revoke_on_alloc=-1;
    node.port.now_us=ticks;
    node.port.device_id=role ? scope.b.device_id : scope.a.device_id;
    node.port.boot_id=role ? scope.b.boot_id : scope.a.boot_id;
    // Independently authenticated B receipt from a second, separately armed controller.
    peer_scope=scope; peer_scope.role=CLOCK_ROLE_B; peer_scope.owner_id.bytes[0]++;
    clock_control_init(&second,(clock_control_port){.context=&peer_scope,.now_us=ticks,.owned=peer_owned,
        .start_input=peer_start,.stop_input=peer_stop,.lock_input=lock_input,.unlock_input=lock_input,
        .tolerance_us=100,.method=CLOCK_EDGE_FIXTURE});
    clock_command bcmd={.kind=CLOCK_CMD_ARM,.calibration_id=peer_scope.calibration_id,
        .args.arm={.scope=&peer_scope,.count=32,.interval_us=100000}};
    clock_command_reply reply;
    if(clock_commands_execute(&second,&peer_scope.owner_id,&bcmd,&reply)!=CLOCK_COMMAND_OK) abort();
    bcmd.kind=CLOCK_CMD_ARM_RECEIPT;
    if(clock_commands_execute(&second,&peer_scope.owner_id,&bcmd,&reply)!=CLOCK_COMMAND_OK) abort();
    peer=reply.result.armed;
}
API void configure_dispatch(uint32_t revision, uint64_t session) {
    scope.config_revision=revision; scope.session_id=session;
    peer_scope.config_revision=revision; peer_scope.session_id=session;
    // Re-arm the fixture receiver in the selected paired epoch.
    clock_control_port port=second.port;
    if (!clock_control_unlink(&second)) abort();
    clock_control_init(&second,port);
    if (!clock_control_arm(&second,&peer_scope,32,100000)) abort();
}
API void configure_clock_digest(const uint8_t digest[32]) {
    memcpy(scope.configuration_sha256, digest, 32);
}
API void *dispatch_control(void) { return &ctrl; }
API void *dispatch_scope(void) { return &scope; }
API bool dispatch_peer(void *unused,const clock_control_scope *caller,clock_arm_receipt *out) {
    (void)unused;
    if (mode==20 || caller->session_id != peer_scope.session_id) return false;
    return clock_control_armed(&second,&peer_scope,out);
}
API unsigned port_flags(void) {
    return ctrl.input_bound + 2*ctrl.source_bound + 4*ctrl.cleanup_pending + 8*ctrl.owner_retired;
}
API void fence_failure(int fail) { fail_fence=fail!=0; }
API int archived_edge(void) {
    clock_control_sample sample;
    return clock_control_archive_next(&ctrl,&sample) ? (int)sample.edge.index : -1;
}
API void pulse_wire(int64_t delta) {
    local+=delta; if(input) clock_capture_record(input,local);
}
API void advance_wire(int64_t delta) { local+=delta; }
API void adjust_wire(int flag) {
    mode=flag;
    if (flag==1) scope.config_revision--;
    if (flag==2) scope.b.capture_id.bytes[0]++;
    if (flag==3) scope.session_id--;
    if (flag==4) lease.bytes[0]++;
    if (flag==5) lease_live=false;
    if (flag==6) peer.scope.a.capture_id.bytes[0]++;
    if (flag==7) peer.count=0;
    if (flag==8) scope.a.boot_id[17]='3';
    if (flag==9) scope.configuration_sha256[31]++;
    if (flag==10) local=scope.deadline_local_us+1;
    if (flag==14) scope.deadline_local_us++;
    if (flag==15) scope.deadline_local_us=INT64_MAX;
    if (flag==16) scope.role=CLOCK_ROLE_A;
    if (flag==17) scope.session_id=0;
    if (flag==22) scope.b.boot_id[17]='3';
    if (flag==23) scope.run_id.bytes[0]++;
    if (flag==24) scope.owner_id.bytes[0]++;
    if (flag==25) scope.role=CLOCK_ROLE_B;
    if (flag==26) {
        scope.calibration_id.bytes[0]++;
        scope.a.capture_id.bytes[0]++;
        scope.b.capture_id.bytes[0]++;
    }
    if (flag==20 && !clock_control_stop(&second,&peer_scope)) abort();
}
API void output_bounds(int capacity, int fail_alloc) {
    output_limit=capacity; late_alloc=fail_alloc;
}
API int start_count(void) {return starts;}
API int source_count(void) {return nsource;}
API long live_count(void) {return live;}
API const char *wire_frame(void) {return frame;}

static bool publish(void *unused, clock_command_status st, const cJSON *result) {
    (void)unused;
    const char *name=text(current,"name");
    bool mutation=clock_wire_classify(name)==CLOCK_WIRE_MUTATION;
    cJSON *copy=result ? cJSON_Duplicate(result,true) : NULL;
    if (result && !copy) return false;
    clock_wire_error reason=clock_wire_error_for(st);
    cJSON *reply=command_reply(&node,current,UINT32_MAX,copy,reason.code,reason.message,
        reason.field);
    if (!encode(&node,reply) || (mutation && strlen(node.encoded)>=sizeof(node.cache[0].reply)) ||
        strlen(node.encoded)+1>(size_t)output_limit) return false;
    node.replies.count=0; node.replies.head=0; node.replies.capacity=1;
    if (!enqueue(&node.replies,node.encoded)) return false;
    record *r=&node.replies.slots[0];
    memcpy(frame,r->bytes,r->length); frame[r->length]=0; return true;
}
API int call_wire(const char *line, size_t length) {
    frame[0]=0; node.oom=false;
    cJSON *tree=strict_json_object(line,length);
    if(!tree || envelope_error(tree) || item(tree,"v")->valuedouble!=2) {
        cJSON_Delete(tree); return -1;
    }
    current=tree;
    clock_arm_receipt fresh;
    bool b_armed=clock_control_armed(&second,&peer_scope,&fresh);
    if (b_armed && mode!=6 && mode!=7) peer=fresh;
    clock_wire_authority authority={.lease_owner=&lease,.prepared=&scope,
        .peer_receipt=(!b_armed || mode==11) ? NULL : &peer};
    until_fail=late_alloc; revoke_on_alloc=mode==13 ? 3 : -1;
    invalidate_on_alloc=(mode==18 || mode==19 || mode==21) ? 3 : -1;
    clock_control *target= mode==12 ? NULL : &ctrl;
    clock_wire_outcome outcome=clock_command_wire(target,&authority,tree,publish,NULL);
    until_fail=-1; current=NULL; cJSON_Delete(tree);
    return outcome.status + 32*outcome.dispatched + 64*outcome.output_failed;
}
"""


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    main = ROOT / "firmware/lora_node/main"
    cjson = main.parent / "managed_components/espressif__cjson/cJSON"
    compiler = shutil.which("clang") or shutil.which("cc")
    assert compiler and (cjson / "cJSON.c").is_file(), "Require compiler and locked cJSON"
    output = tmp_path_factory.mktemp("clock-wire") / "wire.so"
    linker_gc = "-Wl,-dead_strip" if sys.platform == "darwin" else "-Wl,--gc-sections"
    toolchain = ["xcrun", "--sdk", "macosx", "clang"] if sys.platform == "darwin" else [compiler]
    subprocess.run(
        [
            *toolchain,
            "-std=c11",
            "-O2",
            "-fPIC",
            "-shared",
            "-fvisibility=hidden",
            "-ffunction-sections",
            "-fdata-sections",
            linker_gc,
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DCJSON_NESTING_LIMIT=8",
            "-I",
            main,
            "-I",
            cjson,
            "-I",
            main / "radio/vendor/sx126x",
            "-I",
            main.parent / "components/loralab_codec2",
            main / "protocol/strict_json.c",
            main / "protocol/clock_command_wire.c",
            main / "timing/clock_capture.c",
            main / "timing/clock_control.c",
            main / "timing/clock_commands.c",
            cjson / "cJSON.c",
            "-x",
            "c",
            "-",
            "-lm",
            "-o",
            output,
        ],
        input=HARNESS,
        text=True,
        check=True,
        timeout=30,
    )
    lib = ctypes.CDLL(str(output))
    lib.configure_dispatch.argtypes = [ctypes.c_uint32, ctypes.c_uint64]
    lib.configure_clock_digest.argtypes = [ctypes.c_char_p]
    lib.configure_clock_digest.restype = None
    lib.dispatch_control.restype = ctypes.c_void_p
    lib.dispatch_scope.restype = ctypes.c_void_p
    lib.wire_frame.restype = ctypes.c_char_p
    lib.call_wire.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
    lib.pulse_wire.argtypes = [ctypes.c_int64]
    lib.advance_wire.argtypes = [ctypes.c_int64]
    lib.live_count.restype = ctypes.c_long
    return lib


def envelope(name, args=None, role="B", **changes):
    return {
        "v": 2,
        "kind": "command",
        "command_id": "abababab-abab-abab-abab-abababababab",
        "client_id": OWNER,
        "command_seq": 2**32 - 1,
        "target_boot_id": BOOT_A if role == "A" else BOOT_B,
        "run_id": RUN,
        "name": f"clock.{name}",
        "args": {"calibration_id": CAL, **(args or {})},
        **changes,
    }


def call(lib, command):
    if not isinstance(command, str):
        command = json.dumps(command, separators=(",", ":"))
    wire = command.encode()
    outcome = lib.call_wire(wire, len(wire))
    raw = lib.wire_frame()
    assert not lib.live_count()
    if raw:
        assert raw.endswith(b"\n") and len(raw) <= 4096 and OWNER.encode() not in raw
        Reply.model_validate_json(raw)
        frame = json.loads(raw)
        assert frame["ok"] == (outcome % 32 == 0)
        assert (frame["result"] is None) == (outcome % 32 != 0)
    else:
        frame = None
    return outcome, frame


def success(lib, command):
    outcome, frame = call(lib, command)
    assert outcome == 32 and frame is not None
    return frame["result"]


def capture(lib, *, continuous=False):
    lib.reset_wire(1)
    success(lib, envelope("arm", {**ARM, "count": 0} if continuous else ARM))
    for _ in range(32):
        lib.pulse_wire(100_000)
    for start in range(0, 32, 8):
        result = success(lib, envelope("page", {"first_index": start, "limit": 8}))
        assert result["page"]["edges"] == [
            {"pulse_index": i, "capture_us": BASE + (i + 1) * 100_000}
            for i in range(start, start + 8)
        ]
        assert result["page"]["capture_method"] == "fixture"
    return mapping_args()


def mapping_args(pulse_index=31):
    update = BASE + (pulse_index + 1) * ARM["interval_us"]
    return {
        "reference_device_id": A,
        "reference_boot_id": BOOT_A,
        "scale": {"whole": 1, "fraction": 1, "denominator": str(2**64 - 1)},
        "offset_us": {
            "whole": str(-(2**63)),
            "fraction": str(2**64 - 2),
            "denominator": str(2**64 - 1),
        },
        "uncertainty_us": 1000,
        "pulse_index": pulse_index,
        "update_local_us": update,
        "valid_until_us": update + 2_000_000,
        "bounds_evidence_sha256": "ff" * 32,
    }


def test_all_seven_commands_real_frame_and_exact_values(library):
    lib = library
    for role in ("A", "B"):
        lib.reset_wire(int(role == "B"))
        result = success(lib, envelope("arm", ARM, role))
        assert result["report"]["state"] == "armed" and len(lib.wire_frame()) <= 1024
        receipt = success(lib, envelope("receipt", role=role))
        assert receipt["epoch"]["role"] == role
        assert receipt["epoch"]["configuration_sha256"] == "66" * 32
        assert receipt["epoch"]["session_id"] == "ffffffffffffffff"
        assert receipt["count"] == 32 and receipt["interval_us"] == 100_000
        if role == "A":
            assert success(lib, envelope("emit", ARM, role))["report"]["source_bound"]
            assert lib.source_count() == 1
        result = success(lib, envelope("stop", role=role))
        assert not result["report"]["cleanup_pending"] and len(lib.wire_frame()) <= 1024
    args = capture(lib)
    result = success(lib, envelope("install", args))
    assert result["report"]["state"] == "mapped"
    assert set(result) == {"calibration_id", "report"}
    saved = success(lib, envelope("lookup"))
    assert saved["mapping"] == args and saved["epoch"]["b"]["boot_id"] == BOOT_B
    lib.adjust_wire(10)
    status, frame = call(lib, envelope("lookup"))
    assert status == 32 + 6 and frame["result"] is None
    assert (
        success(lib, envelope("page", {"first_index": 24, "limit": 8}))["report"]["state"]
        == "expired"
    )


@pytest.mark.parametrize("flag", [1, 2, 3, 4, 5, 8, 9, 14, 16])
def test_changed_epoch_or_owner_cannot_read_or_stop_held_capture(library, flag):
    lib = library
    lib.reset_wire(1)
    success(lib, envelope("arm", ARM))
    lib.pulse_wire(100_000)
    success(lib, envelope("page", {"first_index": 0, "limit": 8}))
    lib.adjust_wire(flag)
    for command in (envelope("page", {"first_index": 0, "limit": 8}), envelope("stop")):
        status, frame = call(lib, command)
        assert status in (3, 4) and frame["result"] is None
        assert b"capture_id" not in lib.wire_frame() and b"recorded" not in lib.wire_frame()


@pytest.mark.parametrize("flag", [6, 7, 11])
def test_emit_requires_current_independently_bound_peer(library, flag):
    lib = library
    lib.reset_wire(0)
    success(lib, envelope("arm", ARM, "A"))
    lib.adjust_wire(flag)
    outcome, frame = call(lib, envelope("emit", ARM, "A"))
    assert outcome in (5, 32 + 5) and frame["result"] is None and lib.source_count() == 0


def test_strict_envelope_args_and_frame_bound(library):
    lib = library
    lib.reset_wire(1)
    line = json.dumps(envelope("arm", ARM), separators=(",", ":"))
    for invalid in (
        line + " " * (4096 - len(line)),
        line[:-1],
        line.replace('"count":32', '"count":32,"count":32'),
        line.replace('"count":32', '"count":32.0'),
        line.replace('"count":32', '"count":32e0'),
        line.replace('"count":32', '"count":-0'),
        line.replace('"count":32', '"count":true'),
        line.replace('"count":32', '"count":"32"'),
        line.replace('"count":32', '"count":4294967296'),
        line.replace('"v":2', '"v":3'),
        line + "\x00trailing",
        line.replace('"kind":"command"', '"kind":"reply"'),
        json.dumps(envelope("arm", {**ARM, "scope": {}})),
        json.dumps(envelope("arm", ARM, client_id=CAL)),
        json.dumps(envelope("arm", ARM, target_boot_id=BOOT_A)),
        json.dumps(envelope("arm", ARM, run_id=None)),
        json.dumps(envelope("arm", ARM, run_id=CAL)),
        json.dumps(envelope("arm", {**ARM, "calibration_id": RUN})),
    ):
        status, _ = call(lib, invalid)
        assert status in (-1, 2, 3, 4) and lib.start_count() == 0
    success(lib, line + " " * (4095 - len(line)))
    assert lib.start_count() == 1


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("whole", str(2**63)),
        ("whole", str(-(2**63) - 1)),
        ("whole", str(SAFE)),
        ("whole", float(1)),
        ("whole", SAFE + 1),
        ("whole", "+9223372036854775807"),
        ("whole", "-09223372036854775808"),
        ("whole", " 9223372036854775807"),
        ("whole", "-0"),
        ("whole", False),
        ("denominator", str(2**64)),
        ("denominator", str(-(2**63))),
        ("denominator", "1"),
        ("fraction", -1),
        ("fraction", str(2**64)),
        ("fraction", str(2**64 - 1)),
        ("denominator", 0),
    ],
)
def test_reject_ambiguous_or_out_of_range_rational_without_install(library, field, value):
    args = capture(library)
    args["offset_us"][field] = value
    status, frame = call(library, envelope("install", args))
    assert status == 2 and frame["result"] is None
    assert call(library, envelope("lookup"))[0] == 32 + 5


@pytest.mark.parametrize(
    "scale",
    [
        {"whole": 1, "fraction": 0, "denominator": 2},
        {"whole": 1, "fraction": 2, "denominator": 4},
        {"whole": 1, "fraction": 1, "denominator": 2, "extra": 0},
    ],
)
def test_only_reduced_exact_triplets(library, scale):
    args = capture(library)
    args["scale"] = scale
    assert call(library, envelope("install", args))[0] == 2


def test_malformed_final_field_cannot_invalidate_valid_mapping(library):
    args = capture(library)
    args["scale"] = {"whole": str(2**63 - 1), "fraction": 0, "denominator": 1}
    args["offset_us"] = {"whole": -SAFE, "fraction": 1, "denominator": SAFE}
    success(library, envelope("install", args))
    assert success(library, envelope("lookup"))["mapping"] == args
    for invalid in (
        {"bounds_evidence_sha256": "0" * 63 + "X"},
        {"bounds_evidence_sha256": "ff" * 33},
        {"reference_boot_id": BOOT_B},
        {"valid_until_us": str(BASE + 1_000_000)},
        {"update_local_us": True},
        {"pulse_index": 2**32},
        {"owner_id": OWNER},
    ):
        assert call(library, envelope("install", {**args, **invalid}))[0] == 2
        assert success(library, envelope("lookup"))["mapping"] == args


def test_install_activation_version_is_opt_in_and_strict(library):
    args = {**capture(library), "activation_receipt_version": 1}
    for invalid in (None, True, False, 0, -1, 2, "1", 1.0, [], {}):
        status, frame = call(
            library, envelope("install", {**args, "activation_receipt_version": invalid})
        )
        assert status == 2 and frame["error"]["code"] == "INVALID_ARGUMENT"
    raw = json.dumps(envelope("install", args), separators=(",", ":"))
    for invalid, expected in (("1e0", 2), ('1,"activation_receipt_version":1', -1)):
        status, _ = call(
            library,
            raw.replace(
                '"activation_receipt_version":1', f'"activation_receipt_version":{invalid}'
            ),
        )
        assert status == expected
    assert call(library, envelope("install", {**args, "unknown": 1}))[0] == 2
    assert call(library, envelope("lookup", {"activation_receipt_version": 1}))[0] == 2
    assert call(library, envelope("lookup"))[0] == 32 + 5
    result = success(library, envelope("install", args))
    assert result["activation"]["previous_pulse_index"] is None


@pytest.mark.parametrize("flag, reason", [(13, 3), (18, 6), (19, 7), (21, 4)])
def test_first_activation_ack_is_suppressed_when_mapping_or_scope_is_lost(library, flag, reason):
    args = {**capture(library), "activation_receipt_version": 1}
    library.adjust_wire(flag)
    outcome, frame = call(library, envelope("install", args))
    assert outcome == 32 + reason and frame["result"] is None


def test_delivery_failure_reports_dispatched_and_hides_previous_owner(library):
    lib = library
    # Exercise output creation, envelope creation, and the actual native enqueue boundary.
    failures = 0
    for fail_after in range(160):
        lib.reset_wire(1)
        lib.output_bounds(4096, fail_after)
        outcome, frame = call(lib, envelope("arm", ARM))
        assert lib.start_count() == 1
        if outcome == 32:
            assert frame["result"]["report"]["input_bound"]
            break
        assert outcome == 32 + 64 and frame is None
        failures += 1
    assert 20 < failures < 160
    lib.reset_wire(0)
    success(lib, envelope("arm", ARM, "A"))
    lib.output_bounds(16, -1)
    assert call(lib, envelope("emit", ARM, "A")) == (32 + 64, None)
    assert lib.source_count() == 1
    lib.output_bounds(4096, -1)
    assert call(lib, envelope("emit", ARM, "A"))[0] == 32 + 5
    assert lib.source_count() == 1
    lib.adjust_wire(13)
    # Revocation during result construction must suppress the entire old epoch at publication.
    status, frame = call(lib, envelope("page", {"first_index": 0, "limit": 8}, "A"))
    assert status == 32 + 3 and frame["result"] is None


def test_unsupported_and_invalid_scope_do_not_arm(library):
    lib = library
    lib.reset_wire(1)
    lib.adjust_wire(12)
    assert call(lib, envelope("arm", ARM))[0] == 1
    lib.adjust_wire(15)
    assert call(lib, envelope("arm", ARM))[0] == 2 and not lib.start_count()
    lib.reset_wire(1)
    lib.adjust_wire(17)
    success(lib, envelope("arm", ARM))
    assert success(lib, envelope("receipt"))["epoch"]["session_id"] is None


def test_page_preserves_rejected_edge_and_terminal_reason(library):
    lib = library
    lib.reset_wire(1)
    success(lib, envelope("arm", ARM))
    lib.pulse_wire(100_000)
    lib.pulse_wire(300_000)
    result = success(lib, envelope("page", {"first_index": 0, "limit": 8}))
    assert result["report"]["state"] == "input_invalid"
    assert result["report"]["capture_state"] == "bad_interval"
    assert result["report"]["rejected_edge"] == {"pulse_index": 1, "capture_us": BASE + 400_000}
    assert result["page"]["edges"] == [{"pulse_index": 0, "capture_us": BASE + 100_000}]
    assert call(lib, envelope("page", {"first_index": 1, "limit": 9}))[0] == 2
    assert call(lib, envelope("page", {"first_index": -1, "limit": 8}))[0] == 2


def test_late_edge_or_expiry_suppresses_stale_receipt_or_mapping(library):
    lib = library
    lib.reset_wire(1)
    success(lib, envelope("arm", ARM))
    lib.adjust_wire(19)
    assert call(lib, envelope("receipt"))[0] == 32 + 5
    args = capture(lib)
    success(lib, envelope("install", args))
    lib.adjust_wire(18)
    assert call(lib, envelope("lookup"))[0] == 32 + 6
    lib.reset_wire(1)
    success(lib, envelope("arm", ARM))
    lib.adjust_wire(21)
    assert call(lib, envelope("page", {"first_index": 0, "limit": 8}))[0] == 32 + 4


def test_frame_bounds_for_every_projected_operation(library):
    sizes = frame_sizes(library)
    assert set(sizes) == {
        "arm",
        "emit",
        "install",
        "install_activation",
        "stop",
        "receipt",
        "page",
        "lookup",
    }
    for entry in sizes.values():
        assert entry["framed_bytes"] <= entry["conservative_bound_bytes"] <= entry["capacity"]


def frame_sizes(lib):
    """Measure real framed replies; conservatively widen every applicable field at once."""
    sizes = {}
    mutations = {"arm", "emit", "install", "stop"}

    def widest(value, field=""):
        if isinstance(value, dict):
            return {k: widest(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [widest(element) for element in value]
        if isinstance(value, bool):
            return False
        if field == "rejected_edge":
            return {"pulse_index": 2**32 - 1, "capture_us": -SAFE}
        if field in {"denominator", "fraction"}:
            return str(2**64 - 1)
        if field == "whole":
            return str(-(2**63))
        if isinstance(value, int):
            return -SAFE  # 17 characters exceeds every safe tick and uint32 index width.
        if field == "state":
            return "mapping_invalid"
        if field == "capture_state":
            return "index_exhausted"
        if field == "capture_method":
            return "hardware_latch"
        return value

    def record(name, args=None, role="B", *, label=None):
        success(lib, envelope(name, args, role))
        frame = lib.wire_frame()
        bound = json.dumps(widest(json.loads(frame)), separators=(",", ":")).encode() + b"\n"
        sizes[label or name] = {
            "framed_bytes": len(frame),
            "conservative_bound_bytes": len(bound),
            "capacity": 1024 if name in mutations else 4096,
        }

    lib.reset_wire(0)
    record("arm", ARM, "A")
    record("receipt", role="A")
    record("emit", ARM, "A")
    record("stop", role="A")
    args = capture(lib, continuous=True)
    record("page", {"first_index": 24, "limit": 8})
    record("install", args)
    record("lookup")
    lib.pulse_wire(ARM["interval_us"])
    success(lib, envelope("page", {"first_index": 32, "limit": 1}))
    record(
        "install", {**mapping_args(32), "activation_receipt_version": 1}, label="install_activation"
    )
    return sizes


def test_overwritten_page_requires_new_capture_and_never_substitutes_edges(library):
    lib = library
    lib.reset_wire(1)
    success(lib, envelope("arm", {**ARM, "count": 0}))
    for first in range(0, 40, 8):
        for _ in range(8):
            lib.pulse_wire(100_000)
        success(lib, envelope("page", {"first_index": first, "limit": 8}))
    status, frame = call(lib, envelope("page", {"first_index": 0, "limit": 8}))
    assert status == 32 + 9 and frame["error"]["code"] == "OFFSET_MISMATCH"
    assert frame["result"] is None and frame["error"]["field"] == "first_index"


def test_lost_receiver_before_emit_requires_fresh_b_receipt(library):
    lib = library
    lib.reset_wire(0)
    success(lib, envelope("arm", ARM, "A"))
    lib.adjust_wire(20)
    status, frame = call(lib, envelope("emit", ARM, "A"))
    assert status == 5 and frame["error"]["code"] == "INVALID_STATE"
    assert lib.source_count() == 0
    assert success(lib, envelope("stop", role="A"))["report"]["input_bound"] is False


def attach(node, port):
    node.lib.node_control_prepare_clock.argtypes = [ctypes.c_void_p] * 5
    node.lib.node_control_prepare_clock.restype = ctypes.c_bool
    node.lib.node_control_unbind_clock.argtypes = [ctypes.c_void_p]
    node.lib.node_control_unbind_clock.restype = ctypes.c_bool
    return node.lib.node_control_prepare_clock(
        node.node, port.dispatch_control(), port.dispatch_scope(), port.dispatch_peer, None
    )


@contextmanager
def dispatch_node(core, port, role, *, session=0, prepare=True, apply_radio=True):
    port.reset_wire(int(role == "B"))
    radio = core.native_radio_create() if session else None
    node = NativeNode(core, boot=2**32 - 1, device=A if role == "A" else B, radio=radio)
    try:
        node.client = OWNER
        node.time = BASE
        assert node.request("control.claim", {"node_role": role})["ok"]
        if session:
            args = {
                "session_id": f"{session:016x}",
                "peer_device_id": B if role == "A" else A,
                "peer_boot_id": BOOT_B if role == "A" else BOOT_A,
                "security": "none",
                "tx_key_hex": None,
                "rx_key_hex": None,
            }
            assert node.request("session.open", args, run_id=RUN)["ok"]
        revision = 0
        if session and apply_radio:
            applied = node.request("config.set", {"radio": {}, "link": {}})
            assert applied["ok"]
            revision = applied["result"]["config_revision"]
            assert revision > 0
        port.configure_dispatch(revision, session)
        if prepare:
            assert attach(node, port)
        yield node
    finally:
        port.fence_failure(0)
        core.native_allocator_fail_after(-1)
        node.close()


def timing(node, name, args=None):
    return node.command(f"clock.{name}", {"calibration_id": CAL, **(args or {})}, run_id=RUN)


def reply(node, command):
    record = node.send(command)
    return next(r for r in record if r["kind"] == "reply")


def queue(node, command):
    node.feed(json.dumps(command, separators=(",", ":")).encode() + b"\n")


@pytest.mark.parametrize("role", ["A", "B"])
def test_real_node_feed_all_commands_and_metadata(native_library, library, role):
    with dispatch_node(native_library, library, role, session=0x123456789ABCD) as node:
        assert node.request("hello")["result"]["capabilities"]["clock_sync"] is False
        arm = timing(node, "arm", ARM)
        ack = reply(node, arm)
        assert ack["ok"] and reply(node, arm) == ack and library.start_count() == 1
        receipt = reply(node, timing(node, "receipt"))["result"]
        assert receipt["epoch"]["role"] == role
        assert receipt["epoch"]["session_id"] == "000123456789abcd"
        if role == "A":
            emit = timing(node, "emit", ARM)
            outcome = reply(node, emit)
            assert outcome["result"]["report"]["source_bound"]
            assert reply(node, emit) == outcome and library.source_count() == 1
        for _ in range(32):
            library.pulse_wire(100_000)
            node.tick(100_000)
            node.drain()
        for first in range(0, 32, 8):
            result = reply(node, timing(node, "page", {"first_index": first, "limit": 8}))["result"]
            assert result["page"]["edges"] == [
                {"pulse_index": i, "capture_us": BASE + (i + 1) * 100_000}
                for i in range(first, first + 8)
            ]
        mapped = {
            "reference_device_id": A,
            "reference_boot_id": BOOT_A,
            "scale": {"whole": 1, "fraction": 1, "denominator": str(2**64 - 1)},
            "offset_us": {"whole": -2, "fraction": 1, "denominator": 3},
            "uncertainty_us": 75,
            "pulse_index": 31,
            "update_local_us": BASE + 3_200_000,
            "valid_until_us": BASE + 4_700_000,
            "bounds_evidence_sha256": "ab" * 32,
        }
        assert reply(node, timing(node, "install", mapped))["ok"]
        assert reply(node, timing(node, "lookup"))["result"]["mapping"] == mapped
        assert reply(node, timing(node, "stop"))["result"]["report"]["input_bound"] is False
        assert library.port_flags() == 0


def raw_reply(node, command):
    queue(node, command)
    output = ctypes.create_string_buffer(4096)
    found = []
    while length := node.lib.node_control_output(node.node, output, len(output)):
        raw = output.raw[:length]
        if json.loads(raw).get("command_id") == command["command_id"]:
            Reply.model_validate_json(raw)
            found.append(raw)
    assert len(found) == 1
    return found[0]


@pytest.mark.parametrize("role", ["A", "B"])
def test_install_activation_cached_exactly_across_replacement(native_library, library, role):
    with dispatch_node(native_library, library, role) as node:
        assert reply(node, timing(node, "arm", {**ARM, "count": 0}))["ok"]
        for first in range(0, 32, 8):
            for _ in range(8):
                library.pulse_wire(ARM["interval_us"])
                node.tick(ARM["interval_us"])
                node.drain()
            page = timing(node, "page", {"first_index": first, "limit": 8})
            assert reply(node, page)["ok"]

        def install(index, previous):
            mapping = mapping_args(index)
            library.advance_wire(173)
            node.tick(241)
            command = timing(node, "install", {**mapping, "activation_receipt_version": 1})
            raw = raw_reply(node, command)
            ack = json.loads(raw)
            assert ack["ok"] and raw.endswith(b"\n") and len(raw) <= 1024
            result = ack["result"]
            assert set(result) == {"calibration_id", "report", "activation"}
            assert result["activation"] == {
                "version": 1,
                "activated_local_us": mapping["update_local_us"] + 173,
                "pulse_index": index,
                "previous_pulse_index": previous,
            }
            assert ack["uptime_us"] == mapping["update_local_us"] + 241
            return command, raw

        first, original_wire = install(31, None)
        library.pulse_wire(ARM["interval_us"] - 173)
        node.tick(ARM["interval_us"] - 241)
        assert reply(node, timing(node, "page", {"first_index": 32, "limit": 1}))["ok"]
        install(32, 31)

        assert raw_reply(node, first) == original_wire
        conflict = {**first, "args": {**first["args"], "activation_receipt_version": 2}}
        assert reply(node, conflict)["error"]["code"] == "COMMAND_CONFLICT"
        assert reply(node, timing(node, "lookup"))["result"]["mapping"] == mapping_args(32)

        assert node.request("control.release")["ok"]
        assert reply(node, first)["error"]["code"] == "NOT_OWNER"
        assert not library.port_flags() & 3


def test_pending_receipt_and_replay_do_not_cross_owner_or_scope(native_library, library):
    with dispatch_node(native_library, library, "A") as node:
        arm = timing(node, "arm", ARM)
        assert reply(node, arm)["ok"]
        receipt = timing(node, "receipt")
        queue(node, receipt)
        library.pulse_wire(100_000)
        assert receipt["command_id"] not in {r.get("command_id") for r in node.drain()}
        page = timing(node, "page", {"first_index": 0, "limit": 8})
        queue(node, page)
        queue(node, arm)  # Cached mutation must carry the same output ownership guard.
        release = node.command("control.release")
        queue(node, release)
        records = node.drain()
        assert [r["command_id"] for r in records if r["kind"] == "reply"] == [release["command_id"]]
        node.client = str(UUID(bytes=b"\x77" * 16))
        assert node.request("control.claim", {"node_role": "A"})["ok"]
        assert reply(node, arm)["error"]["code"] == "NOT_OWNER"
        assert not library.port_flags() & 3


def test_rf_configuration_and_prepared_scope_are_independent_of_request_args(
    native_library, library
):
    with dispatch_node(native_library, library, "A", session=34, prepare=False) as node:
        for rev, session in [(1, 35), (0, 34), (2, 34), (1, 0)]:
            library.configure_dispatch(rev, session)
            assert not attach(node, library)
        library.configure_dispatch(1, 34)
        assert attach(node, library)
        arm = timing(node, "arm", ARM)
        assert reply(node, {**arm, "run_id": CAL})["error"]["code"] == "UNKNOWN_RUN"
        assert (
            reply(node, timing(node, "arm", {**ARM, "owner_id": OWNER}))["error"]["code"]
            == "INVALID_ARGUMENT"
        )
        assert library.start_count() == 0
        assert reply(node, timing(node, "arm", ARM))["ok"]
        assert node.request("config.set", {"radio": {}, "link": {}})["ok"]
        assert reply(node, arm)["ok"] is False
        assert not library.port_flags() & 3


def test_indeterminate_mutation_fences_source_once_and_replays_error(native_library, library):
    counts = dispatch_allocation_failures(native_library, library)
    assert counts["pre_action"] and counts["post_action"] and counts["accepted"] == 1
    with dispatch_node(native_library, library, "A") as node:
        assert reply(node, timing(node, "arm", ARM))["ok"]
        emit = timing(node, "emit", ARM)
        library.fence_failure(1)
        native_library.native_allocator_fail_after(counts["first_post_action"])
        queue(node, emit)
        native_library.native_allocator_fail_after(-1)
        received = [r for r in node.drain() if r["kind"] == "reply"]
        assert len(received) == 1 and received[0]["error"]["code"] == "IO_ERROR"
        assert library.port_flags() & 4
        assert reply(node, emit) == received[0] and library.source_count() == 1
        library.fence_failure(0)
        node.tick()
        assert not library.port_flags() & 7


def dispatch_allocation_failures(native_library, library):
    before_acceptance = late_failure = succeeded = 0
    first_late_failure = None
    for position in range(240):
        with dispatch_node(native_library, library, "A") as node:
            assert reply(node, timing(node, "arm", ARM))["ok"]
            emit = timing(node, "emit", ARM)
            native_library.native_allocator_fail_after(position)
            queue(node, emit)
            native_library.native_allocator_fail_after(-1)
            records = [r for r in node.drain() if r["kind"] == "reply"]
            if not library.source_count():
                before_acceptance += 1
                continue
            assert library.source_count() == 1
            if records and records[0]["ok"]:
                succeeded += 1
                break
            assert len(records) == 1 and records[0]["error"]["code"] == "IO_ERROR"
            assert not library.port_flags() & 3
            assert reply(node, emit) == records[0] and library.source_count() == 1
            if first_late_failure is None:
                first_late_failure = position
            late_failure += 1
    return {
        "pre_action": before_acceptance,
        "post_action": late_failure,
        "accepted": succeeded,
        "first_post_action": first_late_failure,
    }


def test_release_retries_port_fence_before_new_injection(native_library, library):
    with dispatch_node(native_library, library, "A") as node:
        assert reply(node, timing(node, "arm", ARM))["ok"]
        library.fence_failure(1)
        release = node.request("control.release")
        assert release["error"]["code"] == "IO_ERROR" and library.port_flags() & 4
        other = str(UUID(bytes=b"\x77" * 16))
        assert (
            node.request("control.claim", {"node_role": "A"}, client=other)["error"]["code"]
            == "BUSY"
        )
        assert not attach(node, library)
        library.fence_failure(0)
        node.tick()
        assert not library.port_flags() & 7
        assert node.request("control.release")["ok"]
        assert node.request("control.claim", {"node_role": "A"}, client=other)["ok"]


@pytest.mark.parametrize("flag", [8, 22, 23, 24, 25])
def test_prepared_run_both_boots_lease_role_match_current_open_session(
    native_library, library, flag
):
    with dispatch_node(native_library, library, "A", session=0x34, prepare=False) as node:
        library.adjust_wire(flag)
        assert not attach(node, library)
        assert library.start_count() == 0


@pytest.mark.parametrize("loss", ["digest", "lease", "disconnect", "session_close", "role"])
def test_unread_and_cached_frames_are_fenced_on_each_context_loss(native_library, library, loss):
    with dispatch_node(
        native_library, library, "A", session=0x42 if loss == "session_close" else 0
    ) as node:
        arm = timing(node, "arm", ARM)
        assert reply(node, arm)["ok"]
        page = timing(node, "page", {"first_index": 0, "limit": 8})
        queue(node, page)
        if loss == "digest":
            library.adjust_wire(9)
        elif loss == "lease":
            node.time += 5_000_000  # Deliberately no supervisor tick before dequeuing.
        elif loss == "disconnect":
            node.lib.node_control_link(node.node, False)
            node.lib.node_control_link(node.node, True)
        elif loss == "session_close":
            queue(node, node.command("session.close", run_id=RUN))
        else:
            queue(node, node.command("control.claim", {"node_role": "B"}))
        records = node.drain()
        assert page["command_id"] not in {r.get("command_id") for r in records}
        assert not reply(node, arm)["ok"]
        assert library.start_count() == 1 and not library.port_flags() & 3


def test_full_reply_queue_defers_start_and_missing_receiver_never_actuates(native_library, library):
    with dispatch_node(native_library, library, "A") as node:
        assert reply(node, timing(node, "arm", ARM))["ok"]
        for _ in range(4):
            queue(node, node.command("status.get"))
        emit = timing(node, "emit", ARM)
        queue(node, emit)
        assert library.source_count() == 0
        assert len([r for r in node.drain() if r["kind"] == "reply"]) == 4
        library.adjust_wire(20)
        assert reply(node, emit)["error"]["code"] == "INVALID_STATE"
        assert library.source_count() == 0
        assert reply(node, emit)["error"]["code"] == "INVALID_STATE"


def test_reused_controller_reports_pending_history_without_offering_old_edges(
    native_library, library
):
    with dispatch_node(native_library, library, "A") as node:
        assert reply(node, timing(node, "arm", ARM))["ok"]
        library.pulse_wire(100_000)
        assert node.lib.node_control_unbind_clock(node.node)
        library.adjust_wire(26)
        assert attach(node, library)
        new_cal = str(UUID(bytes=b"\x34" + b"\x33" * 15))
        prior = reply(node, timing(node, "page", {"first_index": 0, "limit": 8}))
        assert prior["result"] is None and prior["error"]["code"] == "CLOCK_INVALID"
        requested = timing(node, "arm", {**ARM, "calibration_id": new_cal})
        rejection = reply(node, requested)
        assert not rejection["ok"] and reply(node, requested) == rejection
        assert library.archived_edge() == 0  # External supervisor only, after confirmed fencing.
        assert reply(node, timing(node, "arm", {**ARM, "calibration_id": new_cal}))["ok"]
        page = reply(
            node,
            timing(
                node,
                "page",
                {
                    "calibration_id": new_cal,
                    "first_index": 0,
                    "limit": 8,
                },
            ),
        )
        assert page["result"]["page"]["edges"] == []


def test_rf_bound_capture_requires_actual_applied_modem_settings(native_library, library):
    with dispatch_node(
        native_library, library, "A", session=34, prepare=False, apply_radio=False
    ) as node:
        assert not attach(node, library)
        applied = node.request("config.set", {"radio": {}, "link": {}})
        assert applied["ok"] and applied["result"]["config_revision"] == 1
        library.configure_dispatch(1, 34)
        assert attach(node, library)
        assert reply(node, timing(node, "arm", ARM))["ok"]
