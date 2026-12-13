import { useEffect, useId, useRef, useState } from "react";

type Run = {
  id: string;
  status: string;
  plan?: { spec?: { source?: string } };
  lab?: unknown;
};

type Observation = {
  fragment_index: number;
  frame_seq: number | null;
  application_phase_reason: string | null;
  projection: {
    valid: boolean;
    reason: string | null;
    tx_command_to_rx_done_us: number | null;
    tx_command_to_application_accept_us: number | null;
    uncertainty_us?: number | null;
  };
};

type Report = {
  evidence_source: "saved_acquisition";
  hardware_validated: false;
  archive_sha256: string;
  capture_sha256: string;
  instrument_evidence_sha256: string | null;
  capture_state: string;
  reason: string | null;
  radio_timing: {
    child_run_id?: string;
    sender?: string;
    receiver?: string;
    valid_rx_intervals: number;
    valid_application_intervals: number;
    observations: Observation[];
  };
};

const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const sha256 = /^[a-f0-9]{64}$/;
const maxBytes = 8 * 1024 * 1024;
const pageSize = 25;
const finding = (value: string) => value.replaceAll("_", " ");
const microseconds = (value?: number | null) =>
  typeof value === "number" && Number.isFinite(value)
    ? `${value.toLocaleString(undefined, { maximumFractionDigits: 3 })} µs`
    : "Unavailable";

