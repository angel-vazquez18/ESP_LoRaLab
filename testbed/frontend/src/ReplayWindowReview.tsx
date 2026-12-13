import { useEffect, useRef, useState } from "react";

type Report = {
  outcome: "pass" | "fail" | "inconclusive";
  hardware_qualified: false;
  bundle_sha256: string;
  originals: unknown[];
  exclusions: { code: string; reason: string }[];
  case_identity?: {
    source_revision: string;
    direction: string;
    provenance?: string;
  };
  replay?: {
    later_sequences_before_replay: number;
    first_recovery_message_id: number;
  };
};

const MAX_BUNDLE_BYTES = 16 * 1024 * 1024;
const assessments = {
  pass: "Saved evidence passed",
  fail: "Saved evidence failed",
  inconclusive: "Saved evidence inconclusive",
};

export default function ReplayWindowReview({ online }: { online: boolean }) {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<{ report: Report; bytes: Blob } | null>(
    null,
  );
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function evaluate() {
    if (!online || !file || request.current) return;
    if (file.size === 0 || file.size > MAX_BUNDLE_BYTES) {
      setError("Select a nonempty SEC-03 JSON bundle up to 16 MiB.");
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    setResult(null);
    setError("");
    try {
      const response = await fetch("/api/procedures/sec-03/evaluate-saved", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: file,
        signal: controller.signal,
      });
      if (!response.ok) {
        const { detail } = await response.json();
        throw new Error(
          typeof detail === "string" ? detail : "Saved evidence review failed",
        );
      }
      const bytes = await response.blob();
      const report = JSON.parse(await bytes.text()) as Report;
      setResult({ bytes, report });
    } catch (failure) {
      if (!controller.signal.aborted) {
        setError(
          failure instanceof Error
            ? failure.message
            : "Saved evidence review failed",
        );
      }
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  function download() {
    if (!result) return;
    const url = URL.createObjectURL(result.bytes);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = `sec03-assessment-${result.report.bundle_sha256.slice(0, 12)}.json`;
    anchor.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return (
    <section
      className="panel physical-check"
      aria-label="Saved long-window replay assessment"
    >
      <h3>Saved long-window replay assessment</h3>
      <div className="physical-controls">
        <label>
          SEC-03 case bundle
          <input
            type="file"
            accept=".json,application/json"
            disabled={pending}
            onChange={(event) => {
              setFile(event.target.files?.[0] ?? null);
              setResult(null);
              setError("");
            }}
          />
        </label>
        <button
          className="button primary"
          disabled={!online || !file || pending}
          onClick={() => void evaluate()}
        >
          {pending ? "Assessing saved evidence…" : "Assess saved evidence"}
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {result && (
        <div>
          <p role="status">
            {assessments[result.report.outcome]} · Physical qualification
            pending
          </p>
          <dl>
            <dt>Bundle SHA-256</dt>
            <dd>
              <code>{result.report.bundle_sha256}</code>
            </dd>
            <dt>Verified originals</dt>
            <dd>{result.report.originals.length}</dd>
            {result.report.case_identity && (
              <>
                <dt>Direction and source revision</dt>
                <dd>
                  {result.report.case_identity.direction.replace("_TO_", " → ")}{" "}
                  · <code>{result.report.case_identity.source_revision}</code>
                </dd>
              </>
            )}
            {result.report.replay && (
              <>
                <dt>Advance before the recorded replay</dt>
                <dd>
                  {result.report.replay.later_sequences_before_replay} original
                  sequences
                </dd>
                <dt>First verified recovery message</dt>
                <dd>{result.report.replay.first_recovery_message_id}</dd>
              </>
            )}
          </dl>
          {!!result.report.exclusions.length && (
            <ul>
              {result.report.exclusions.map((item) => (
                <li key={item.code}>{item.reason}</li>
              ))}
            </ul>
          )}
          <button className="button secondary" onClick={download}>
            Export assessment (JSON)
          </button>
        </div>
      )}
    </section>
  );
}
