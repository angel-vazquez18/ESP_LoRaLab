import { useState, type FormEvent } from "react";

type Receipt = {
  evidence_id: string;
  reason?: string;
  metadata?: { phase: string; sample_rate_hz: number };
  file?: { name: string; bytes: number; sha256: string };
};
type Target = {
  role: "A" | "B";
  device_id: string;
  boot_id: string;
  connection_id: string;
  job_id: string;
  operation_id: string;
  phase: "capture_input" | "playback_output";
  job_start_utc: string;
  job_end_utc: string;
};
type View = { receipts: Receipt[]; targets: Target[] };

type Props = {
  runId: string;
  caseId: string;
  request: (path: string, options?: RequestInit) => Promise<unknown>;
  online: boolean;
  pending: boolean;
};

const MAX_TRACE_BYTES = 262_144;
const isoExample = "2026-12-11T14:00:00Z";
const label = (phase: string) => phase.replaceAll("_", " ");

export async function encodeTraceFile(file: File) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  let text = "";
  for (let i = 0; i < bytes.length; i += 8192) {
    text += String.fromCharCode(...bytes.subarray(i, i + 8192));
  }
  return {
    base64: btoa(text),
    sha256: Array.from(hash, (value) =>
      value.toString(16).padStart(2, "0"),
    ).join(""),
  };
}

export default function ProcedureInstrumentEvidence({
  runId,
  caseId,
  request,
  online,
  pending,
}: Props) {
  const [view, setView] = useState<View | null>(null);
  const [selected, setSelected] = useState("");
  const [working, setWorking] = useState(false);
  const [message, setMessage] = useState("");
  const query = "case_id=" + encodeURIComponent(caseId);
  const run = "/api/procedures/runs/" + encodeURIComponent(runId);
  const endpoint = run + "/instrument-evidence?" + query;
  const target = view?.targets.find(({ job_id }) => job_id === selected);
  const disabled = !online || pending || working;

  async function refresh() {
    const result = (await request(endpoint)) as View | null;
    if (!result)
      throw new Error(
        "Could not inspect the saved trace targets and receipts.",
      );
    setView(result);
    setSelected((previous) =>
      result.targets.some(({ job_id }) => job_id === previous)
        ? previous
        : (result.targets[0]?.job_id ?? ""),
    );
  }

  async function action(event?: FormEvent<HTMLFormElement>) {
    event?.preventDefault();
    if (disabled) return;
    const form = event?.currentTarget;
    const fields = form ? new FormData(form) : null;
    setWorking(true);
    setMessage("");
    try {
      if (fields && target) {
        const trace = fields.get("trace");
        if (
          !(trace instanceof File) ||
          !trace.size ||
          trace.size > MAX_TRACE_BYTES
        ) {
          throw new Error("Select a nonempty trace up to 256 KiB.");
        }
        if (!fields.has("retain_raw"))
          throw new Error("Confirm private trace retention.");
        const traceFormat = trace.name.toLowerCase().endsWith(".csv")
          ? "csv"
          : "text";
        const encoded = await encodeTraceFile(trace);
        const { job_start_utc: _start, job_end_utc: _end, ...binding } = target;
        const reply = await request(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            metadata: {
              ...binding,
              run_id: runId,
              case_id: caseId,
              sample_rate_hz: Number(fields.get("sample_rate_hz")),
              observed_start_utc: fields.get("observed_start_utc"),
              observed_end_utc: fields.get("observed_end_utc"),
              attended: {
                operator_reference: fields.get("operator_reference"),
                approval_reference: fields.get("approval_reference"),
                window_start_utc: fields.get("window_start_utc"),
                window_end_utc: fields.get("window_end_utc"),
              },
              trace_format: traceFormat,
              trace_sha256: encoded.sha256,
              trace_bytes: trace.size,
              retain_raw: true,
            },
            trace_b64: encoded.base64,
          }),
        });
        if (!reply)
          throw new Error("The trace was not retained for this case.");
        form?.reset();
      }
      await refresh();
      if (fields) setMessage("Instrument trace retained for this saved case.");
    } catch (cause) {
      setMessage(
        cause instanceof Error
          ? cause.message
          : "Unable to review instrument evidence.",
      );
    } finally {
      setWorking(false);
    }
  }

  return (
    <details>
      <summary>Attended instrument evidence</summary>
      <button
        type="button"
        className="button secondary"
        disabled={disabled}
        onClick={() => void action()}
      >
        Load saved audio phases and trace receipts
      </button>
      {view && !view.targets.length && (
        <p>No verified completed audio phase is available.</p>
      )}
      {target && (
        <form
          className="physical-controls"
          onSubmit={(event) => void action(event)}
        >
          <label>
            Saved audio phase
            <select
              value={selected}
              disabled={disabled}
              onChange={(event) => setSelected(event.target.value)}
            >
              {view?.targets.map(({ job_id, phase }) => (
                <option key={job_id} value={job_id}>
                  {label(phase)}
                </option>
              ))}
            </select>
          </label>
          <p>
            Saved host job window {target.job_start_utc} to {target.job_end_utc}
          </p>
          <label>
            Measured sample rate (Hz)
            <input
              name="sample_rate_hz"
              type="number"
              min="0.000001"
              step="any"
              required
              disabled={disabled}
            />
          </label>
          <label>
            Instrument trace
            <input
              name="trace"
              type="file"
              accept=".csv,.txt,text/csv,text/plain"
              required
              disabled={disabled}
            />
          </label>
          <label>
            Observed start (ISO with timezone)
            <input
              name="observed_start_utc"
              placeholder={isoExample}
              required
              disabled={disabled}
            />
          </label>
          <label>
            Observed end (ISO with timezone)
            <input
              name="observed_end_utc"
              placeholder={isoExample}
              required
              disabled={disabled}
            />
          </label>
          <label>
            Attended window start
            <input
              name="window_start_utc"
              placeholder={isoExample}
              required
              disabled={disabled}
            />
          </label>
          <label>
            Attended window end
            <input
              name="window_end_utc"
              placeholder={isoExample}
              required
              disabled={disabled}
            />
          </label>
          <label>
            Operator reference
            <input
              name="operator_reference"
              maxLength={96}
              required
              disabled={disabled}
            />
          </label>
          <label>
            Approval record reference
            <input
              name="approval_reference"
              maxLength={96}
              required
              disabled={disabled}
            />
          </label>
          <label>
            <input
              name="retain_raw"
              type="checkbox"
              required
              disabled={disabled}
            />
            Retain the raw trace in this private case
          </label>
          <button className="button secondary" disabled={disabled}>
            Retain trace
          </button>
        </form>
      )}
      {message && <p role="status">{message}</p>}
      {view?.receipts.length === 0 && (
        <p>No instrument traces retained for this case.</p>
      )}
      {view && view.receipts.length > 0 && (
        <>
          <ul>
            {view.receipts.map((receipt) => (
              <li key={receipt.evidence_id}>
                {receipt.file && receipt.metadata ? (
                  <>
                    {label(receipt.metadata.phase)} ·{" "}
                    {receipt.metadata.sample_rate_hz.toLocaleString()} Hz
                    reported · {receipt.file.bytes.toLocaleString()} bytes
                    <br />
                    <code>SHA-256 {receipt.file.sha256}</code>
                  </>
                ) : (
                  receipt.reason
                )}
              </li>
            ))}
          </ul>
          {view.receipts.every(({ file }) => file) && (
            <a
              href={
                run + "/export/zip?" + query + "&include_instrument_trace=true"
              }
            >
              Export case ZIP with private traces
            </a>
          )}
        </>
      )}
    </details>
  );
}