export default function Time02AcquisitionReview({
  online,
  runs,
}: {
  online: boolean;
  runs: readonly Run[];
}) {
  const optionsId = useId();
  const [runId, setRunId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [digest, setDigest] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<{
    report: Report;
    bytes: Blob;
    id: string;
  } | null>(null);
  const [page, setPage] = useState(0);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  const id = runId.trim();
  const expected = digest.trim().toLowerCase();
  const validId = uuid.test(id);
  const validDigest = !expected || sha256.test(expected);
  function reset() {
    setResult(null);
    setError("");
    setPage(0);
  }

  async function review() {
    if (!online || !file || !validId || !validDigest || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    reset();
    try {
      const query = expected ? `?expected_archive_sha256=${expected}` : "";
      const response = await fetch(
        `/api/radio/runs/${encodeURIComponent(id)}/timing/acquisition${query}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: file,
          signal: controller.signal,
        },
      );
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(
          typeof body?.detail === "string"
            ? body.detail
            : `Review failed (HTTP ${response.status})`,
        );
      }
      const bytes = await response.blob();
      const report: Report = JSON.parse(await bytes.text());
      const radio = report?.radio_timing;
      if (
        report?.evidence_source !== "saved_acquisition" ||
        report.hardware_validated !== false ||
        !sha256.test(report.archive_sha256) ||
        (expected && report.archive_sha256 !== expected) ||
        !radio ||
        (radio.child_run_id !== undefined && radio.child_run_id !== id) ||
        !Array.isArray(radio.observations)
      ) {
        throw new Error(
          "The backend returned an unexpected saved-acquisition report.",
        );
      }
      if (!controller.signal.aborted) setResult({ report, bytes, id });
    } catch (cause) {
      if (!controller.signal.aborted)
        setError(
          cause instanceof Error
            ? cause.message
            : "Saved acquisition review failed.",
        );
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  function download() {
    if (!result) return;
    const url = URL.createObjectURL(result.bytes);
    const link = document.createElement("a");
    link.href = url;
    link.download = `time02-${result.id}-${result.report.archive_sha256.slice(0, 12)}.json`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  const report = result?.report;
  const radio = report?.radio_timing;
  const rows = radio?.observations ?? [];
  const offset = page * pageSize;
  return (
    <section
      className="panel physical-check"
      aria-label="Saved TIME-02 acquisition"
    >
      <h3>Review saved RF timing</h3>
      <p>
        Choose a known-data run and its sealed acquisition archive. Live
        validation requires reviewed capture and marker pins, continuous 10 Hz
        pulses at both nodes, and measured instrument bounds.
      </p>
      <form
        className="physical-controls"
        onSubmit={(event) => {
          event.preventDefault();
          void review();
        }}
      >
        <label>
          Known-data run ID
          <input
            list={optionsId}
            value={runId}
            required
            disabled={pending}
            autoComplete="off"
            spellCheck={false}
            placeholder="Saved child UUID"
            aria-invalid={Boolean(id) && !validId}
            onChange={(event) => {
              reset();
              setRunId(event.target.value);
            }}
          />
          <datalist id={optionsId}>
            {runs
              .filter(
                (run) => run.plan?.spec?.source === "known_data" && !run.lab,
              )
              .map((run) => (
                <option key={run.id} value={run.id}>
                  {run.status}
                </option>
              ))}
          </datalist>
        </label>
        <label>
          Acquisition archive (JSON, up to 8 MiB)
          <input
            type="file"
            accept=".json,application/json"
            required
            disabled={pending}
            onChange={(event) => {
              reset();
              const next = event.target.files?.[0];
              if (next && (next.size === 0 || next.size > maxBytes)) {
                setError(
                  next.size === 0
                    ? "The archive is empty."
                    : "The archive exceeds 8 MiB.",
                );
                setFile(null);
              } else setFile(next ?? null);
            }}
          />
        </label>
        <label>
          Expected archive SHA-256 (optional)
          <input
            value={digest}
            disabled={pending}
            spellCheck={false}
            autoComplete="off"
            aria-invalid={!validDigest}
            onChange={(event) => {
              reset();
              setDigest(event.target.value);
            }}
          />
        </label>
        <button
          className="button primary"
          disabled={!online || !file || !validId || !validDigest || pending}
        >
          {pending ? "Reviewing…" : "Review acquisition"}
        </button>
      </form>
      {!online && (
        <p role="status">Connect to the backend to review saved evidence.</p>
      )}
      {id && !validId && <p>Enter a lowercase run UUID, including hyphens.</p>}
      {!validDigest && (
        <p>Enter all 64 hexadecimal digits of the expected SHA-256.</p>
      )}
      {error && <p role="alert">{error}</p>}
      {report && radio && (
        <div className="matrix-plan">
          <div role="status">
            <strong>Capture {finding(report.capture_state)}</strong>
            <p>
              {radio.valid_rx_intervals} eligible command-to-RX-done intervals ·{" "}
              {radio.valid_application_intervals} eligible
              command-to-application-acceptance intervals · {rows.length} frame
              observations
            </p>
            {report.reason && <p>{finding(report.reason)}</p>}
          </div>
          <details>
            <summary>Evidence and physical prerequisites</summary>
            <p>
              Input archive SHA-256 <code>{report.archive_sha256}</code>
            </p>
            <p>
              Paired capture SHA-256 <code>{report.capture_sha256}</code>
            </p>
            <p>
              {report.instrument_evidence_sha256 ? (
                <>
                  Instrument file matched the declared bounds SHA-256{" "}
                  <code>{report.instrument_evidence_sha256}</code>
                </>
              ) : (
                "Instrument evidence is missing."
              )}
            </p>
            <p>
              Hardware qualification requires attended checks of wiring,
              instrument resolution and capture skew under the declared load.
              Waveform arrival time remains unavailable.
            </p>
          </details>
          {rows.length > 0 && (
            <div style={{ overflowX: "auto" }}>
              <table>
                <caption>
                  {radio.sender} → {radio.receiver} · Node-clock software phases
                </caption>
                <thead>
                  <tr>
                    <th scope="col">Fragment / frame</th>
                    <th scope="col">Command to RX done</th>
                    <th scope="col">Command to application acceptance</th>
                    <th scope="col">Uncertainty</th>
                    <th scope="col">Finding</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.slice(offset, offset + pageSize).map((row) => {
                    const value = row.projection;
                    return (
                      <tr key={row.fragment_index}>
                        <th scope="row">
                          {row.fragment_index} /{" "}
                          {row.frame_seq ?? "Unavailable"}
                        </th>
                        <td>
                          {microseconds(
                            value.valid ? value.tx_command_to_rx_done_us : null,
                          )}
                        </td>
                        <td>
                          {microseconds(
                            value.tx_command_to_application_accept_us,
                          )}
                        </td>
                        <td>{microseconds(value.uncertainty_us)}</td>
                        <td>
                          {value.reason
                            ? finding(value.reason)
                            : value.valid
                              ? "Eligible RX interval"
                              : "Unavailable"}
                          {row.application_phase_reason && (
                            <> · {finding(row.application_phase_reason)}</>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
          {rows.length > pageSize && (
            <div className="matrix-pagination">
              <button
                className="button secondary"
                disabled={page === 0}
                onClick={() => setPage(page - 1)}
              >
                Previous frames
              </button>
              <span>
                {offset + 1}–{Math.min(offset + pageSize, rows.length)} of{" "}
                {rows.length}
              </span>
              <button
                className="button secondary"
                disabled={offset + pageSize >= rows.length}
                onClick={() => setPage(page + 1)}
              >
                Next frames
              </button>
            </div>
          )}
          <button className="button secondary" onClick={download}>
            Download acquisition report
          </button>
        </div>
      )}
    </section>
  );
}
