import { useState } from "react";

type Stage = {
  stage: string;
  status: string;
  duration_us: number | null;
  time_basis: string | null;
  sample_rate_hz: number | null;
  samples_completed: number | null;
  frames_completed: number | null;
  underflows: number | null;
  overflows: number | null;
  error_code: string | null;
  cleanup_confirmed: boolean | null;
  memory: object | null;
  reason: string | null;
};

type Projection = {
  status: string;
  stages: Stage[];
  artifacts: { name: string; bytes: number; sha256: string; url: string }[];
  capture_quality: object | null;
  resources: object | null;
  cancel_latency_ms: number | null;
  instrument: { sample_rate_hz: number | null; onset_us: number | null };
  reasons: string[];
};

type Props = {
  runId: string;
  caseId: string;
  request: (path: string) => Promise<unknown>;
  online: boolean;
  pending: boolean;
};

const label = (text: string) => text.replaceAll("_", " ");
const measured = (value: number | null, unit: string) =>
  value === null ? "Unavailable" : value.toLocaleString() + " " + unit;

function Measures({ title, data }: { title: string; data: object | null }) {
  return (
    data && (
      <details>
        <summary>{title}</summary>
        <pre>{JSON.stringify(data, null, 2)}</pre>
      </details>
    )
  );
}

export default function ProcedureAudioEvidence({
  runId,
  caseId,
  request,
  online,
  pending,
}: Props) {
  const [report, setReport] = useState<Projection | null>(null);
  const [working, setWorking] = useState(false);
  const [unavailable, setUnavailable] = useState(false);

  async function inspect() {
    if (!online || pending || working) return;
    setWorking(true);
    setUnavailable(false);
    setReport(null);
    try {
      const path =
        "/api/procedures/runs/" +
        encodeURIComponent(runId) +
        "/audio-evidence?case_id=" +
        encodeURIComponent(caseId);
      const result = (await request(path)) as Projection | null;
      setReport(result);
      setUnavailable(!result);
    } catch {
      setUnavailable(true);
    } finally {
      setWorking(false);
    }
  }

  return (
    <section aria-label="Saved local audio evidence">
      <button
        type="button"
        className="button secondary"
        disabled={!online || pending || working}
        onClick={() => void inspect()}
      >
        {working ? "Inspecting audio evidence…" : "Inspect audio evidence"}
      </button>
      {unavailable && (
        <p role="status">Could not load the saved audio evidence.</p>
      )}
      {report && (
        <>
          <p role="status">Saved measurements · {label(report.status)}</p>
          <dl>
            {report.stages.map((stage) => (
              <div key={stage.stage}>
                <dt>
                  {label(stage.stage)} · {label(stage.status)}
                </dt>
                <dd>
                  Duration {measured(stage.duration_us, "µs")}
                  {stage.time_basis && " · " + label(stage.time_basis)}
                </dd>
                <dd>
                  {measured(stage.samples_completed, "samples")} ·{" "}
                  {measured(stage.frames_completed, "frames")} ·{" "}
                  {measured(stage.sample_rate_hz, "Hz reported")}
                </dd>
                <dd>
                  Underflows {measured(stage.underflows, "")} · Overflows{" "}
                  {measured(stage.overflows, "")} · Cleanup{" "}
                  {stage.cleanup_confirmed === null
                    ? "unavailable"
                    : stage.cleanup_confirmed
                      ? "confirmed"
                      : "unconfirmed"}
                </dd>
                {stage.error_code && <dd>{stage.error_code}</dd>}
                {stage.reason && <dd>{stage.reason}</dd>}
                {stage.memory && (
                  <dd>
                    <Measures
                      title="Decode resource measurements"
                      data={stage.memory}
                    />
                  </dd>
                )}
              </div>
            ))}
          </dl>
          <Measures
            title="Recorded capture quality"
            data={report.capture_quality}
          />
          <Measures
            title="Idle snapshots around recovery"
            data={report.resources}
          />
          {report.cancel_latency_ms !== null && (
            <p>
              Recorded cancellation latency{" "}
              {measured(report.cancel_latency_ms, "ms")}
            </p>
          )}
          <p>
            Instrument sample rate{" "}
            {measured(report.instrument.sample_rate_hz, "Hz")} · Acoustic onset{" "}
            {measured(report.instrument.onset_us, "µs")}
          </p>
          {report.artifacts.length > 0 && (
            <ul>
              {report.artifacts.map((artifact) => (
                <li key={artifact.name}>
                  <a href={artifact.url}>{artifact.name}</a> ·{" "}
                  {artifact.bytes.toLocaleString()} bytes
                  <br />
                  <code>SHA-256 {artifact.sha256}</code>
                </li>
              ))}
            </ul>
          )}
          {report.reasons.length > 0 && (
            <ul>
              {report.reasons.map((reason) => (
                <li key={reason}>{reason}</li>
              ))}
            </ul>
          )}
        </>
      )}
    </section>
  );
}
