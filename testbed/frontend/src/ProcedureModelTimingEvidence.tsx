import { useState, type FormEvent } from "react";
import { encodeTraceFile } from "./ProcedureInstrumentEvidence";

type Request = (path: string, options?: RequestInit) => Promise<unknown>;
type Controls = { request: Request; online: boolean; pending: boolean };
type Receipt = {
  declaration_id?: string;
  trace_sha256?: string;
  basis?: string;
  status?: string;
  reason?: string | null;
  observed_ns?: number | null;
  predicted_us?: number | null;
  residual_ns?: number | null;
  residual_interval_ns?: [number, number] | null;
};
type Target = {
  child_run_id?: string;
  target: Record<string, unknown> | null;
  reason?: string;
};
type View = { targets: Target[]; receipts: Receipt[] };
type HostComparison = {
  observed_ns: number;
  predicted_ns: number;
  worst_case_ns: number;
  timing_uncertainty_ns: number;
  tolerance_ns: number;
  residual_interval_ns: [number, number];
  nominal_assessment: string;
  budget_containment: string;
};
type HostTimingView = {
  reason: string | null;
  controlled_retry_assessment?: {
    outcome: "pass" | "fail" | "inconclusive";
    reason: string | null;
    requested_members: number;
    verified_retry_members: number;
    verified_control_pairs: number;
    verified_members: number;
    retry_observations?: {
      child_run_id: string;
      control_custody?: "verified" | "missing" | "invalid" | "unassessed";
      signed_timing_verified?: boolean;
    }[];
  };
  terminal_assessment?: {
    outcome: "pass" | "fail" | "inconclusive";
    reason: string | null;
    requested_members: number;
    verified_members: number;
    assertions: {
      matched_host_nominal_agreement: string;
      matched_host_expanded_budget_containment: string;
    };
  };
  timing_readback?: {
    requested_members: number;
    verified_members: number;
  };
  members: {
    child_run_id: string;
    status: string;
    reason: string | null;
    whole: HostComparison | null;
    phases: Record<string, HostComparison>;
    payload_receipt?: { length_bytes: number; sha256: string };
  }[];
};

const post = (payload: object) => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(payload),
});

function readFileField(fields: FormData, key: string) {
  const file = fields.get(key);
  if (!(file instanceof File) || !file.size)
    throw new Error("Choose a nonempty JSON file.");
  if (!fields.has("retain_raw"))
    throw new Error("Confirm private evidence retention.");
  return encodeTraceFile(file);
}

export function ModelTimingDeclaration({ request, online, pending }: Controls) {
  const [receipt, setReceipt] = useState<Receipt | null>(null);
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const disabled = !online || pending || working;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const fields = new FormData(form);
    setWorking(true);
    setError("");
    try {
      const encoded = await readFileField(fields, "calibration");
      const saved = (await request(
        "/api/procedures/model-timing/declarations",
        post({
          calibration_b64: encoded.base64,
          calibration_sha256: encoded.sha256,
          tolerance_us: Number(fields.get("tolerance_us")),
          tolerance_reference: String(fields.get("tolerance_reference")).trim(),
          retain_raw: true,
        }),
      )) as Receipt | null;
      if (!saved?.declaration_id)
        throw new Error("The timing declaration was not saved.");
      setReceipt(saved);
      form.reset();
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "Timing declaration unavailable",
      );
    } finally {
      setWorking(false);
    }
  }

  return (
    <details className="radio-settings">
      <summary>Declare timing evidence before acquisition</summary>
      <form onSubmit={(event) => void submit(event)}>
        <fieldset className="voice-fields" disabled={disabled}>
          <label>
            Calibration or documented capture-bound JSON
            <input
              name="calibration"
              type="file"
              accept=".json,application/json"
              required
            />
          </label>
          <label>
            Comparison tolerance (µs)
            <input
              name="tolerance_us"
              type="number"
              min="0"
              step="1"
              required
            />
          </label>
          <label>
            Tolerance reference
            <input name="tolerance_reference" required />
          </label>
          <label>
            <input type="checkbox" name="retain_raw" required /> Keep the source
            file in private experiment evidence
          </label>
        </fieldset>
        <button className="button secondary" type="submit" disabled={disabled}>
          Save timing declaration
        </button>
      </form>
      {receipt?.declaration_id && (
        <p role="status">
          Saved declaration <code>{receipt.declaration_id}</code>
        </p>
      )}
      {error && <p role="alert">{error}</p>}
    </details>
  );
}

