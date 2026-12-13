type NumberResult = number | null;
type SenderWindow = {
  duration_us?: NumberResult;
  basis?: string | null;
  unavailable_reason?: string | null;
};
type IdleBaseline = {
  expected_sample_count?: NumberResult;
  selected_sample_count?: NumberResult;
  raw_sample_count?: NumberResult;
  missing_intervals?: readonly number[] | null;
  first_to_last_sample_us?: NumberResult;
  requested_duration_ms?: NumberResult;
  time_basis?: string | null;
  heap_sample_counts?: { internal?: NumberResult; psram?: NumberResult } | null;
  complete?: boolean | null;
  prescribed_30_second_window?: boolean | null;
  reasons?: readonly string[];
};
type IdleReport = {
  idle_baseline_1hz?: IdleBaseline | null;
  evidence?: string | null;
  target_stage?: string | null;
  target_stage_memory?: StageMemory | null;
  audio_stage_memory?: Record<string, StageMemory | null>;
  transfer_role?: "sender" | "receiver" | null;
  transfer_memory?: StageMemory | null;
  idle_recovery?: {
    passed: boolean;
    idle_sample_count: number;
    idle_span_us?: NumberResult;
  };
  sample_count?: NumberResult;
  reasons?: readonly string[];
  observed_idle_us?: NumberResult;
  data_stage?: {
    node_workload_role: "sender" | "receiver" | null;
    bound_sample_count: number;
    observed_periodic_count: number;
    period_us: number;
    coverage: Record<string, string>;
    named_buffer_lifetimes: readonly {
      name: string;
      generation: number;
      region: string;
      requested_bytes: number;
      first_retained_sample_us: number;
      last_retained_sample_us: number;
      first_absent_sample_us: NumberResult;
    }[];
  };
  recovery?: {
    heap_within_band: boolean;
    named_buffers_restored: boolean;
    allocation_failures_unchanged: boolean;
    regions: Partial<
      Record<
        "internal" | "psram",
        {
          baseline: HeapCounter;
          observed_min: HeapCounter;
          lower_bounds: HeapCounter;
        } | null
      >
    >;
  } | null;
};
type StageHeap = {
  baseline_free_bytes: NumberResult;
  sampled_min_free_bytes: NumberResult;
  boot_minimum_free_bytes?: NumberResult;
  sampled_min_largest_free_block_bytes: NumberResult;
  sampled_max_known_requested_bytes: NumberResult;
};
type StageMemory = {
  sample_count: number;
  baseline_sample_sequence: NumberResult;
  observed_stage_edges?: { stage_entry: number[]; stage_exit: number[] };
  coobserved_named_buffers?: {
    buffers: readonly {
      name: string;
      region: string;
      requested_bytes: number;
    }[];
  };
  internal: StageHeap | null;
  psram: StageHeap | null;
};
type Role = "A" | "B";
type HeapCounter = { free_bytes: number; largest_free_bytes: number };
type RecoveryHeap = {
  target_role?: Role;
  binding?: { role: Role };
  heap_within_band: boolean | null;
  reason: string | null;
  regions: Partial<
    Record<
      "internal" | "psram",
      {
        before: HeapCounter;
        after: HeapCounter;
        lower_bounds: HeapCounter;
      } | null
    >
  >;
};

export type KnownDataCaseEvidence = {
  group: string;
  status?: string;
  cleanup_verified?: boolean | null;
  run_ids?: readonly string[];
  assertions?: readonly { code: string; outcome: string }[];
};

export type ProcedureResourceMeasurements = Partial<
  Record<Role, IdleReport | null>
