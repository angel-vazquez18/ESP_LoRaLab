import { useState } from "react";

const domains = {
  placement: "Placement",
  environment: "Environment",
  antenna: "Antennas",
  supply: "Power supply",
  control: "Other controlled settings",
} as const;
type Domain = keyof typeof domains;
type Change = "unchanged" | "changed" | "unknown";
type Declaration = "stable" | "material_change" | "inconclusive";
type RecordState = {
  scope_sha256: string | null;
  latest_record_sha256: string | null;
  availability: string;
  reason?: string | null;
  scope: {
    catalog_id?: string;
    direction?: string;
    power?: PowerScope;
    settings_match_status: string;
    settings_match_reason: string | null;
  } | null;
  revisions: {
    record_sha256: string;
    declaration: {
      operator_label: string;
      declaration: Declaration;
      note: string | null;
      rf04_observation?: SavedPowerObservation | null;
      rf04_rerun_observation?: SavedPowerObservation | null;
    };
    controlled_rerun: { status: string; reason?: string | null };
  }[];
};

type Role = "A" | "B";

type SavedPowerObservation = {
  board_a: { mapping_status: string };
  board_b: { mapping_status: string };
  receiver_saturation: string;
};

function powerSummary(observation: SavedPowerObservation) {
  return `Operator mapping A/B ${observation.board_a.mapping_status}/${observation.board_b.mapping_status} · Receiver ${observation.receiver_saturation.replaceAll("_", " ")}`;
}

type PowerScope = {
  status: string;
  boards: Record<
    Role,
    {
      binding: { device_id: string } | null;
      declared_front_end: { selected_board_variant: string } | null;
    }
  >;
  cases: {
    case_id: string;
    group: string;
    requested_driver_dbm: Record<Role, number>;
    applied_driver_dbm: Record<Role, number> | null;
    receiver_signal_samples: number | null;
    receiver_snr_samples: number | null;
  }[];
  after_control_idle: { status: string } | null;
};

const powers = [2, 5, 8, 11, 14, 17, 20] as const;

const benchLabels = {
  fixture: "Fixture or setup reference",
  antennas: "Antennas",
  placement: "Placement",
  supply: "Supply settings",
  pa_or_switch_controls: "PA or RF-switch controls",
  receiver_operating_range: "Expected receiver operating range",
  receiver_basis: "Basis for the receiver observation",
} as const;

const roles: Role[] = ["A", "B"];

