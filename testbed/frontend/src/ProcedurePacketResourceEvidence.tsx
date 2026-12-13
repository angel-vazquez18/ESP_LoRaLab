type Role = "A" | "B";
type Count = number | null;
type Limits = Partial<Record<Role, Count>>;
type BufferCounts = Record<string, Count>;
type Assertion = { code: string; outcome: string };
type Memory = { buffers?: BufferCounts | null; allocation_failures?: Count };

export type PacketResourceMeasurements = {
  resource_check?: {
    refused_role?: Role | null;
    negotiated_limits?: Limits | null;
    buffer_snapshots?: {
      before?: BufferCounts | null;
      after?: BufferCounts | null;
    } | null;
    buffer_scope?: string | null;
    assertions?: readonly Assertion[] | null;
    cleanup_verified?: boolean | null;
    refusal_radio_run_id?: string | null;
    recovery_radio_run_id?: string | null;
  } | null;
  role?: Role | null;
  advertised_limits?: Limits | null;
  requested_message_bytes?: Count;
  status_before?: { memory?: Memory | null } | null;
  status_after?: { memory?: Memory | null } | null;
  reply?: { ok?: boolean; error?: { code?: string } | null } | null;
};

type ResourceCase = {
  target_role?: string | null;
  target_message_limit?: Count;
  planning_message_limit?: Count;
  message_bytes?: Count;
  control_message_bytes?: Count;
  ready: boolean;
  measurements?: PacketResourceMeasurements | null;
  assertions?: readonly Assertion[] | null;
  cleanup_verified?: boolean | null;
};

const resourceAssertions = [
  ["negotiated_max_plus_one_refused", "Maximum plus one refused"],
  [
    "idle_and_configuration_preserved",
    "Idle state and configuration preserved",
  ],
  [
    "observed_workload_buffers_preserved",
    "Observed workload buffers preserved",
  ],
  ["refused_before_arm_or_start", "Refusal before arming or start"],
  [
    "fresh_matched_recovery_delivery",
    "Verified delivery in a fresh recovery session",
  ],
  [
    "requested_recovery_settings_applied",
    "Requested recovery settings observed",
  ],
  ["both_children_confirmed_cleanup", "Refusal and recovery cleanup confirmed"],
] as const;

const outcomes: Record<string, string> = {
  pass: "Pass",
  fail: "Fail",
  inconclusive: "Inconclusive",
  not_assessed: "Pending",
};

const unavailable = "Unavailable";
const countFormat = new Intl.NumberFormat();

function count(value: Count | undefined, unit = "") {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
    ? `${countFormat.format(value)}${unit}`
    : unavailable;
}

function node(role: string | null | undefined) {
  return role === "A" || role === "B" ? `Node ${role}` : unavailable;
}

function Facts({ rows }: { rows: [string, string | undefined][] }) {
  return (
    <dl>
      {rows.map(([label, value]) =>
        value === undefined ? null : (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ),
      )}
    </dl>
  );
}

export default function ProcedurePacketResourceEvidence({
  row,
  inspected,
}: {
  row: ResourceCase;
  inspected: boolean;
}) {
  const evidence = row.measurements;
  const report = evidence?.resource_check;
  const limits = report?.negotiated_limits ?? evidence?.advertised_limits;
  const before =
    report?.buffer_snapshots?.before ??
    evidence?.status_before?.memory?.buffers;
  const after =
    report?.buffer_snapshots?.after ?? evidence?.status_after?.memory?.buffers;
  const names = [
    ...new Set([...Object.keys(before ?? {}), ...Object.keys(after ?? {})]),
  ].sort();
  const failuresBefore = evidence?.status_before?.memory?.allocation_failures;
  const failuresAfter = evidence?.status_after?.memory?.allocation_failures;
  const assertions = report?.assertions ?? row.assertions;
  const cleanup = report?.cleanup_verified ?? row.cleanup_verified;
  const showPairBounds = row.ready || (inspected && Boolean(evidence));
  const archives = [
    ["Refusal transfer archive", report?.refusal_radio_run_id],
    ["Recovery transfer archive", report?.recovery_radio_run_id],
  ] as const;

  return (
    <details className="radio-settings">
      <summary>
        {inspected
          ? "Resource refusal and recovery evidence"
          : "Planned resource refusal and recovery"}
      </summary>
      <Facts
        rows={[
          [
            "Planned target",
            row.target_role ? node(row.target_role) : undefined,
          ],
          [
            "Planned target cap",
            row.target_message_limit != null
              ? count(row.target_message_limit, " B")
              : undefined,
          ],
          [
            "Planned pair limit",
            count(showPairBounds ? row.planning_message_limit : null, " B"),
          ],
          [
            "Planned oversized request",
            count(showPairBounds ? row.message_bytes : null, " B"),
          ],
          ["Planned recovery message", count(row.control_message_bytes, " B")],
        ]}
      />
      {inspected && (
        <>
          <Facts
            rows={[
              [
                "Observed refusal target",
                node(report?.refused_role ?? evidence?.role),
              ],
              ["Node A advertised limit", count(limits?.A, " B")],
              ["Node B advertised limit", count(limits?.B, " B")],
              [
                "Observed request size",
                count(evidence?.requested_message_bytes, " B"),
              ],
              [
                "Prepare reply",
                evidence?.reply?.error?.code ??
                  (evidence?.reply?.ok === true ? "Accepted" : unavailable),
              ],
              [
                "Recorded cleanup",
                cleanup === true
                  ? "Confirmed"
                  : cleanup === false
                    ? "Unconfirmed"
                    : unavailable,
              ],
            ]}
          />
          {names.length > 0 ||
          failuresBefore != null ||
          failuresAfter != null ? (
            <table>
              <caption>
                Reported buffer occupancy and allocation failures
              </caption>
              <thead>
                <tr>
                  <th scope="col">Observation</th>
                  <th scope="col">Before prepare</th>
                  <th scope="col">After refusal</th>
                </tr>
              </thead>
              <tbody>
                {names.map((name) => (
                  <tr key={name}>
                    <th scope="row">
                      <code>{name}</code>
                    </th>
                    <td>{count(before?.[name], " B")}</td>
                    <td>{count(after?.[name], " B")}</td>
                  </tr>
                ))}
                {(failuresBefore != null || failuresAfter != null) && (
                  <tr>
                    <th scope="row">Allocation failures</th>
                    <td>{count(failuresBefore)}</td>
                    <td>{count(failuresAfter)}</td>
                  </tr>
                )}
              </tbody>
            </table>
          ) : (
            <p>Before and after buffer snapshots unavailable.</p>
          )}
          {report?.buffer_scope && <p>{report.buffer_scope}</p>}
          <Facts
            rows={resourceAssertions.map(([code, label]) => {
              const outcome = assertions?.find(
                (item) => item.code === code,
              )?.outcome;
              return [
                label,
                outcome ? (outcomes[outcome] ?? unavailable) : unavailable,
              ];
            })}
          />
          {archives.map(([label, id]) =>
            id ? (
              <p key={label}>
                <a href={`/api/radio/runs/${encodeURIComponent(id)}/export`}>
                  {label}
                </a>
              </p>
            ) : null,
          )}
        </>
      )}
    </details>
  );
}
