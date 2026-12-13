import type { HardwareNode } from "./HardwareBench";

type Role = "A" | "B";
type Transport = "native_usb" | "uart";

export type ProcedureSerialSelection = { role: Role; transport: Transport };

type SerialSetupNode = Pick<
  HardwareNode,
  "id" | "connected" | "connection_state" | "wire_profile" | "identity"
> & {
  control_transport?: Transport | null;
  health: { state: string; node_role?: string | null } | null;
  serial_boot_transition?: {
    device_id: string;
    previous_boot_id: string;
    current_boot_id: string;
  } | null;
};

type Props = {
  nodes: readonly SerialSetupNode[];
  online: boolean;
  disabled?: boolean;
  onSelectScope?: (scope: ProcedureSerialSelection) => void;
};

const roles = ["A", "B"] as const;
const transportLabel: Record<Transport, string> = {
  native_usb: "Native USB",
  uart: "UART",
};

function connectionBlocker(online: boolean, node: SerialSetupNode | undefined) {
  if (!online) return "Backend offline";
  if (!node?.connected) return "Enroll this role in Bench";
  if (node.connection_state !== "connected")
    return `Connection state · ${node.connection_state.replaceAll("_", " ")}`;
  if (node.wire_profile !== "node_control")
    return "Main-control firmware required for the matrix";
  if (!node.identity || node.health?.node_role !== node.id)
    return "Awaiting matching node identity and role";
  if (node.health.state !== "idle")
    return `Waiting for idle health · ${node.health.state}`;
  return null;
}

function differentBoot(node: SerialSetupNode | undefined) {
  const observed = node?.serial_boot_transition;
  const identity = node?.identity;
  return identity &&
    observed &&
    observed.device_id === identity.device_id &&
    observed.current_boot_id === identity.boot_id &&
    observed.previous_boot_id &&
    observed.previous_boot_id !== observed.current_boot_id
    ? observed
    : null;
}

export default function ProcedureSerialSetup({
  nodes,
  online,
  disabled = false,
  onSelectScope,
}: Props) {
  return (
    <section
      className="panel physical-check"
      aria-label="IF-01 serial bench setup"
    >
      <h3>IF-01 bench setup</h3>
      <p>
        <a href="#bench">Open Bench to enroll a node</a>. One enrolled role is
        enough for a local matrix run. Confirm the physical serial path in the
        approved bench window.
      </p>
      <ul className="matrix-cases">
        {roles.map((role) => {
          const node = nodes.find(({ id }) => id === role);
          const transport = node?.control_transport;
          const current = node?.identity?.boot_id;
          const transition = differentBoot(node);
          const blocker = connectionBlocker(online, node);
          const connected =
            online && node?.connected && node.connection_state === "connected";
          const selectable = !disabled && blocker === null;

          return (
            <li key={role}>
              <strong>Node {role}</strong>
              <span>{blocker ?? "Idle main-control connection"}</span>
              <span>
                Host-reported transport ·{" "}
                {transport ? transportLabel[transport] : "Unavailable"}
              </span>
              {current && (
                <span>
                  {connected ? "Current enrolled boot" : "Last reported boot"}{" "}
                  <code>{current}</code>
                </span>
              )}
              {connected &&
                (transition ? (
                  <span>
                    Prior boot of the same device{" "}
                    <code>{transition.previous_boot_id}</code>
                  </span>
                ) : (
                  <span>
                    {node.serial_boot_transition === undefined
                      ? "Prior boot evidence unavailable in this backend snapshot."
                      : "A same-device boot transition is still needed for C5."}
                  </span>
                ))}
              {onSelectScope && transport && (
                <button
                  type="button"
                  className="button secondary"
                  disabled={!selectable}
                  onClick={() => {
                    if (selectable) onSelectScope({ role, transport });
                  }}
                >
                  Set matrix to Node {role} · {transportLabel[transport]}
                </button>
              )}
            </li>
          );
        })}
      </ul>
      <p>
        Retain 30 seconds of idle health before C1. For C5, retain the same
        device’s enrollment before and after the separately approved reset and
        reconnect, using the same role and transport. The matrix records the
        stale-boot rejection and the follow-up idle observation.
      </p>
      <p>
        Use Procedure defaults for ten C1 cycles and three repeats of C2–C6.
        Save the case evidence separately for each required role and transport.
        Physical qualification remains open until those observations are
        reviewed.
      </p>
    </section>
  );
}
