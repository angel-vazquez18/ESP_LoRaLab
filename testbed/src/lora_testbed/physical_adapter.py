"""One physical request/cleanup policy bound to a particular USB connection.

NodeSession still owns typed wire validation, serialization, keys and port I/O.
This adapter never connects, claims, resumes or substitutes a different node.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class RetainedRadioIdle:
    """Expected idle state under one original, still-addressable RF child."""

    run_id: str
    config_revision: int
    security_ready: bool

    def __post_init__(self):
        if (
            not isinstance(self.run_id, str)
            or not self.run_id
            or type(self.config_revision) is not int
            or not 1 <= self.config_revision <= 2**32 - 1
            or type(self.security_ready) is not bool
        ):
            raise ValueError("Malformed retained RF idle scope")

    def check(self, node, binding, status):
        if (
            node.rf_run_id != self.run_id
            or status["node_role"] != binding["role"]
            or status["config_revision"] != self.config_revision
            or status["state"] != "idle"
            or status["run_id"] is not None
            or status["operation_id"] is not None
            or status["security_ready"] is not self.security_ready
        ):
            raise ValueError("Node did not confirm idle under the exact retained RF child")


class PhysicalAdapter:
    def __init__(self, nodes):
        self.nodes = nodes

    def bind(self, role):
        node = self.nodes[role]
        if not node.connected or node.identity is None or node.connection_id is None:
            raise ValueError(f"Node {role} needs a fresh physical connection")
        return {
            "role": role,
            "device_id": node.identity.device_id,
            "boot_id": node.identity.boot_id,
            "connection_id": node.connection_id,
        }

    def current(self, binding):
        node = self.nodes[binding["role"]]
        if (
            not node.connected
            or node.identity is None
            or node.connection_id != binding["connection_id"]
            or (node.identity.device_id, node.identity.boot_id)
            != (binding["device_id"], binding["boot_id"])
        ):
            raise ValueError(
                f"Node {binding['role']} connection/device/boot changed; reconnect and start fresh"
            )
        return node

    async def request(self, binding, name, args=None, **options):
        node = self.current(binding)
        result = await node.request(name, args, **options)
        self.current(binding)  # A reply cannot authorize work across a reconnect.
        return result

    async def cleanup(
        self, binding, *, run_id=None, operation_id=None, local_work=False, on_record=None,
        retained_radio_idle=None,
    ):
        if retained_radio_idle is not None and (
            not isinstance(retained_radio_idle, RetainedRadioIdle) or not local_work or run_id
        ):
            raise ValueError("Retained RF idle cleanup applies only to scoped local work")
        result = {"confirmed": False, "error": None, "errors": [], "steps": []}

        def trace(value):
            if on_record:
                try:
                    on_record(value)
                except (OSError, ValueError) as exc:
                    result["errors"].append({"command": "evidence", "error": str(exc)})

        async def attempt(name, args=None, **kwargs):
            try:
                return await self.request(
                    binding, name, args, on_record=trace, timeout=0.75, retries=0, **kwargs
                )
            except (OSError, ValueError, TimeoutError) as exc:
                result["errors"].append({"command": name, "error": str(exc)})
                return None

        foreign = False
        try:
            node = self.current(binding)
            if retained_radio_idle and node.rf_run_id != retained_radio_idle.run_id:
                foreign = True
                raise ValueError("The original retained RF child no longer owns this connection")
            if run_id:
                if node.rf_run_id not in (None, run_id):
                    foreign = True
                    raise ValueError("Another RF run owns this connection")
                if node.rf_run_id == run_id:
                    stopped = await attempt("run.stop", {"reason": "host_shutdown"}, run_id=run_id)
                    if stopped is not None:
                        result["steps"].append("run stopped")
                    closed = await attempt("session.close", run_id=run_id)
                    if closed is not None:
                        result["steps"].append("session closed")
            status = await attempt("status.get")
            if status and (operation_id or local_work) and status["operation_id"]:
                if (operation_id or retained_radio_idle) and status["operation_id"] != operation_id:
                    foreign = True
                    raise ValueError("Another local operation owns this connection")
                stopped = await attempt("operation.stop", {"operation_id": status["operation_id"]})
                if stopped is not None:
                    result["steps"].append("operation stopped")
                status = await attempt("status.get")
            if retained_radio_idle and status:
                retained_radio_idle.check(self.current(binding), binding, status)
                result["steps"].append("retained RF idle confirmed")
            elif (
                not status
                or status["state"] != "idle"
                or status["run_id"] is not None
                or status["security_ready"]
            ):
                raise ValueError("Node did not confirm idle with no active run or keys")
            else:
                result["steps"].append("idle confirmed")
            result["confirmed"] = True
        except (OSError, ValueError, TimeoutError) as exc:
            result["error"] = str(exc)
            # Retire uncertain ownership only on this exact connection, never a replacement.
            try:
                node = self.current(binding)
            except ValueError:
                pass
            else:
                if not foreign:
                    try:
                        await node.close(release=False)
                    except OSError as close_error:
                        result["errors"].append(
                            {"command": "disconnect", "error": str(close_error)}
                        )
                    else:
                        result["steps"].append("uncertain ownership disconnected")
        return result
