import { useEffect, useRef, useState } from "react";

type Archive = {
  run_id: string;
  manifest_sha256: string;
  wire_sha256: string;
  source_sha256: string;
};

type Review = {
  outcome: "pass" | "fail" | "inconclusive";
  finding?: string;
  trial_id?: string;
  controls?: Partial<
    Record<"before" | "after", { verified_delivery: boolean }>
  >;
  receiver?: {
    role?: "A" | "B";
    crc_valid_arrival?: boolean;
    arrival_event_seq?: number;
    rejection_event_seq?: number;
    summary_accepted_fragments?: number;
    rejection_stage?: string;
    rejection_reason?: string;
    summary_application_deliveries?: number;
  };
  archives?: Partial<Record<"before" | "fault" | "after", Archive>>;
  hardware_qualified: false;
};

const findings: Record<string, string> = {
  three_linked_radio_archives:
    "One or more original radio archives are unavailable.",
  procedure_manifest:
    "The saved case archive did not pass its integrity check.",
  radio_manifest: "A linked radio archive did not pass its integrity check.",
  original_radio_files:
    "A saved radio file differs from the original case evidence.",
  retained_trial_link:
    "The saved case lacks a complete link to the original radio runs.",
  retained_receiver_arrival: "The matching receiver arrival is unavailable.",
  retained_receiver_decision: "The receiver decision is unavailable.",
  matched_authentication_rejection:
    "The archive did not verify a matching authentication rejection.",
  matched_controls_and_cleanup:
    "The matched controls or their cleanup could not be verified.",
  positive_control_payload_and_delivery:
    "A control’s delivery or recovered bytes could not be verified.",
  unexpected_receiver_acceptance_or_delivery:
    "The receiver evidence records unexpected acceptance or delivery.",
};

const archives = [
  ["before", "Before control"],
  ["fault", "Observed case"],
  ["after", "After control"],
] as const;

type BundleReview = Review & {
  format: "sec02_attended_bundle_v1";
  bundle_sha256: string;
  procedure_id: string;
  case_id: string;
  group: "C1" | "C2";
  direction: "A_TO_B" | "B_TO_A";
  trial_id: string;
  originals: Record<
    (typeof archives)[number][0],
    {
      run_id: string;
      archive_sha256: string;
    }
  >;
};

const digestPattern = /^[a-f0-9]{64}$/;
const uuidPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const maxBundleBytes = 16 * 1024 * 1024;
const attendedEndpoint = "/api/procedures/sec-02/evaluate-saved";

const outcomes = { pass: "Pass", fail: "Fail", inconclusive: "Inconclusive" };

function controlLabel(verified?: boolean) {
  if (verified == null) return "Unavailable";
  return verified ? "Delivery verified" : "Delivery unverified";
}

export default function ProcedureSavedRejection({
  runPath,
  caseId,
  request,
  online,
  pending,
}: {
  runPath: string;
  caseId: string;
  request: (path: string, options?: RequestInit) => Promise<unknown>;
  online: boolean;
  pending: boolean;
}) {
  const [review, setReview] = useState<Review | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");

  async function inspect() {
    setWorking(true);
    setReview(null);
    setError("");
    try {
      const result = (await request(
        `${runPath}/sec02-saved-rejection?case_id=${encodeURIComponent(caseId)}`,
      )) as Review | null;
      if (
        !result ||
        !Object.hasOwn(outcomes, result.outcome) ||
        result.hardware_qualified !== false
      ) {
        setError("The saved rejection assessment is unavailable.");
        return;
      }
      setReview(result);
    } catch {
      setError("The saved rejection assessment is unavailable.");
    } finally {
      setWorking(false);
    }
  }

  return (
    <section aria-label="Saved SEC-02 rejection evidence" aria-busy={working}>
      <button
        type="button"
        className="button secondary"
        disabled={!online || pending || working}
        onClick={() => void inspect()}
      >
        {working
          ? "Reviewing saved evidence…"
          : "Review saved rejection evidence"}
      </button>
      {error && <p role="alert">{error}</p>}
      {review && <RejectionReview review={review} />}
    </section>
  );
}