> & {
  sender_cohort_window?: SenderWindow | null;
  sender_transfer_window?: SenderWindow | null;
  transfer_rate_unavailable_reason?: string | null;
  accepted_fragment_bps?: NumberResult;
  goodput_bps?: NumberResult;
  verified_messages?: NumberResult;
  delivered_messages?: NumberResult;
  requested_messages?: NumberResult;
  recorded_messages?: NumberResult;
  confirmed_originals_observed?: NumberResult;
  data_attempts_observed?: NumberResult;
  verified_delivered_bytes?: NumberResult;
  observed_non_deliveries?: NumberResult;
  unresolved_messages?: NumberResult;
  signal_sample_count?: NumberResult;
  rssi_dbm_median?: NumberResult;
  snr_db_median?: NumberResult;
  refusal_memory?: RecoveryHeap;
  post_control_memory?: RecoveryHeap;
  data_payload?: {
    passed: boolean;
    reason?: string | null;
    message_bytes: number;
    export?: string | null;
  } | null;
  sampled_distributions?: Record<
    string,
    {
      n: number;
      min: NumberResult;
      median: NumberResult;
      p95: NumberResult;
      max: NumberResult;
      reason?: string | null;
    }
  >;
  packet_reassembly?: {
    timing_samples: number;
    total_members: number;
    median_us: number | null;
    phase: string;
    members_with_memory_samples: number;
  };
};

const numberFormat = new Intl.NumberFormat(undefined, {
  maximumSignificantDigits: 5,
});

const unavailable = "Unavailable";
const knownDataControls = new Map([
  [
    "C3",
    {
      title: "Wrong-setting refusal and recovery evidence",
      refusal: "Peer mismatch refused before arming",
      refusalCode: "confirmed_mismatch_rejected_before_arming",
      recovery: "Verified delivery after restoring matched settings",
      recoveryCode: "matched_settings_recovered_delivery",
      archive: "Wrong-setting refusal archive",
    },
  ],
  [
    "receive-timeout",
    {
      title: "Receive timeout and recovery evidence",
      refusal: "Receiver timeout without transmission or delivery",
      refusalCode: "receiver_timeout_without_transmission_or_delivery",
      recovery: "Verified delivery in a fresh matched session",
      recoveryCode: "fresh_session_matched_settings_recovered_delivery",
      archive: "Receive timeout archive",
    },
  ],
]);

const finite = (value: NumberResult | undefined): value is number =>
  typeof value === "number" && Number.isFinite(value);

function number(value: NumberResult | undefined, unit = "") {
  if (value === undefined) return undefined;
  return finite(value)
    ? `${numberFormat.format(value)}${unit ? " " + unit : ""}`
    : unavailable;
}

function rate(value: NumberResult | undefined) {
  if (finite(value) && value >= 1_000_000)
    return number(value / 1_000_000, "Mbit/s");
  if (finite(value) && value >= 1_000) return number(value / 1_000, "kbit/s");
  return number(value, "bit/s");
}