export default function ProcedureModelTimingEvidence({
  runId,
  caseId,
  request,
  online,
  pending,
}: Controls & { runId: string; caseId: string }) {
  const [view, setView] = useState<View | null>(null);
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const disabled = !online || pending || working;
  const run = `/api/procedures/runs/${encodeURIComponent(runId)}`;
  const query = `case_id=${encodeURIComponent(caseId)}`;
  const endpoint = `${run}/model-timing-evidence?${query}`;
  const eligible = view?.targets.filter((target) => target.target) ?? [];
  const excluded = view?.targets.filter((target) => !target.target) ?? [];

  async function update(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    const form = event?.currentTarget;
    setWorking(true);
    setError("");
    try {
      if (form) {
        const encoded = await readFileField(new FormData(form), "trace");
        const saved = await request(
          endpoint,
          post({
            trace_b64: encoded.base64,
            trace_sha256: encoded.sha256,
            retain_raw: true,
          }),
        );
        if (!saved) throw new Error("The case timing evidence was not saved.");
        form.reset();
      }
      const latest = (await request(endpoint)) as View | null;
      if (!latest) throw new Error("Case timing evidence unavailable.");
      setView(latest);
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "Case timing evidence unavailable.",
      );
    } finally {
      setWorking(false);
    }
  }

  return (
    <details className="radio-settings">
      <summary>Frame timing targets and evidence</summary>
      <button
        className="button secondary"
        type="button"
        disabled={disabled}
        onClick={() => void update()}
      >
        {view ? "Refresh frame timing evidence" : "Load frame timing targets"}
      </button>
      {view &&
        (eligible.length ? (
          <>
            <p>
              Use the exact saved target for the captured frame. Preserve the
              original marker CSV with on-air marker observations.
            </p>
            <a
              href={`data:application/json,${encodeURIComponent(JSON.stringify(eligible, null, 2))}`}
              download={`${caseId}-timing-targets.json`}
            >
              Download case timing targets
            </a>
            <form onSubmit={(event) => void update(event)}>
              <fieldset className="voice-fields" disabled={disabled}>
                <label>
                  Case timing trace JSON
                  <input
                    name="trace"
                    type="file"
                    accept=".json,application/json"
                    required
                  />
                </label>
                <label>
                  <input type="checkbox" name="retain_raw" required /> Keep the
                  source file in private experiment evidence
                </label>
              </fieldset>
              <button
                className="button secondary"
                type="submit"
                disabled={disabled}
              >
                Save frame timing evidence
              </button>
            </form>
          </>
        ) : (
          <p>No eligible frame timing targets are retained for this case.</p>
        ))}
      {excluded.length > 0 && (
        <ul>
          {excluded.map((target, index) => (
            <li key={target.child_run_id ?? index}>
              {target.reason ?? "Frame target unavailable"}
            </li>
          ))}
        </ul>
      )}
      {view?.receipts.length ? (
        <>
          <ul>
            {view.receipts.map((receipt, index) => (
              <li key={receipt.trace_sha256 ?? index}>
                {receipt.basis === "on_air_markers"
                  ? "On-air markers"
                  : receipt.basis === "tx_command_to_done"
                    ? "TX command to completion"
                    : "Frame timing"}{" "}
                · {receipt.status?.replaceAll("_", " ") ?? "Unavailable"}
                {receipt.observed_ns != null &&
                  ` · observed ${receipt.observed_ns.toLocaleString()} ns`}
                {receipt.predicted_us != null &&
                  ` · predicted ${receipt.predicted_us.toLocaleString()} µs`}
                {receipt.residual_interval_ns &&
                  ` · residual bounds ${receipt.residual_interval_ns.map((value) => value.toLocaleString()).join(" to ")} ns`}
                {receipt.reason && ` · ${receipt.reason}`}
              </li>
            ))}
          </ul>
          <a
            href={`${run}/export/zip?${query}&include_model_timing_trace=true`}
          >
            Export case with private timing traces
          </a>
        </>
      ) : null}
      {error && <p role="alert">{error}</p>}
    </details>
  );
}