function RejectionReview({
  review,
  imported,
}: {
  review: Review;
  imported?: BundleReview;
}) {
  const receiver = review.receiver;
  return (
    <>
      <p role="status">
        Saved rejection assessment · {outcomes[review.outcome]}
      </p>
      {review.finding && (
        <p>
          {findings[review.finding] ??
            "The saved case evidence could not be fully verified."}
        </p>
      )}
      <dl>
        {review.trial_id && (
          <>
            <dt>Original matched trial</dt>
            <dd>
              <code>{review.trial_id}</code>
            </dd>
          </>
        )}
        {receiver?.role && (
          <>
            <dt>Receiver</dt>
            <dd>Node {receiver.role}</dd>
          </>
        )}
        <dt>Before control</dt>
        <dd>{controlLabel(review.controls?.before?.verified_delivery)}</dd>
        <dt>After control</dt>
        <dd>{controlLabel(review.controls?.after?.verified_delivery)}</dd>
        <dt>CRC-valid receiver arrival</dt>
        <dd>
          {receiver?.crc_valid_arrival == null
            ? "Unavailable"
            : receiver.crc_valid_arrival
              ? "Verified"
              : "Unverified"}
        </dd>
        <dt>Receiver rejection stage</dt>
        <dd>{receiver?.rejection_stage ?? "Unavailable"}</dd>
        <dt>Receiver rejection reason</dt>
        <dd>
          {receiver?.rejection_reason?.replaceAll("_", " ") ?? "Unavailable"}
        </dd>
        <dt>Receiver arrival and rejection events</dt>
        <dd>
          {receiver?.arrival_event_seq != null &&
          receiver.rejection_event_seq != null
            ? `${receiver.arrival_event_seq} and ${receiver.rejection_event_seq}`
            : "Unavailable"}
        </dd>
        <dt>Receiver accepted fragments</dt>
        <dd>{receiver?.summary_accepted_fragments ?? "Unavailable"}</dd>
        <dt>Receiver application deliveries</dt>
        <dd>{receiver?.summary_application_deliveries ?? "Unavailable"}</dd>
      </dl>
      <details className="radio-settings">
        <summary>Original radio archive hashes</summary>
        <dl>
          {archives.map(([stage, label]) => {
            const archive = review.archives?.[stage];
            const original = imported?.originals[stage];
            return (
              <div key={stage}>
                <dt>{label}</dt>
                <dd>
                  {original && (
                    <>
                      Run <code>{original.run_id}</code>
                      <br />
                      Original ZIP SHA-256{" "}
                      <code>{original.archive_sha256}</code>
                      <br />
                    </>
                  )}
                  {archive ? (
                    <>
                      {!imported && archive.run_id && (
                        <>
                          <a
                            href={`/api/radio/runs/${encodeURIComponent(archive.run_id)}/export`}
                          >
                            Download original radio ZIP
                          </a>
                          <br />
                          Run <code>{archive.run_id}</code>
                          <br />
                        </>
                      )}
                      Manifest SHA-256 <code>{archive.manifest_sha256}</code>
                      <br />
                      Wire SHA-256 <code>{archive.wire_sha256}</code>
                      {archive.source_sha256 && (
                        <>
                          <br />
                          Source SHA-256 <code>{archive.source_sha256}</code>
                        </>
                      )}
                    </>
                  ) : (
                    "Archive assessment unavailable"
                  )}
                </dd>
              </div>
            );
          })}
        </dl>
      </details>
    </>
  );
}

async function hashBytes(bytes: ArrayBuffer) {
  if (!globalThis.crypto?.subtle) {
    throw new Error("SHA-256 verification is unavailable on this connection.");
  }
  return Array.from(
    new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
    (value) => value.toString(16).padStart(2, "0"),
  ).join("");
}

