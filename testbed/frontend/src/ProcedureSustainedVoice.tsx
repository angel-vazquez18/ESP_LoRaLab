import { useEffect, useRef, useState } from "react";

type OptionalNumber = number | null;

export type SustainedProfile = {
  matched: boolean;
  unavailable: string[];
  source_trace?: {
    id: string;
    intervals: {
      startup: { produced_bytes: number };
      production: { produced_bytes: number };
      drain: {
        remaining_bytes: number;
        sent_bytes_after_boundary: OptionalNumber;
      };
    };
    totals: {
      frames_produced: number;
      produced_bytes: number;
      admitted_bytes: number;
      overflow_dropped_bytes: number;
    };
    queue_audit: { samples: number };
    capacity: {
      finding: string;
      cohort_source_rate_bps: OptionalNumber;
      queue_peak_reported_bytes: OptionalNumber;
      queue_peak_sampled_bytes: OptionalNumber;
      whole_backlog_growth_bytes: OptionalNumber;
    };
    delivery: {
      verified_messages: OptionalNumber;
      verified_bytes: OptionalNumber;
      rate_in_sender_window_bps: OptionalNumber;
      clock_reason: string | null;
    };
    sender_consumer?: {
      successful_queue_takes: number;
      sender_completed_messages: number;
      sender_failed_messages: number;
      sender_discarded_bytes: number;
      underflow: {
        availability: "unavailable";
        observed_count: null;
        reason: string;
      };
      observed_starvation?: {
        trace_complete: boolean;
        windows: Record<
          string,
          {
            observed_episode_starts: number | null;
            confirmed_onsets: number;
            availability: string;
            reason: string | null;
            continued_empty_witness_ordinals: number[];
          }
        >;
      } | null;
      sample_counts_by_phase: Record<
        "startup" | "assessment" | "drain_and_terminal",
        {
          samples: number;
          ready_message_present: number;
          no_ready_message_with_active_payload: number;
          no_ready_message_or_active_payload: number;
        }
      >;
    };
    rf_local: {
      production_end_to_sender_terminal_us: number;
      sender_data_attempts: number;
      receiver_ack_attempts: number;
    };
  } | null;
};

function quantity(value: OptionalNumber, unit = "") {
  return value == null
    ? "Unavailable"
    : `${value.toLocaleString()}${unit ? ` ${unit}` : ""}`;
}

type WindowReview = { runId: string; caseId: string; online?: boolean };

type WindowReport = {
  procedure_id: string;
  case_id: string;
  archive_sha256?: string;
  receiver_window_receipt_sha256?: string;
  receiver_demand?: {
    state: "verified" | "partial" | "unavailable";
    reason: string | null;
    confirmed_underflows_lower_bound?: OptionalNumber;
  };
  receiver_underflow?: OptionalNumber;
  receiver_queue_occupancy?:
    | {
        message_id: number;
        receiver_uptime_us: number;
        ready_messages: number;
        ready_bytes: number;
      }[]
    | null;
  availability: "available" | "unavailable";
  reason: string | null;
  hardware_validated: false;
  assessment_eligible?: boolean;
  assessment_ineligibility_reason?: string;
  calibration_provenance?: {
    source: string | null;
    archive_verified: boolean;
  };
  coverage?: {
    uncovered_reference_intervals_us: unknown[];
  };
  finite_throughput_assessment?: {
    finding: "feasible" | "infeasible" | "inconclusive";
  };
  delivery: {
    assessment_duration_us: number;
    messages_lower: number;
    messages_upper: number;
    useful_bytes_lower: number;
    useful_bytes_upper: number;
    rate_lower_bps: number;
    rate_upper_bps: number;
  } | null;
  arrivals: {
    message_id: number;
    uncertainty_us: number | null;
    classification: string;
    classification_basis?: "same_receiver_clock_order";
    bracketing_message_ids?: number[];
  }[];
};

const maxArchiveBytes = 8 * 1024 * 1024;

async function sha256(bytes: ArrayBuffer) {
  if (!globalThis.crypto?.subtle) {
    throw new Error("SHA-256 verification is unavailable on this connection.");
  }
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(hash, (value) => value.toString(16).padStart(2, "0")).join(
    "",
  );
}