export function ModelHostTimingEvidence({
  runId,
  caseId,
  request,
  online,
  pending,
}: Controls & { runId: string; caseId: string }) {
  const [view, setView] = useState<HostTimingView | null>(null);
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const run = `/api/procedures/runs/${encodeURIComponent(runId)}`;
  const query = `case_id=${encodeURIComponent(caseId)}`;

  async function load() {
    setWorking(true);
    setError("");
    setView(null);
    try {
      const result = (await request(
        `${run}/model-timing-evidence?${query}`,
      )) as HostTimingView | null;
      if (!result) throw new Error("Host timing comparison unavailable.");
      setView(result);
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "Host timing comparison unavailable.",
      );
    } finally {
      setWorking(false);
    }
  }

  return (
    <details className="radio-settings">
      <summary>Whole host transaction evidence</summary>
      <button
        className="button secondary"
        type="button"
        disabled={!online || pending || working}
        onClick={() => void load()}
      >
        {view ? "Refresh host timing evidence" : "Load host timing evidence"}
      </button>
      {error && <p role="alert">{error}</p>}
      {view && (
        <>
          {view.terminal_assessment && (
            <div>
              <p role="status">
                Recorded case assessment · {view.terminal_assessment.outcome} ·{" "}
                {view.terminal_assessment.verified_members} of{" "}
                {view.terminal_assessment.requested_members} timing members
                verified
              </p>
              {view.terminal_assessment.reason && (
                <p>{view.terminal_assessment.reason}</p>
              )}
              <p>
                Nominal agreement ·{" "}
                {
                  view.terminal_assessment.assertions
                    .matched_host_nominal_agreement
                }
                {" · Expanded budget · "}
                {
                  view.terminal_assessment.assertions
                    .matched_host_expanded_budget_containment
                }
              </p>
            </div>
          )}
          {view.timing_readback &&
            view.timing_readback.verified_members !==
              view.terminal_assessment?.verified_members && (
              <p role="status">
                Current evidence · {view.timing_readback.verified_members} of{" "}
                {view.timing_readback.requested_members} timing members verified
              </p>
            )}
          {view.controlled_retry_assessment && (
            <details>
              <summary>
                Controlled retry · {view.controlled_retry_assessment.outcome}
              </summary>
              <p>
                {view.controlled_retry_assessment.verified_retry_members}{" "}
                verified retry observations,{" "}
                {view.controlled_retry_assessment.verified_control_pairs} paired
                controls, and{" "}
                {view.controlled_retry_assessment.verified_members} signed
                timing records across{" "}
                {view.controlled_retry_assessment.requested_members} members.
              </p>
              {view.controlled_retry_assessment.reason && (
                <p>{view.controlled_retry_assessment.reason}</p>
              )}
              {view.controlled_retry_assessment.retry_observations?.length ? (
                <ul>
                  {view.controlled_retry_assessment.retry_observations.map(
                    (observation) => (
                      <li key={observation.child_run_id}>
                        <a
                          href={`/api/radio/runs/${encodeURIComponent(observation.child_run_id)}`}
                        >
                          Radio run {observation.child_run_id.slice(0, 8)}
                        </a>{" "}
                        · Original controls{" "}
                        {observation.control_custody ?? "unassessed"} · Signed
                        timing{" "}
                        {observation.signed_timing_verified
                          ? "verified"
                          : "unavailable"}
                      </li>
                    ),
                  )}
                </ul>
              ) : null}
            </details>
          )}
          {view.reason && <p role="status">{view.reason}</p>}
          {!view.reason && view.members.length === 0 && (
            <p>No host timing members were retained for this case.</p>
          )}
          <ol>
            {view.members.map((member) => (
              <li key={member.child_run_id}>
                <a
                  href={`/api/radio/runs/${encodeURIComponent(member.child_run_id)}`}
                >
                  Radio run {member.child_run_id}
                </a>{" "}
                · {member.status.replaceAll("_", " ")}
                {member.reason && ` · ${member.reason}`}
                {member.payload_receipt && (
                  <span
                    title={`Payload SHA-256 ${member.payload_receipt.sha256}`}
                  >
                    {" "}
                    · Source and recovered payload verified (
                    {member.payload_receipt.length_bytes.toLocaleString()}{" "}
                    bytes)
                  </span>
                )}
                {member.whole && (
                  <dl>
                    {[
                      ["Whole transaction", member.whole] as const,
                      ...Object.entries(member.phases),
                    ].map(([name, bounds]) => (
                      <div key={name}>
                        <dt>{name.replaceAll("_", " ")}</dt>
                        <dd>
                          Observed {bounds.observed_ns.toLocaleString()} ns ·
                          predicted {bounds.predicted_ns.toLocaleString()} ns ·
                          uncertainty{" "}
                          {bounds.timing_uncertainty_ns.toLocaleString()} ns ·
                          residual interval{" "}
                          {bounds.residual_interval_ns
                            .map((value) => value.toLocaleString())
                            .join(" to ")}{" "}
                          ns
                        </dd>
                        <dd>
                          Nominal agreement{" "}
                          {bounds.nominal_assessment.replaceAll("_", " ")} ·
                          tolerance {bounds.tolerance_ns.toLocaleString()} ns
                        </dd>
                        <dd>
                          Budget{" "}
                          {bounds.budget_containment.replaceAll("_", " ")} ·
                          worst case {bounds.worst_case_ns.toLocaleString()} ns
                        </dd>
                      </div>
                    ))}
                  </dl>
                )}
              </li>
            ))}
          </ol>
          <a href={`${run}/export/zip?${query}`}>Export case timing evidence</a>
        </>
      )}
    </details>
  );
}