function elapsed(value: NumberResult | undefined) {
  if (finite(value) && value >= 1_000_000)
    return number(value / 1_000_000, "s");
  if (finite(value) && value >= 1_000) return number(value / 1_000, "ms");
  return number(value, "µs");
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

function HeapReadback({
  label,
  reading,
  observedLabel = "Observed",
}: {
  label: string;
  reading: RecoveryHeap;
  observedLabel?: string;
}) {
  const role = reading.binding?.role ?? reading.target_role;
  const outcome =
    reading.heap_within_band === true
      ? "Within bound"
      : reading.heap_within_band === false
        ? "Below bound"
        : "Unavailable";
  return (
    <section>
      <h4>
        {label}
        {role && ` · Node ${role}`}
      </h4>
      <p>
        {outcome}
        {reading.reason && ` · ${reading.reason}`}
      </p>
      {(["internal", "psram"] as const).map((region) => {
        const heap = reading.regions[region];
        return heap ? (
          <div key={region}>
            <strong>{region === "internal" ? "Internal heap" : "PSRAM"}</strong>
            <Facts
              rows={[
                ["Baseline free", number(heap.before.free_bytes, "bytes")],
                [
                  `${observedLabel} free`,
                  number(heap.after.free_bytes, "bytes"),
                ],
                [
                  "Free lower bound",
                  number(heap.lower_bounds.free_bytes, "bytes"),
                ],
                [
                  `${observedLabel} largest block`,
                  number(heap.after.largest_free_bytes, "bytes"),
                ],
                [
                  "Largest block lower bound",
                  number(heap.lower_bounds.largest_free_bytes, "bytes"),
                ],
              ]}
            />
          </div>
        ) : null;
      })}
    </section>
  );
}

function cleanupState(evidence: KnownDataCaseEvidence) {
  if (evidence.cleanup_verified === true) return "Confirmed";
  if (evidence.cleanup_verified === false) return "Unconfirmed";
  return unavailable;
}

function outcomeText(evidence: KnownDataCaseEvidence, code: string) {
  const outcome = evidence.assertions?.find(
    (row) => row.code === code,
  )?.outcome;
  if (outcome === "pass") return "Confirmed";
  if (outcome === "fail") return "Failed";
  if (outcome === "inconclusive") return "Inconclusive";
  return unavailable;
}

function KnownDataControl({
  evidence,
  definition,
}: {
  evidence: KnownDataCaseEvidence;
  definition: NonNullable<ReturnType<typeof knownDataControls.get>>;
}) {
  const [control, recovery] = evidence.run_ids ?? [];
  const archive = (id: string) =>
    `/api/radio/runs/${encodeURIComponent(id)}/export`;
  return (
    <details className="radio-settings">
      <summary>{definition.title}</summary>
      <Facts
        rows={[
          [definition.refusal, outcomeText(evidence, definition.refusalCode)],
          [definition.recovery, outcomeText(evidence, definition.recoveryCode)],
          ["Bench cleanup", cleanupState(evidence)],
        ]}
      />
      {control && (
        <span>
          <a href={archive(control)}>{definition.archive}</a>
        </span>
      )}
      {recovery && (
        <span>
          <a href={archive(recovery)}>Recovery transfer archive</a>
        </span>
      )}
    </details>
  );
}

function LinkMeasurements({
  data,
  knownDataCase,
}: {
  data: ProcedureResourceMeasurements;
  knownDataCase?: KnownDataCaseEvidence;
}) {
  const window = data.sender_cohort_window ?? data.sender_transfer_window;
  const hasWindow =
    data.sender_cohort_window !== undefined ||
    data.sender_transfer_window !== undefined;
  const reason =
    window?.unavailable_reason ?? data.transfer_rate_unavailable_reason;

  return (
    <details className="radio-settings">
      <summary>Transfer measurements</summary>
      <Facts
        rows={[
          ["Requested messages", number(data.requested_messages)],
          ["Recorded messages", number(data.recorded_messages)],
          [
            "Confirmed DATA originals",
            number(data.confirmed_originals_observed),
          ],
          ["Observed DATA attempts", number(data.data_attempts_observed)],
          data.verified_messages === undefined
            ? ["Delivered messages", number(data.delivered_messages)]
            : ["Verified deliveries", number(data.verified_messages)],
          [
            "Verified delivered bytes",
            number(data.verified_delivered_bytes, "B"),
          ],
          ["Observed non-deliveries", number(data.observed_non_deliveries)],
          ["Unresolved messages", number(data.unresolved_messages)],
          ["Accepted fragment rate", rate(data.accepted_fragment_bps)],
          ["Application goodput", rate(data.goodput_bps)],
          [
            "Sender window",
            hasWindow ? elapsed(window?.duration_us ?? null) : undefined,
          ],
          ["Sender timing basis", window?.basis ?? undefined],
          ["Signal samples", number(data.signal_sample_count)],
          ["Median RSSI", number(data.rssi_dbm_median, "dBm")],
          ["Median SNR", number(data.snr_db_median, "dB")],
          [
            "Bench cleanup",
            knownDataCase ? cleanupState(knownDataCase) : undefined,
          ],
        ]}
      />
      {reason && <p>{reason}</p>}
    </details>
  );
}

function IdleMeasurements({
  role,
  coverage,
  evidence,
}: {
  role: Role;
  coverage: IdleBaseline;
  evidence?: string | null;
}) {
  const selected = number(coverage.selected_sample_count);
  const expected = number(coverage.expected_sample_count);
  const pairedCounts =
    finite(coverage.selected_sample_count) &&
    finite(coverage.expected_sample_count);
  const missing = coverage.missing_intervals;
  const intervalCount =
    missing === null ? unavailable : number(missing?.length);
  const requested = coverage.requested_duration_ms;
  const duration = elapsed(finite(requested) ? requested * 1_000 : requested);

  return (
    <details className="radio-settings">
      <summary>Node {role} idle memory sampling</summary>
      {coverage.complete != null && (
        <p>
          {coverage.complete
            ? "Complete 1 Hz sample coverage"
            : "Incomplete 1 Hz sample coverage"}
        </p>
      )}
      {coverage.prescribed_30_second_window != null && (
        <p>
          {coverage.prescribed_30_second_window
            ? "Prescribed 30-second observation window"
            : "Selected shorter observation window"}
        </p>
      )}
      <Facts
        rows={[
          ["Requested idle window", duration],
          [
            "Retained 1 Hz samples",
            pairedCounts ? `${selected} of ${expected}` : selected,
          ],
          ["Expected 1 Hz samples", pairedCounts ? undefined : expected],
          ["Raw samples", number(coverage.raw_sample_count)],
          [
            "Missing 1 Hz intervals",
            missing?.length
              ? `${intervalCount} · zero-based indices ${missing.join(", ")}`
              : intervalCount,
          ],
          [
            "First to last retained sample",
            elapsed(coverage.first_to_last_sample_us),
          ],
          [
            "Time basis",
            coverage.time_basis === "node_monotonic_us"
              ? "Node monotonic clock"
              : (coverage.time_basis ?? undefined),
          ],
          [
            "Internal heap samples",
            number(coverage.heap_sample_counts?.internal),
          ],
          ["PSRAM heap samples", number(coverage.heap_sample_counts?.psram)],
        ]}
      />
      {coverage.reasons?.length ? (
        <ul>
          {coverage.reasons.map((reason) => (
            <li key={reason}>{reason}</li>
          ))}
        </ul>
      ) : null}
      {evidence && <a href={evidence}>Node {role} workload evidence</a>}
    </details>
  );
}

const stageLabels: Readonly<Record<string, string>> = {
  capture: "Capture",
  encode: "Encode",
  decode: "Decode",
  play: "Playback",
};

function StageSamples({ reading }: { reading: StageMemory }) {
  const buffers = reading.coobserved_named_buffers?.buffers ?? [];
  return (
    <>
      <Facts
        rows={[
          ["Retained memory samples", number(reading.sample_count)],
          ["Baseline sample", number(reading.baseline_sample_sequence)],
          [
            "Stage entry samples",
            number(reading.observed_stage_edges?.stage_entry.length),
          ],
          [
            "Stage exit samples",
            number(reading.observed_stage_edges?.stage_exit.length),
          ],
          [
            "Buffers present in one sample",
            buffers.length
              ? buffers
                  .map(
                    (buffer) =>
                      `${buffer.name} · ${number(buffer.requested_bytes, "B")} ${buffer.region}`,
                  )
                  .join(", ")
              : undefined,
          ],
        ]}
      />
      {(["internal", "psram"] as const).map((region) => {
        const heap = reading[region];
        return (
          heap && (
            <div key={region}>
              <strong>
                {region === "internal" ? "Internal heap" : "PSRAM"}
              </strong>
              <Facts
                rows={[
                  ["Baseline free", number(heap.baseline_free_bytes, "B")],
                  [
                    "Sampled minimum free",
                    number(heap.sampled_min_free_bytes, "B"),
                  ],
                  [
                    "Boot minimum free",
                    number(heap.boot_minimum_free_bytes, "B"),
                  ],
                  [
                    "Sampled minimum largest block",
                    number(heap.sampled_min_largest_free_block_bytes, "B"),
                  ],
                  [
                    "Sampled maximum named allocation",
                    number(heap.sampled_max_known_requested_bytes, "B"),
                  ],
                ]}
              />
            </div>
          )
        );
      })}
    </>
  );
}

function AudioMemory({ role, report }: { role: Role; report: IdleReport }) {
  const stages = Object.entries(report.audio_stage_memory ?? {});
  if (report.target_stage)
    stages.push([report.target_stage, report.target_stage_memory ?? null]);
  if (report.transfer_role)
    stages.push([
      report.transfer_role === "sender" ? "Transmit" : "Reassembly",
      report.transfer_memory ?? null,
    ]);
  const recovery = report.idle_recovery;
  return (
    <details className="radio-settings">
      <summary>Node {role} audio and transfer memory</summary>
      <Facts rows={[["Audio sample count", number(report.sample_count)]]} />
      {stages.map(([stage, reading]) => (
        <section key={stage}>
          <h4>{stageLabels[stage] ?? stage}</h4>
          {reading ? (
            <StageSamples reading={reading} />
          ) : (
            <p>Stage memory samples unavailable.</p>
          )}
        </section>
      ))}
      <Facts
        rows={[
          [
            "Idle recovery",
            recovery
              ? recovery.passed
                ? "Confirmed"
                : "Unconfirmed"
              : unavailable,
          ],
          ["Post-cleanup sample count", number(recovery?.idle_sample_count)],
          ["Post-cleanup observation", elapsed(recovery?.idle_span_us)],
          ["Transient allocation peak", unavailable],
        ]}
      />
      {report.reasons?.length ? <p>{report.reasons.join(" · ")}</p> : null}
      {report.evidence && (
        <a href={report.evidence}>Node {role} workload evidence</a>
      )}
    </details>
  );
}

const dataCoverageLabels: Record<string, string> = {
  source_allocation: "Generated source allocation",
  rf_structure: "RF state allocation",
  reassembled_payload: "Reassembly allocation",
  size_matched_artifact: "Size-matched artifact allocation",
  queue_allocation: "Queue allocation",
};

function DataMemory({ role, report }: { role: Role; report: IdleReport }) {
  const stage = report.data_stage;
  if (!stage) return null;
  const recovery = report.idle_recovery;
  return (
    <details className="radio-settings">
      <summary>Node {role} DATA memory and recovery</summary>
      <Facts
        rows={[
          ["Transfer role", stage.node_workload_role ?? unavailable],
          ["Bound workload samples", number(stage.bound_sample_count)],
          ["Observed periodic samples", number(stage.observed_periodic_count)],
          ["Requested sampling period", elapsed(stage.period_us)],
          ...Object.entries(stage.coverage).map(
            ([key, status]): [string, string] => [
              dataCoverageLabels[key] ?? key,
              status === "observed" ? "Observed" : "Unobserved",
            ],
          ),
          [
            "Idle recovery",
            recovery
              ? recovery.passed
                ? "Confirmed"
                : "Unconfirmed"
              : unavailable,
          ],
          ["Post-cleanup sample count", number(recovery?.idle_sample_count)],
          ["Post-cleanup observation", elapsed(recovery?.idle_span_us)],
          ["Transient allocation peak", unavailable],
        ]}
      />
      {stage.named_buffer_lifetimes.length > 0 && (
        <details>
          <summary>Named buffers on the node clock</summary>
          <ul>
            {stage.named_buffer_lifetimes.map((buffer) => (
              <li key={`${buffer.name}/${buffer.generation}`}>
                {buffer.name} · {number(buffer.requested_bytes, "B")}{" "}
                {buffer.region} · observed from{" "}
                {number(buffer.first_retained_sample_us, "µs")} to{" "}
                {number(buffer.last_retained_sample_us, "µs")} · first observed
                absent {number(buffer.first_absent_sample_us, "µs")}
              </li>
            ))}
          </ul>
        </details>
      )}
      {report.reasons?.length ? <p>{report.reasons.join(" · ")}</p> : null}
      {report.evidence && (
        <a href={report.evidence}>Node {role} workload evidence</a>
      )}
    </details>
  );
}

const distributionLabels: Record<string, [string, string]> = {
  rssi_dbm: ["RSSI", "dBm"],
  snr_db: ["SNR", "dB"],
  frame_bytes: ["DATA frame length", "B"],
  tx_command_to_done_us: ["TX command to completion", "µs"],
  predicted_airtime_us: ["Modeled airtime", "µs"],
  tx_model_residual_us: ["TX duration minus modeled airtime", "µs"],
};

function RFDistributions({
  values,
}: {
  values: NonNullable<ProcedureResourceMeasurements["sampled_distributions"]>;
}) {
  return (
    <details>
      <summary>Observed RF distributions</summary>
      <table>
        <thead>
          <tr>
            <th scope="col">Measurement</th>
            <th scope="col">Samples</th>
            <th scope="col">Minimum</th>
            <th scope="col">Median</th>
            <th scope="col">p95</th>
            <th scope="col">Maximum</th>
          </tr>
        </thead>
        <tbody>
          {Object.entries(values).map(([metric, row]) => {
            const [label, unit] = distributionLabels[metric] ?? [metric, ""];
            return (
              <tr key={metric}>
                <th scope="row">
                  {label}
                  {row.reason && (
                    <small>
                      {" · "}
                      {row.reason}
                    </small>
                  )}
                </th>
                <td>{number(row.n)}</td>
                <td>{number(row.min, unit)}</td>
                <td>{number(row.median, unit)}</td>
                <td>{number(row.p95, unit)}</td>
                <td>{number(row.max, unit)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </details>
  );
}

export default function ProcedureResourceResults({
  measurements,
  knownDataCase,
}: {
  measurements?: ProcedureResourceMeasurements | null;
  knownDataCase?: KnownDataCaseEvidence;
}) {
  const control = knownDataCase && knownDataControls.get(knownDataCase.group);
  const hasTransfer =
    measurements &&
    [
      measurements.sender_cohort_window,
      measurements.sender_transfer_window,
      measurements.accepted_fragment_bps,
      measurements.goodput_bps,
      measurements.observed_non_deliveries,
      measurements.unresolved_messages,
      measurements.signal_sample_count,
      measurements.rssi_dbm_median,
      measurements.snr_db_median,
    ].some((value) => value !== undefined);
  const a = measurements?.A?.idle_baseline_1hz;
  const b = measurements?.B?.idle_baseline_1hz;
  const audioRoles = (["A", "B"] as const).filter((role) => {
    const report = measurements?.[role];
    return report?.target_stage || report?.audio_stage_memory;
  });
  const recoveryRoles = (["A", "B"] as const).filter(
    (role) => measurements?.[role]?.recovery !== undefined,
  );
  const dataRoles = (["A", "B"] as const).filter(
    (role) => measurements?.[role]?.data_stage,
  );
  const dataPayload = measurements?.data_payload;
  const distributions = measurements?.sampled_distributions;
  const packet = measurements?.packet_reassembly;
  const refusalHeap = measurements?.refusal_memory;
  const recoveredHeap = measurements?.post_control_memory;
  const cleanupOnly =
    knownDataCase &&
    !control &&
    !hasTransfer &&
    ["cancelled", "failed", "interrupted"].includes(knownDataCase.status ?? "");
  if (
    !hasTransfer &&
    !a &&
    !b &&
    !packet &&
    !audioRoles.length &&
    !recoveryRoles.length &&
    !dataRoles.length &&
    !dataPayload &&
    !distributions &&
    !control &&
    !cleanupOnly &&
    !refusalHeap &&
    !recoveredHeap
  )
    return null;
  return (
    <>
      {knownDataCase && control && (
        <KnownDataControl evidence={knownDataCase} definition={control} />
      )}
      {hasTransfer && (
        <LinkMeasurements data={measurements} knownDataCase={knownDataCase} />
      )}
      {distributions && <RFDistributions values={distributions} />}
      {dataPayload && (
        <details>
          <summary>DATA payload readbacks</summary>
          <p>
            {dataPayload.passed
              ? `Source and recovered bytes verified · ${number(dataPayload.message_bytes, "B")}`
              : (dataPayload.reason ?? "Payload verification unavailable.")}
          </p>
          {dataPayload.export && (
            <a href={dataPayload.export}>Export DATA evidence</a>
          )}
        </details>
      )}
      {dataRoles.map((role) => {
        const report = measurements?.[role];
        return report && <DataMemory key={role} role={role} report={report} />;
      })}
      {cleanupOnly && (
        <Facts rows={[["Bench cleanup", cleanupState(knownDataCase)]]} />
      )}
      {(refusalHeap || recoveredHeap) && (
        <details>
          <summary>Idle heap readbacks and recovery bounds</summary>
          {refusalHeap && (
            <HeapReadback
              label="After resource refusal"
              reading={refusalHeap}
            />
          )}
          {recoveredHeap && (
            <HeapReadback
              label="After verified small transfer"
              reading={recoveredHeap}
            />
          )}
        </details>
      )}
      {packet && !("coverage" in packet) && (
        <details>
          <summary>Packet reassembly measurements</summary>
          <p>{packet.phase}</p>
          <dl>
            <dt>Verified timing samples</dt>
            <dd>
              {packet.timing_samples} of {packet.total_members}
            </dd>
            <dt>Median receiver duration</dt>
            <dd>{elapsed(packet.median_us)}</dd>
            <dt>Members with measured reassembly memory</dt>
            <dd>
              {packet.members_with_memory_samples} of {packet.total_members}
            </dd>
          </dl>
        </details>
      )}
      {audioRoles.map((role) => {
        const report = measurements?.[role];
        return report && <AudioMemory key={role} role={role} report={report} />;
      })}
      {recoveryRoles.map((role) => {
        const report = measurements?.[role];
        if (!report) return null;
        const recovery = report.recovery;
        const regions =
          recovery &&
          Object.fromEntries(
            Object.entries(recovery.regions).map(([region, heap]) => [
              region,
              heap && {
                before: heap.baseline,
                after: heap.observed_min,
                lower_bounds: heap.lower_bounds,
              },
            ]),
          );
        return (
          <details key={role} className="radio-settings">
            <summary>Node {role} post-cleanup memory recovery</summary>
            <Facts
              rows={[
                ["Observed idle window", elapsed(report.observed_idle_us)],
                [
                  "Named buffers",
                  recovery
                    ? recovery.named_buffers_restored
                      ? "Restored"
                      : "Changed"
                    : unavailable,
                ],
                [
                  "Allocation failure counter",
                  recovery
                    ? recovery.allocation_failures_unchanged
                      ? "Unchanged"
                      : "Changed"
                    : unavailable,
                ],
              ]}
            />
            {recovery && regions ? (
              <HeapReadback
                label="Idle recovery heap"
                observedLabel="Sampled minimum"
                reading={{
                  heap_within_band: recovery.heap_within_band,
                  reason: null,
                  regions,
                }}
              />
            ) : (
              <p>Verified recovery comparison unavailable.</p>
            )}
            {report.reasons?.length ? (
              <p>{report.reasons.join(" · ")}</p>
            ) : null}
            {report.evidence && (
              <a href={report.evidence}>Node {role} workload evidence</a>
            )}
          </details>
        );
      })}
      {a && (
        <IdleMeasurements
          role="A"
          coverage={a}
          evidence={measurements?.A?.evidence}
        />
      )}
      {b && (
        <IdleMeasurements
          role="B"
          coverage={b}
          evidence={measurements?.B?.evidence}
        />
      )}
    </>
  );
}