function bounds(lower: number, upper: number, unit = "") {
  return lower === upper
    ? quantity(lower, unit)
    : `${quantity(lower)}–${quantity(upper, unit)}`;
}

function CalibratedDeliveryReview({
  runId,
  caseId,
  online = true,
}: WindowReview) {
  const [file, setFile] = useState<File | null>(null);
  const [uploadSha, setUploadSha] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState<{
    report: WindowReport;
    bytes: ArrayBuffer;
    sha: string;
  } | null>(null);
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function review(action: "saved" | "upload") {
    const archive = action === "upload" ? file : null;
    if (!online || (action === "upload" && !archive) || request.current) return;
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    setUploadSha("");
    setResult(null);
    setError("");
    try {
      const original = archive ? await archive.arrayBuffer() : undefined;
      const expected = original ? await sha256(original) : undefined;
      if (controller.signal.aborted) return;
      if (expected) setUploadSha(expected);
      const query = new URLSearchParams({ case_id: caseId });
      if (expected) query.set("expected_archive_sha256", expected);
      const response = await fetch(
        `/api/procedures/runs/${encodeURIComponent(runId)}/voice-delivery-window?${query}`,
        {
          method: original ? "POST" : "GET",
          headers: original
            ? { "Content-Type": "application/json" }
            : undefined,
          body: original,
          signal: controller.signal,
        },
      );
      if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(
          typeof body?.detail === "string"
            ? body.detail
            : `Review failed (HTTP ${response.status}).`,
        );
      }
      const bytes = await response.arrayBuffer();
      const digest = await sha256(bytes);
      if (digest !== response.headers.get("X-Content-SHA256")) {
        throw new Error("The review response failed its SHA-256 check.");
      }
      const report: WindowReport = JSON.parse(new TextDecoder().decode(bytes));
      if (
        report?.procedure_id !== runId ||
        report.case_id !== caseId ||
        report.hardware_validated !== false ||
        !Array.isArray(report.arrivals) ||
        (expected !== undefined &&
          report.archive_sha256 !== undefined &&
          report.archive_sha256 !== expected) ||
        (expected !== undefined && report.assessment_eligible === true) ||
        (report.availability === "available"
          ? !report.archive_sha256 || !report.delivery
          : report.availability !== "unavailable" || report.delivery !== null)
      ) {
        throw new Error(
          "The verified response does not match this case or acquisition.",
        );
      }
      if (!controller.signal.aborted) setResult({ report, bytes, sha: digest });
    } catch (cause) {
      if (!controller.signal.aborted) {
        setError(
          cause instanceof Error
            ? cause.message
            : "Delivery window review failed.",
        );
      }
    } finally {
      request.current = null;
      if (!controller.signal.aborted) setPending(false);
    }
  }

  function download() {
    if (!result) return;
    const url = URL.createObjectURL(
      new Blob([result.bytes], { type: "application/json" }),
    );
    const link = document.createElement("a");
    link.href = url;
    link.download = `voice03-${caseId.replace(/[^a-zA-Z0-9_-]/g, "-")}-${result.sha.slice(0, 12)}.json`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  const report = result?.report;
  const delivery = report?.delivery;
  const receiverDemand = report?.receiver_demand;
  const receiverQueue = report?.receiver_queue_occupancy;
  return (
    <section aria-label="Calibrated receiver delivery">
      <h4>Review calibrated receiver delivery</h4>
      <p>
        Case <code>{caseId}</code>
      </p>
      <button
        type="button"
        className="button secondary"
        disabled={!online || pending}
        onClick={() => void review("saved")}
      >
        Review trusted saved window
      </button>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void review("upload");
        }}
      >
        <label>
          Sealed TIME-02 acquisition archive (JSON, up to 8 MiB)
          <input
            type="file"
            accept=".json,application/json"
            required
            disabled={pending}
            onChange={(event) => {
              const selected = event.target.files?.[0];
              const error =
                selected?.size === 0
                  ? "The archive is empty."
                  : selected && selected.size > maxArchiveBytes
                    ? "The archive exceeds 8 MiB."
                    : "";
              setFile(error ? null : (selected ?? null));
              setError(error);
              setResult(null);
              setUploadSha("");
            }}
          />
        </label>
        <button
          className="button secondary"
          disabled={!online || !file || pending}
        >
          {pending ? "Reviewing…" : "Preview uploaded archive"}
        </button>
      </form>
      {error && <p role="alert">{error}</p>}
      {uploadSha && (
        <p>
          Upload SHA-256 <code>{uploadSha}</code>
        </p>
      )}
      {result && report && (
        <>
          <p role="status">
            {delivery
              ? report.calibration_provenance?.source ===
                "operator_supplied_archive"
                ? "Uploaded delivery window previewed."
                : "Saved delivery window reviewed."
              : "Calibrated delivery unavailable."}
            {report.reason && ` ${report.reason.replaceAll("_", " ")}.`}
          </p>
          {report.calibration_provenance?.source ===
            "operator_supplied_archive" && (
            <p>
              Operator-supplied archive ·{" "}
              {report.calibration_provenance.archive_verified
                ? "archive integrity verified"
                : "archive integrity unverified"}
            </p>
          )}
          {report.assessment_eligible === false && (
            <p>
              This review is ineligible for procedure assessment.
              {report.assessment_ineligibility_reason ===
                "missing_trusted_receiver_window_receipt" &&
                " A trusted receiver-window receipt is required."}
            </p>
          )}
          {report.assessment_eligible === true && (
            <p>Trusted receipt verified for this procedure case.</p>
          )}
          {report.receiver_window_receipt_sha256 && (
            <p>
              Receiver-window receipt SHA-256{" "}
              <code>{report.receiver_window_receipt_sha256}</code>
            </p>
          )}
          <section aria-label="Receiver demand observations">
            <h5>Receiver demand observations</h5>
            <p>
              Receiver demand · {receiverDemand?.state ?? "unavailable"}
              {receiverDemand?.reason &&
                ` · ${receiverDemand.reason.replaceAll("_", " ")}`}
            </p>
            <dl>
              <div>
                <dt>Receiver read underflows</dt>
                <dd>{quantity(report.receiver_underflow ?? null)}</dd>
              </div>
              {receiverDemand?.state === "partial" &&
                receiverDemand.confirmed_underflows_lower_bound != null && (
                  <div>
                    <dt>Confirmed receiver underflows (lower bound)</dt>
                    <dd>
                      {quantity(
                        receiverDemand.confirmed_underflows_lower_bound,
                      )}
                    </dd>
                  </div>
                )}
            </dl>
            {receiverQueue == null ? (
              <p>Receiver queue occupancy samples unavailable.</p>
            ) : receiverQueue.length === 0 ? (
              <p>No receiver queue occupancy samples retained.</p>
            ) : (
              <details>
                <summary>
                  Retained receiver archive · {quantity(receiverQueue.length)}{" "}
                  samples
                </summary>
                <p>
                  Published, unconsumed archive slots at individual receiver
                  reads, including slots whose scheduled demand has expired.
                  These are retained bytes, not a future-playout queue.
                </p>
                <div className="table-scroll">
                  <table>
                    <caption>Retained receiver archive samples by read</caption>
                    <thead>
                      <tr>
                        <th scope="col">Requested message</th>
                        <th scope="col">Receiver uptime (µs)</th>
                        <th scope="col">Retained unconsumed messages</th>
                        <th scope="col">Retained bytes</th>
                      </tr>
                    </thead>
                    <tbody>
                      {receiverQueue.map((row) => (
                        <tr key={row.message_id}>
                          <th scope="row">{quantity(row.message_id)}</th>
                          <td>{quantity(row.receiver_uptime_us)}</td>
                          <td>{quantity(row.ready_messages)}</td>
                          <td>{quantity(row.ready_bytes)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            )}
          </section>
          {report.finite_throughput_assessment && (
            <p>
              Finite delivery finding ·{" "}
              {report.finite_throughput_assessment.finding}
            </p>
          )}
          {report.coverage &&
            report.coverage.uncovered_reference_intervals_us.length > 0 && (
              <p>
                Uncovered clock handoffs ·{" "}
                {report.coverage.uncovered_reference_intervals_us.length}
              </p>
            )}
          {report.assessment_ineligibility_reason &&
            report.assessment_ineligibility_reason !== report.reason &&
            report.assessment_ineligibility_reason !==
              "missing_trusted_receiver_window_receipt" && (
              <p>
                {report.assessment_ineligibility_reason.replaceAll("_", " ")}
              </p>
            )}
          {delivery && (
            <>
              <dl>
                <div>
                  <dt>Sender assessment interval</dt>
                  <dd>3 s to 60 s, excluding 60 s</dd>
                </div>
                <div>
                  <dt>In-window receiver messages</dt>
                  <dd>
                    {bounds(delivery.messages_lower, delivery.messages_upper)}
                  </dd>
                </div>
                <div>
                  <dt>In-window useful delivery</dt>
                  <dd>
                    {bounds(
                      delivery.useful_bytes_lower,
                      delivery.useful_bytes_upper,
                      "B",
                    )}
                  </dd>
                </div>
                <div>
                  <dt>In-window useful delivery rate</dt>
                  <dd>
                    {bounds(
                      delivery.rate_lower_bps,
                      delivery.rate_upper_bps,
                      "bit/s",
                    )}
                  </dd>
                </div>
              </dl>
              {report.arrivals.length > 0 && (
                <details>
                  <summary>Receiver completion observations</summary>
                  <ul>
                    {report.arrivals.map((row) => (
                      <li key={row.message_id}>
                        Message {row.message_id} ·{" "}
                        {row.classification.replaceAll("_", " ")} ·{" "}
                        {row.classification_basis ===
                        "same_receiver_clock_order"
                          ? `Receiver order between messages ${row.bracketing_message_ids?.join(" and ")}. Cross-clock timestamp unavailable.`
                          : `±${quantity(row.uncertainty_us, "µs")}`}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </>
          )}
          <p>
            Review SHA-256 <code>{result.sha}</code>
          </p>
          <button type="button" className="button secondary" onClick={download}>
            Download verified review JSON
          </button>
        </>
      )}
    </section>
  );
}

export default function ProcedureSustainedVoice({
  profile,
  rawCaseExport,
  windowReview,
}: {
  profile: SustainedProfile;
  rawCaseExport?: string;
  windowReview?: WindowReview;
}) {
  const trace = profile.source_trace;
  if (!profile.matched || !trace) {
    return (
      <>
        <p>
          Bound encoded-source evidence unavailable
          {profile.unavailable.length
            ? ` · ${profile.unavailable.map((field) => field.replaceAll("_", " ")).join(" · ")}`
            : ""}
          .
        </p>
        {rawCaseExport && (
          <a href={rawCaseExport}>Export retained case evidence</a>
        )}
      </>
    );
  }
  const {
    totals,
    intervals,
    capacity,
    delivery,
    queue_audit,
    rf_local,
    sender_consumer,
  } = trace;
  const facts = [
    ["Produced frames", quantity(totals.frames_produced)],
    ["Produced payload", quantity(totals.produced_bytes, "B")],
    ["Admitted payload", quantity(totals.admitted_bytes, "B")],
    ["Overflow payload", quantity(totals.overflow_dropped_bytes, "B")],
    ["Startup payload", quantity(intervals.startup.produced_bytes, "B")],
    [
      "Assessment-window source payload",
      quantity(intervals.production.produced_bytes, "B"),
    ],
    [
      "Assessment-window source rate",
      quantity(capacity.cohort_source_rate_bps, "bit/s"),
    ],
    ["Queue observation count", quantity(queue_audit.samples)],
    [
      "Reported peak queue payload",
      quantity(capacity.queue_peak_reported_bytes, "B"),
    ],
    [
      "Sampled peak queue payload",
      quantity(capacity.queue_peak_sampled_bytes, "B"),
    ],
    [
      "Observed backlog change",
      quantity(capacity.whole_backlog_growth_bytes, "B"),
    ],
    [
      "Verified eventual receiver messages",
      quantity(delivery.verified_messages),
    ],
    [
      "Verified eventual receiver bytes",
      quantity(delivery.verified_bytes, "B"),
    ],
    ...(!windowReview
      ? [
          [
            "Verified delivery rate in the sender window",
            quantity(delivery.rate_in_sender_window_bps, "bit/s"),
          ],
        ]
      : []),
    ["Sender DATA attempts", quantity(rf_local.sender_data_attempts)],
    ["Receiver ACK attempts", quantity(rf_local.receiver_ack_attempts)],
    [
      "Sender drain duration",
      quantity(rf_local.production_end_to_sender_terminal_us, "µs"),
    ],
    [
      "Sender bytes transmitted during drain",
      quantity(intervals.drain.sent_bytes_after_boundary, "B"),
    ],
    ["Final queued payload", quantity(intervals.drain.remaining_bytes, "B")],
  ];
  return (
    <details className="radio-settings">
      <summary>Encoded source and verified delivery</summary>
      <p>Sender queue finding · {capacity.finding.replaceAll("_", " ")}</p>
      {!windowReview && delivery.clock_reason && <p>{delivery.clock_reason}</p>}
      <dl>
        {facts.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      <details>
        <summary>Sender consumer observations</summary>
        {sender_consumer?.observed_starvation ? (
          <>
            <p>
              An episode starts when the RF sender requests a message and the
              queue has none ready. A successful take ends it.
            </p>
            <dl>
              {Object.entries(sender_consumer.observed_starvation.windows).map(
                ([phase, window]) => (
                  <div key={phase}>
                    <dt>{phase} episode starts</dt>
                    <dd>
                      {window.observed_episode_starts ?? "Unavailable"}
                      {window.observed_episode_starts == null &&
                        window.confirmed_onsets > 0 &&
                        ` · at least ${window.confirmed_onsets} observed`}
                      {window.reason &&
                        ` · ${window.reason.replaceAll("_", " ")}`}
                      {window.continued_empty_witness_ordinals.length > 0 &&
                        ` · ${window.continued_empty_witness_ordinals.length} continued-empty observations`}
                    </dd>
                  </div>
                ),
              )}
            </dl>
          </>
        ) : (
          <p>
            Sender empty-pull episodes unavailable.
            {sender_consumer && ` ${sender_consumer.underflow.reason}`}
          </p>
        )}
        {sender_consumer && (
          <>
            <dl>
              <div>
                <dt>Successful queue takes</dt>
                <dd>{quantity(sender_consumer.successful_queue_takes)}</dd>
              </div>
              <div>
                <dt>Sender completed messages</dt>
                <dd>{quantity(sender_consumer.sender_completed_messages)}</dd>
              </div>
              <div>
                <dt>Sender failed messages</dt>
                <dd>{quantity(sender_consumer.sender_failed_messages)}</dd>
              </div>
              <div>
                <dt>Sender-discarded payload</dt>
                <dd>{quantity(sender_consumer.sender_discarded_bytes, "B")}</dd>
              </div>
            </dl>
            <table>
              <caption>Observed sender queue snapshots</caption>
              <thead>
                <tr>
                  <th scope="col">Phase</th>
                  <th scope="col">Snapshots</th>
                  <th scope="col">Ready message present</th>
                  <th scope="col">None ready, active payload present</th>
                  <th scope="col">None ready or active</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(sender_consumer.sample_counts_by_phase).map(
                  ([phase, counts]) => (
                    <tr key={phase}>
                      <th scope="row">{phase.replaceAll("_", " ")}</th>
                      <td>{quantity(counts.samples)}</td>
                      <td>{quantity(counts.ready_message_present)}</td>
                      <td>
                        {quantity(counts.no_ready_message_with_active_payload)}
                      </td>
                      <td>
                        {quantity(counts.no_ready_message_or_active_payload)}
                      </td>
                    </tr>
                  ),
                )}
              </tbody>
            </table>
          </>
        )}
      </details>
      <a
        href={`/api/workload-assessments/${encodeURIComponent(trace.id)}/export`}
      >
        Export source and queue evidence
      </a>
      {windowReview && (
        <CalibratedDeliveryReview
          key={`${windowReview.runId}:${windowReview.caseId}`}
          {...windowReview}
        />
      )}
      {rawCaseExport && (
        <p>
          <a href={rawCaseExport}>Export case with encoded artifacts</a>
        </p>
      )}
    </details>
  );
}