function PowerReadback({ power }: { power: PowerScope }) {
  return (
    <>
      <p>
        Driver power readback is in dBm. Board mapping and receiver saturation
        require separate observations. Calibrated radiated power is unavailable.
      </p>
      <ul>
        {roles.map((role) => (
          <li key={role}>
            Node {role} ·{" "}
            {power.boards[role].binding?.device_id ?? "Device unavailable"} ·{" "}
            {power.boards[role].declared_front_end?.selected_board_variant ??
              "Board variant unavailable"}
          </li>
        ))}
      </ul>
      <table>
        <caption>Saved power controls · {power.status}</caption>
        <thead>
          <tr>
            <th scope="col">Case</th>
            <th scope="col">Node A requested / applied</th>
            <th scope="col">Node B requested / applied</th>
            <th scope="col">RSSI / SNR samples</th>
          </tr>
        </thead>
        <tbody>
          {power.cases.map((row) => (
            <tr key={row.case_id}>
              <th scope="row">
                {row.group} · {row.case_id}
              </th>
              {roles.map((role) => (
                <td key={role}>
                  {row.requested_driver_dbm[role]} /{" "}
                  {row.applied_driver_dbm?.[role] ?? "Unavailable"}
                </td>
              ))}
              <td>
                {row.receiver_signal_samples ?? "Unavailable"} /{" "}
                {row.receiver_snr_samples ?? "Unavailable"}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p>
        After-control idle readback ·{" "}
        {power.after_control_idle?.status ?? "Unavailable"}
      </p>
    </>
  );
}

function PowerFields({ prefix, legend }: { prefix: string; legend: string }) {
  return (
    <fieldset>
      <legend>{legend}</legend>
      {roles.map((role) => (
        <fieldset key={role}>
          <legend>Node {role} front-end and RF-switch mapping</legend>
          <label>
            Mapping status
            <select
              name={`${prefix}.${role}.mapping`}
              defaultValue="unavailable"
            >
              <option value="unavailable">Unavailable</option>
              <option value="confirmed">Independently confirmed</option>
              <option value="mismatch">Mapping mismatch</option>
            </select>
          </label>
          <label>
            Mapping basis or reference
            <input name={`${prefix}.${role}.basis`} maxLength={160} />
          </label>
          <fieldset>
            <legend>Supported driver settings in dBm</legend>
            {powers.map((power) => (
              <label key={power}>
                <input
                  type="checkbox"
                  name={`${prefix}.${role}.supported`}
                  value={power}
                />
                {power}
              </label>
            ))}
          </fieldset>
        </fieldset>
      ))}
      <label>
        Receiver saturation
        <select
          name={`${prefix}.receiver_saturation`}
          defaultValue="unavailable"
        >
          <option value="unavailable">Unavailable</option>
          <option value="observed_unsaturated">Observed unsaturated</option>
          <option value="suspected_saturation">Suspected saturation</option>
        </select>
      </label>
      {Object.entries(benchLabels).map(([key, text]) => (
        <label key={key}>
          {text}
          <input name={`${prefix}.${key}`} maxLength={160} />
        </label>
      ))}
    </fieldset>
  );
}

function powerObservation(form: FormData, prefix: string) {
  function text(name: string) {
    const value = form.get(`${prefix}.${name}`);
    return typeof value === "string" ? value.trim() || null : null;
  }
  function board(role: Role) {
    return {
      mapping_status: text(`${role}.mapping`),
      mapping_basis: text(`${role}.basis`),
      supported_driver_dbm: form
        .getAll(`${prefix}.${role}.supported`)
        .map(Number),
    };
  }
  return {
    board_a: board("A"),
    board_b: board("B"),
    receiver_saturation: text("receiver_saturation"),
    ...Object.fromEntries(
      Object.keys(benchLabels).map((key) => [key, text(key)]),
    ),
  };
}

const declarations: Record<Declaration, string> = {
  stable: "Conditions stayed stable",
  material_change: "Material change observed",
  inconclusive: "Inconclusive",
};
const reasons = {
  observed_change: "Observed setup or environment change",
  unexplained_drift: "Unexplained baseline drift",
  missing_comparison: "Missing before/after comparison",
  settings_unmatched: "Applied settings differ",
  insufficient_observations: "Insufficient observations",
};
type Props = {
  runId: string;
  caseId: string;
  online: boolean;
  pending: boolean;
  request: (path: string, options?: RequestInit) => Promise<unknown>;
};

function emptyChanges(): Record<Domain, Change> {
  return {
    placement: "unknown",
    environment: "unknown",
    antenna: "unknown",
    supply: "unknown",
    control: "unknown",
  };
}

export default function RFControlledEvidence({
  runId,
  caseId,
  online,
  pending,
  request,
}: Props) {
  const path = `/api/procedures/runs/${encodeURIComponent(runId)}/rf-controlled-evidence?case_id=${encodeURIComponent(caseId)}`;
  const [record, setRecord] = useState<RecordState | null>(null);
  const [operator, setOperator] = useState("");
  const [declaration, setDeclaration] = useState<Declaration>("inconclusive");
  const [changes, setChanges] = useState(emptyChanges);
  const [reasonCode, setReasonCode] = useState<keyof typeof reasons>(
    "insufficient_observations",
  );
  const [note, setNote] = useState("");
  const [rerun, setRerun] = useState("");
  const [error, setError] = useState<string | null>(null);
  const disabled = !online || pending;
  const isPower = record?.scope?.catalog_id === "RF-04";

  async function update(options?: RequestInit) {
    setError(null);
    try {
      setRecord((await request(path, options)) as RecordState);
    } catch (error) {
      setError(
        error instanceof Error
          ? error.message
          : "Baseline evidence unavailable",
      );
    }
  }

  return (
    <details className="radio-settings">
      <summary>Baseline conditions record</summary>
      <button
        type="button"
        className="button secondary"
        disabled={disabled}
        onClick={() => void update()}
      >
        {record ? "Refresh baseline record" : "Load baseline record"}
      </button>
      {error && <p role="alert">{error}</p>}
      {record?.reason && <p>{record.reason}</p>}
      {record?.scope?.settings_match_reason && (
        <p>{record.scope.settings_match_reason}</p>
      )}
      {record?.scope?.power && <PowerReadback power={record.scope.power} />}
      {record?.revisions.length ? (
        <ul>
          {record.revisions.map((revision) => (
            <li key={revision.record_sha256}>
              {revision.declaration.operator_label} ·{" "}
              {declarations[revision.declaration.declaration]}
              {revision.controlled_rerun.status !== "not_required" &&
                ` · Rerun ${revision.controlled_rerun.status}`}
              {revision.declaration.note && ` · ${revision.declaration.note}`}
              {revision.declaration.rf04_observation && (
                <p>{powerSummary(revision.declaration.rf04_observation)}</p>
              )}
              {revision.declaration.rf04_rerun_observation && (
                <p>
                  Rerun ·{" "}
                  {powerSummary(revision.declaration.rf04_rerun_observation)}
                </p>
              )}
            </li>
          ))}
        </ul>
      ) : null}
      {record?.scope_sha256 && (
        <form
          onSubmit={(event) => {
            event.preventDefault();
            const form = isPower ? new FormData(event.currentTarget) : null;
            void update({
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({
                expected_scope_sha256: record.scope_sha256,
                previous_record_sha256: record.latest_record_sha256,
                operator_label: operator.trim(),
                declaration,
                changes,
                reason_code: declaration === "stable" ? null : reasonCode,
                note: note.trim() || null,
                rerun_id:
                  declaration === "material_change"
                    ? rerun.trim() || null
                    : null,
                ...(form
                  ? {
                      rf04_observation: powerObservation(form, "initial"),
                      ...(declaration === "material_change" && rerun.trim()
                        ? {
                            rf04_rerun_observation: powerObservation(
                              form,
                              "repeat",
                            ),
                          }
                        : {}),
                    }
                  : {}),
              }),
            });
          }}
        >
          <fieldset className="voice-fields" disabled={disabled}>
            <label>
              Coded operator ID
              <input
                value={operator}
                onChange={(event) => setOperator(event.target.value)}
                required
                maxLength={80}
              />
            </label>
            <label>
              Before and after conditions
              <select
                value={declaration}
                onChange={(event) => {
                  const next = event.target.value as Declaration;
                  setDeclaration(next);
                  setReasonCode(
                    next === "material_change"
                      ? "observed_change"
                      : "insufficient_observations",
                  );
                }}
              >
                {Object.entries(declarations).map(([value, name]) => (
                  <option key={value} value={value}>
                    {name}
                  </option>
                ))}
              </select>
            </label>
            {(Object.keys(domains) as Domain[]).map((domain) => (
              <label key={domain}>
                {domains[domain]}
                <select
                  value={changes[domain]}
                  onChange={(event) =>
                    setChanges({
                      ...changes,
                      [domain]: event.target.value as Change,
                    })
                  }
                >
                  <option value="unknown">Unknown</option>
                  <option value="unchanged">Unchanged</option>
                  <option value="changed">Changed</option>
                </select>
              </label>
            ))}
            {declaration !== "stable" && (
              <label>
                Reason
                <select
                  value={reasonCode}
                  onChange={(event) =>
                    setReasonCode(event.target.value as keyof typeof reasons)
                  }
                >
                  {Object.entries(reasons).map(([value, name]) => (
                    <option key={value} value={value}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label>
              Observation notes
              <textarea
                value={note}
                maxLength={500}
                onChange={(event) => setNote(event.target.value)}
              />
            </label>
            {declaration === "material_change" && (
              <label>
                Separate rerun ID
                <input
                  value={rerun}
                  maxLength={36}
                  onChange={(event) => setRerun(event.target.value)}
                />
              </label>
            )}
            {isPower && (
              <PowerFields
                prefix="initial"
                legend="Original acquisition observations"
              />
            )}
            {isPower && declaration === "material_change" && rerun.trim() && (
              <PowerFields
                prefix="repeat"
                legend="Separate rerun observations"
              />
            )}
          </fieldset>
          <button
            className="button secondary"
            disabled={
              disabled ||
              !operator.trim() ||
              (declaration === "stable" &&
                (record.scope?.settings_match_status !== "matched" ||
                  (isPower && record.scope?.power?.status !== "matched") ||
                  Object.values(changes).some(
                    (value) => value !== "unchanged",
                  )))
            }
            type="submit"
          >
            Save baseline observation
          </button>
        </form>
      )}
    </details>
  );
}