export function AttendedSec02Review({ online }: { online: boolean }) {
  const [file, setFile] = useState<File | null>(null);
  const [expectedDigest, setExpectedDigest] = useState("");
  const [error, setError] = useState("");
  const [working, setWorking] = useState(false);
  const [result, setResult] = useState<{
    review: BundleReview;
    bytes: ArrayBuffer;
    original: File;
  } | null>(null);
  const inFlight = useRef<AbortController | null>(null);
  useEffect(() => () => inFlight.current?.abort(), []);
  const expected = expectedDigest.trim().toLowerCase();
  const validDigest = !expected || digestPattern.test(expected);

  async function inspect() {
    if (!online || !file || !validDigest || inFlight.current) return;
    const controller = new AbortController();
    inFlight.current = controller;
    setWorking(true);
    setError("");
    setResult(null);
    try {
      const uploadedDigest = await hashBytes(await file.arrayBuffer());
      if (controller.signal.aborted) return;
      if (expected && uploadedDigest !== expected) {
        throw new Error(
          "The selected bundle differs from the expected SHA-256.",
        );
      }
      const response = await fetch(
        `${attendedEndpoint}?expected_bundle_sha256=${uploadedDigest}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/zip" },
          body: file,
          signal: controller.signal,
        },
      );
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(
          typeof body?.detail === "string"
            ? body.detail
            : `Bundle review failed (HTTP ${response.status}).`,
        );
      }
      const bytes = await response.arrayBuffer();
      const digest = await hashBytes(bytes);
      if (digest !== response.headers.get("X-Content-SHA256")) {
        throw new Error("The review response failed its SHA-256 check.");
      }
      const review: BundleReview = JSON.parse(new TextDecoder().decode(bytes));
      if (
        review?.format !== "sec02_attended_bundle_v1" ||
        !Object.hasOwn(outcomes, review.outcome) ||
        review.hardware_qualified !== false ||
        review.bundle_sha256 !== uploadedDigest ||
        !uuidPattern.test(review.procedure_id) ||
        !uuidPattern.test(review.trial_id) ||
        !archives.every(([stage]) => {
          const original = review.originals?.[stage];
          return (
            original &&
            uuidPattern.test(original.run_id) &&
            digestPattern.test(original.archive_sha256)
          );
        })
      ) {
        throw new Error("The backend returned an unexpected SEC-02 review.");
      }
      if (!controller.signal.aborted)
        setResult({ review, bytes, original: file });
    } catch (failure) {
      if (!controller.signal.aborted) {
        setError(
          failure instanceof Error ? failure.message : "Bundle review failed.",
        );
      }
    } finally {
      inFlight.current = null;
      if (!controller.signal.aborted) setWorking(false);
    }
  }

  function download(kind: "review" | "original") {
    if (!result) return;
    const shortDigest = result.review.bundle_sha256.slice(0, 12);
    const blob =
      kind === "review"
        ? new Blob([result.bytes], { type: "application/json" })
        : result.original;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download =
      kind === "review"
        ? `sec02-review-${shortDigest}.json`
        : `sec02-attended-${shortDigest}.zip`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  return (
    <section
      className="panel physical-check"
      aria-label="SEC-02 attended evidence"
    >
      <h3>Review attended SEC-02 evidence</h3>
      <details className="radio-settings">
        <summary>Bundle contents</summary>
        <p>
          Include one selected-case <code>procedure.zip</code> and its three
          original radio archives named <code>before.zip</code>,{" "}
          <code>fault.zip</code>, and <code>after.zip</code>.
        </p>
        <p>
          Include a <code>manifest.json</code> with format{" "}
          <code>sec02_attended_bundle_v1</code>, the original{" "}
          <code>procedure_id</code>, <code>case_id</code>, and{" "}
          <code>trial_id</code>, and a <code>members_sha256</code> map of the
          four ZIP names to their SHA-256 digests.
        </p>
      </details>
      <form
        className="physical-controls"
        onSubmit={(event) => {
          event.preventDefault();
          void inspect();
        }}
      >
        <label>
          Sealed SEC-02 bundle (ZIP, up to 16 MiB)
          <input
            type="file"
            accept=".zip,application/zip"
            required
            disabled={working}
            onChange={(event) => {
              const selected = event.target.files?.[0] ?? null;
              const invalid =
                selected &&
                (selected.size === 0 || selected.size > maxBundleBytes);
              setFile(invalid ? null : selected);
              setResult(null);
              setError(
                invalid ? "Select a nonempty SEC-02 bundle up to 16 MiB." : "",
              );
            }}
          />
        </label>
        <label>
          Expected bundle SHA-256 (optional)
          <input
            value={expectedDigest}
            disabled={working}
            aria-invalid={!validDigest}
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => {
              setExpectedDigest(event.target.value);
              setResult(null);
              setError("");
            }}
          />
        </label>
        <button
          className="button primary"
          disabled={!online || !file || !validDigest || working}
        >
          {working ? "Reviewing bundle…" : "Review attended bundle"}
        </button>
      </form>
      {!validDigest && <p>Enter the full 64-digit SHA-256 digest.</p>}
      {error && <p role="alert">{error}</p>}
      {result && (
        <>
          <p>
            {result.review.case_id} ·{" "}
            {result.review.direction.replace("_TO_", " → ")} · Physical
            qualification pending
          </p>
          <p>
            Original procedure <code>{result.review.procedure_id}</code>
          </p>
          <p>
            Retained bundle SHA-256 <code>{result.review.bundle_sha256}</code>
          </p>
          <RejectionReview review={result.review} imported={result.review} />
          <div className="radio-actions">
            <button
              type="button"
              className="button secondary"
              onClick={() => download("review")}
            >
              Download assessment JSON
            </button>
            <button
              type="button"
              className="button secondary"
              onClick={() => download("original")}
            >
              Download submitted bundle
            </button>
          </div>
        </>
      )}
    </section>
  );
}
