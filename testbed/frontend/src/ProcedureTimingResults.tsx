type RequesterRttGroup = {
  requester: string;
  requester_identity: { device_id: string; boot_id: string };
  n: number;
  median_us: number | null;
  p95_us: number | null;
  samples_us: number[];
  excluded_count: number;
  exclusions?: { run_id: string; reason: string; detail: string | null }[];
  profile_provenance?: {
    roles?: Record<
      string,
      {
        timestamp_resolution_us: number;
        radio: {
          frequency_hz: number;
          spreading_factor: number;
          bandwidth_hz: number;
          coding_rate_denominator: number;
          tx_power_dbm: number;
        };
        link: { fragment_payload_bytes: number; ack_mode: string };
      }
    >;
  } | null;
  observed_local_phases?: {
    run_id: string;
    requester: { tx_command_to_done_us: number };
    responder: {
      accepted_request_to_reply_command_us: number;
      reply_tx_command_to_done_us: number;
    };
  }[];
  host_transactions?: { run_id: string; elapsed_ns: number | null }[];
};

type CryptoDistribution = {
  n: number;
  median_us: number | null;
  p95_us: number | null;
  min_us: number | null;
  max_us: number | null;
};

type ObservedMemorySnapshots = {
  sample_count: number;
  ranges: {
    name: string;
    region: string;
    sample_count: number;
    minimum_bytes: number;
    maximum_bytes: number;
  }[];
  allocation_failure_counter: {
    reported_samples: number;
    minimum: number | null;
    maximum: number | null;
  };
};

type PacketReassemblyResult = {
  phase?: string;
  coverage?: {
    planned_members: number;
    recorded_members: number;
    verified_deliveries: number;
    planned_fragments: number;
    verified_original_fragments: number;
    verified_received_fragments: number;
    expected_fragments_per_member: number;
    original_delivery_ratio: number | null;
    complete_message_ratio: number | null;
  };
  receiver_duration?: Omit<CryptoDistribution, "n"> & {
    clock_domain: string;
    samples_us: number[];
  };
  sender_goodput?: {
    measured_members: number;
    verified_bytes: number | null;
    summed_window_us: number | null;
    bits_per_second: number | null;
    basis: string;
  };
  receiver_memory?: {
    verified_collections: number;
    observer_members: number;
    raw_observer_samples: number | null;
    in_phase_members: number;
    before_insertion_members: number;
    during_reassembly: ObservedMemorySnapshots;
    before_insertion: ObservedMemorySnapshots;
    observer_exports: { id: string; export: string }[];
    excluded_same_timestamp_boundary_samples: number;
    true_peak_bytes: number | null;
  };
};

export type ProtectionVectorCheck = {
  procedure_run_id: string;
  binding: { role: string; device_id: string; boot_id: string };
  implementation_build: { firmware_build_id: string; firmware_commit: string };
  diagnostic_run_id?: string | null;
  vector: { suite_sha256: string; payload_bytes: number };
  verified: boolean;
  reasons?: string[];
};

export type RetryBudget = {
  maximum_attempts_per_fragment: number;
  ack_timeout_us: number;
  ack_airtime_us: number;
  ack_turnaround_us: number;
  ack_margin_us: number;
  fragment_payload_lengths: number[];
  member_max_duration_ms: number;
  receiver_arm_window_us: number;
  serialized_radio_window_bound_ms: number;
  matched_control_count: number;
};

export type RetryObservations = {
  planned_messages: number;
  target_ordinal: number | null;
  undispatched_ordinals: number[];
  dispatched_unsettled_ordinals?: number[];
  members: {
    ordinal: number;
    run_id: string | null;
    outcome: string;
    cleanup_verified: boolean;
    targeted_drop: boolean;
    controls?: { verified: boolean };
  }[];
  totals: {
    data_originals: number | null;
    data_attempts: number | null;
    data_retries: number | null;
    retry_wire_bytes: number | null;
    ack_successes: number | null;
    ack_timeouts: number | null;
    delivered_messages: number | null;
    receiver_duplicates: number | null;
    complete_message_ratio: number | null;
    useful_goodput_bps: number | null;
  };
};

export type NumberedPacketEvidence = {
  fragment_members?: {
    message_id: number;
    run_id: string;
    controlled_receiver_drop: boolean;
    controlled_fault?: "dropped" | "exact_duplicate" | "reversed_block" | null;
    arrival_order: number[];
    accepted_indexes: number[];
    missing_indexes: number[] | null;
  }[];
  packet_deadline?: {
    assessment: string;
    reason: string | null;
    timer?: { minimum_failure_report_us: number } | null;
    failure_reports?: { failed_report_us: number } | null;
    cessation?: { idle_confirmed_by_us: number } | null;
  };
};

type ProtectionMetrics = {
  wire_bytes: number;
  unique_original_delivery_ratio: number;
  sender_transfer_duration_us: number | null;
  goodput_bps: number | null;
};

export type ProtectionComparisonRow = {
  group: string;
  direction: string;
  message_bytes: number;
  repetition: number;
  expected_pairs: number;
  matched_pairs: number;
  timed_pairs: number;
  tag_bytes_per_protected_frame?: number;
  overhead_bytes?: number;
  unprotected?: ProtectionMetrics;
  protected?: ProtectionMetrics;
};

type ProtectionMeasurements = {
  verified_messages?: number;
  requested_messages?: number;
  wrong_key?: {
    radio_run_id: string;
    verified: boolean;
    auth_rejected: number | null;
  } | null;
  profile_preflight?: {
    verified: boolean;
    requested_profiles: Record<string, string>;
    blockers: string[];
  } | null;
  before_after_controls?: {
    verified: boolean;
    before_run_id: string;
    after_run_id: string;
    verified_readbacks: { before: boolean; after: boolean };
    fresh_distinct_sessions_and_key_sets: boolean;
    payload_sha256: string;
  } | null;
  idle_after_recovery?: Record<
    string,
    { state: string; security_ready: boolean | null }
  > | null;
};

type ProtectionCaseData = {
  id: string;
  group: string;
  variant: string;
  role: string;
  direction?: string;
  repetition: number;
  status?: string;
  message_bytes?: number;
  public_vector_bytes?: number;
  measurements?: ProtectionMeasurements;
};

type Time02Capture = {
  state: "verified" | "expired_verified" | "partial";
  calibration_id: string;
  archive_sha256: string | null;
  companion_sha256: string | null;
  snapshot_sha256?: string;
  install_acknowledgements_sha256?: string;
  review?: {
    board_wiring_sha256: string;
    instrument_sha256: string;
    applied_load_sha256: string | null;
  };
  live_observations?: { total: number; valid: number; excluded: number };
  cleanup: Record<
    string,
    {
      confirmed: boolean;
      evidence_complete?: boolean;
      reason?: string;
    }
  >;
  failure: { reason: string } | null;
};

type Time02Cohort = {
  required: number;
  verified_paired_phases: number;
  exclusions: Record<string, string>;
  members: {
    ordinal: number;
    child_run_id: string;
    projection?: {
      reason: string | null;
      tx_command_to_rx_done_us: number | null;
      tx_command_to_application_accept_us: number | null;
      uncertainty_us: number | null;
    };
  }[];
};

type Time02ExpiryCohort = {
  required: number;
  reason?: string;
  members: Time02Cohort["members"];
  exclusions: Record<string, string>;
  recovery_review?: { unmapped_ordinals: number[] };
};

type Time02InvalidityCohort = Time02ExpiryCohort & {
  invalidated_epoch?: {
    variant?: "missing_edge" | "extra_edge";
    intervention_sha256?: string;
    rejected_edge?: { local_interval_us: number };
  };
};

type Time02ResetCohort = {
  state: string;
  role?: "A" | "B";
  members?: Time02Cohort["members"];
  partial_members?: Time02Cohort["members"];
  unobserved_ordinals?: number[];
};

export type ProcedureTimingMeasurements = ProtectionMeasurements & {
  requester_rtt_groups?: RequesterRttGroup[];
  rtt_us?: number | null;
  reason?: string;
  echo_recovery?: {
    verified: boolean;
    reason: string | null;
    controls: { position: string; run_id: string; rtt_us: number }[];
  };
  distributions?: Record<string, CryptoDistribution>;
  identification?: { payload_bytes?: number };
  packet_reassembly?: PacketReassemblyResult | null;
  time02_capture?: Time02Capture;
  time02_capture_epochs?: Time02Capture[];
  time02_cohort?: Time02Cohort;
  time02_expiry_cohort?: Time02ExpiryCohort;
  time02_invalidity_cohort?: Time02InvalidityCohort;
  time02_reset?: Time02ResetCohort;
  [key: string]: unknown;
};

const cryptoOperations = [
  ["encrypt", "Encryption"],
  ["decrypt", "Valid-tag decryption"],
  ["invalid_tag", "Invalid-tag check"],
  ["copy", "No-security copy baseline"],
] as const;

function timeoutReason(reason: string): string {
  if (reason === "timeout") {
    return "No matching reply arrived before the requester’s deadline.";
  }
  if (reason === "controlled_timeout_evidence_incomplete") {
    return "The controlled missing-reply evidence is incomplete.";
  }
  return reason;
}

function duration(value: number | null): string {
  return value == null ? "Unavailable" : `${value} µs`;
}

function EchoObservationDetails({ group }: { group: RequesterRttGroup }) {
  const roles = Object.entries(group.profile_provenance?.roles ?? {});
  const phases = group.observed_local_phases ?? [];
  const host = new Map(
    group.host_transactions?.map((sample) => [
      sample.run_id,
      sample.elapsed_ns,
    ]),
  );
  return (
    <>
      {roles.length > 0 && (
        <ul aria-label="Applied echo profiles">
          {roles.map(([role, { radio, link, timestamp_resolution_us }]) => (
            <li key={role}>
              Node {role} · {radio.frequency_hz.toLocaleString()} Hz · SF
              {radio.spreading_factor} · {radio.bandwidth_hz.toLocaleString()}{" "}
              Hz bandwidth · CR 4/{radio.coding_rate_denominator} ·{" "}
              {radio.tx_power_dbm} dBm · {link.fragment_payload_bytes}-byte
              fragments · ACK {link.ack_mode} · Resolution{" "}
              {duration(timestamp_resolution_us)}
            </li>
          ))}
        </ul>
      )}
      {phases.length > 0 && (
        <details>
          <summary>Observed echo phases and host elapsed times</summary>
          <ul>
            {phases.map((sample) => {
              const elapsed = host.get(sample.run_id);
              return (
                <li key={sample.run_id}>
                  <a
                    href={`/api/radio/runs/${encodeURIComponent(sample.run_id)}/export`}
                  >
                    {sample.run_id.slice(0, 8)}
                  </a>
                  {" · Request command to TX done "}
                  {duration(sample.requester.tx_command_to_done_us)}
                  {" · Peer acceptance to reply command "}
                  {duration(
                    sample.responder.accepted_request_to_reply_command_us,
                  )}
                  {" · Reply command to TX done "}
                  {duration(sample.responder.reply_tx_command_to_done_us)}
                  {" · Host transaction "}
                  {elapsed == null
                    ? "Unavailable"
                    : `${(elapsed / 1e6).toFixed(3)} ms`}
                </li>
              );
            })}
          </ul>
        </details>
      )}
      {!!group.exclusions?.length && (
        <details>
          <summary>Excluded echo observations</summary>
          <ul>
            {group.exclusions.map((item) => (
              <li key={item.run_id}>
                {item.run_id.slice(0, 8)} · {timeoutReason(item.reason)}
                {item.detail && <> · {item.detail}</>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

function TimingEcdf({
  values,
  label,
  axisLabel,
}: {
  values: number[];
  label: string;
  axisLabel: string;
}) {
  const sorted = values
    .filter((value) => Number.isFinite(value) && value >= 0)
    .sort((a, b) => a - b);
  if (!sorted.length) return null;

  const max = Math.max(1, sorted[sorted.length - 1]);
  const levels = new Map<number, number>();
  sorted.forEach((value, index) =>
    levels.set(value, ((index + 1) / sorted.length) * 100),
  );
  const points = [...levels];
  const steps = points.map(([value, upper], i) => ({
    value,
    next: points[i + 1]?.[0] ?? max,
    lower: points[i - 1]?.[1] ?? 0,
    upper,
  }));

  return (
    <figure style={{ margin: "12px 0" }}>
      <figcaption>Empirical CDF of {label}</figcaption>
      <div
        role="img"
        aria-label={`Empirical cumulative distribution of ${sorted.length} ${axisLabel} samples. The horizontal axis is duration from 0 to ${max} microseconds. The vertical axis is cumulative percent from 0 to 100.`}
        style={{
          display: "grid",
          gridTemplateColumns: "auto minmax(0, 1fr)",
          gap: "4px 8px",
          color: "var(--muted)",
          marginTop: 8,
        }}
      >
        <div
          aria-hidden="true"
          style={{
            display: "flex",
            flexDirection: "column",
            alignItems: "end",
            justifyContent: "space-between",
          }}
        >
          <span>100%</span>
          <span>50%</span>
          <span>0%</span>
        </div>
        <div
          aria-hidden="true"
          style={{
            position: "relative",
            minHeight: 96,
            borderLeft: "1px solid var(--border)",
            borderBottom: "1px solid var(--border)",
          }}
        >
          <div
            style={{
              position: "absolute",
              top: "50%",
              width: "100%",
              borderTop: "1px solid var(--border)",
            }}
          />
          <div
            style={{
              position: "absolute",
              bottom: 0,
              width: `${(sorted[0] / max) * 100}%`,
              borderTop: "2px solid var(--accent)",
            }}
          />
          {steps.map(({ value, next, lower, upper }) => (
            <div key={value}>
              <div
                style={{
                  position: "absolute",
                  left: `${(value / max) * 100}%`,
                  bottom: `${lower}%`,
                  height: `${upper - lower}%`,
                  borderLeft: "2px solid var(--accent)",
                }}
              />
              <div
                style={{
                  position: "absolute",
                  left: `${(value / max) * 100}%`,
                  bottom: `${upper}%`,
                  width: `${((next - value) / max) * 100}%`,
                  borderTop: "2px solid var(--accent)",
                }}
              />
            </div>
          ))}
        </div>
        <div
          aria-hidden="true"
          style={{
            gridColumn: 2,
            display: "flex",
            justifyContent: "space-between",
          }}
        >
          <span>0 µs</span>
          <span>{max} µs</span>
        </div>
      </div>
      <details>
        <summary>Observed {axisLabel} values (µs)</summary>
        <p>{sorted.join(", ")}</p>
      </details>
    </figure>
  );
}

function observed(value: number | null, unit = ""): string {
  return value == null
    ? "Unavailable"
    : value.toLocaleString(undefined, { maximumFractionDigits: 2 }) + unit;
}

function observedRange(minimum: number | null, maximum: number | null): string {
  return minimum == null || maximum == null || minimum === maximum
    ? observed(minimum)
    : `${observed(minimum)}–${observed(maximum)}`;
}

function observedPercent(ratio: number | null): string {
  return ratio == null ? "Unavailable" : observed(100 * ratio, "%");
}

const numberedPacketFaultLabels = {
  dropped: "controlled receiver drop",
  exact_duplicate: "controlled exact duplicate",
  reversed_block: "controlled reversed block",
};

export function ProcedureNumberedPackets({
  evidence,
}: {
  evidence: NumberedPacketEvidence;
}) {
  const { fragment_members: members, packet_deadline: deadline } = evidence;
  if (!members && !deadline) return null;
  return (
    <details>
      <summary>Numbered packet and reassembly evidence</summary>
      {deadline && (
        <>
          <p>Receiver deadline observation · {deadline.assessment}</p>
          {deadline.reason && <p>{deadline.reason}</p>}
          <p>
            On the same receiver boot clock · failure report floor{" "}
            {observed(deadline.timer?.minimum_failure_report_us ?? null, " µs")}{" "}
            · failed message reported{" "}
            {observed(
              deadline.failure_reports?.failed_report_us ?? null,
              " µs",
            )}{" "}
            · idle confirmed by{" "}
            {observed(deadline.cessation?.idle_confirmed_by_us ?? null, " µs")}
          </p>
        </>
      )}
      {!!members?.length && (
        <ul>
          {members.map((member) => (
            <li key={member.message_id}>
              <details>
                <summary>
                  Message {member.message_id} · {member.accepted_indexes.length}{" "}
                  accepted ·{" "}
                  {member.controlled_fault
                    ? numberedPacketFaultLabels[member.controlled_fault]
                    : member.controlled_receiver_drop
                      ? "controlled receiver drop"
                      : "intact control"}
                </summary>
                <p>
                  Received in order{" "}
                  {member.arrival_order.join(", ") || "None observed"}
                </p>
                <p>
                  Accepted indexes{" "}
                  {member.accepted_indexes.join(", ") || "None observed"}
                </p>
                <p>
                  Missing indexes{" "}
                  {member.missing_indexes === null
                    ? "Unavailable"
                    : member.missing_indexes.join(", ") || "None"}
                </p>
                <a
                  href={`/api/radio/runs/${encodeURIComponent(member.run_id)}/export`}
                >
                  Radio evidence
                </a>
              </details>
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

export function ProcedureRetryResults({
  budget,
  result,
  target,
}: {
  budget: RetryBudget;
  result?: Partial<RetryObservations>;
  target?: { role: string; ordinal: number; fragmentIndex: number };
}) {
  const totals = result?.totals;
  return (
    <details>
      <summary>ACK and retry evidence</summary>
      <p>
        Useful fragment bytes {budget.fragment_payload_lengths.join(", ")} ·{" "}
        {budget.maximum_attempts_per_fragment} maximum attempts per fragment
      </p>
      {budget.ack_timeout_us > 0 && (
        <p>
          ACK timeout {observed(budget.ack_timeout_us, " µs")} · turnaround{" "}
          {observed(budget.ack_turnaround_us, " µs")} · airtime{" "}
          {observed(budget.ack_airtime_us, " µs")} · margin{" "}
          {observed(budget.ack_margin_us, " µs")}
        </p>
      )}
      <p>
        {observed(budget.member_max_duration_ms, " ms")} member window ·{" "}
        {observed(budget.receiver_arm_window_us, " µs")} receiver arm window ·{" "}
        {observed(budget.serialized_radio_window_bound_ms, " ms")} serialized
        radio window · {budget.matched_control_count} matched controls
      </p>
      {target && (
        <p>
          Receiver {target.role} · message {target.ordinal} · fragment index{" "}
          {target.fragmentIndex}
        </p>
      )}
      {totals && (
        <>
          <p>
            {observed(totals.delivered_messages)} of {result?.planned_messages}{" "}
            delivered · completion{" "}
            {observedPercent(totals.complete_message_ratio)} · useful goodput{" "}
            {observed(totals.useful_goodput_bps, " bit/s")}
          </p>
          <p>
            Originals {observed(totals.data_originals)} · attempts{" "}
            {observed(totals.data_attempts)} · retries{" "}
            {observed(totals.data_retries)} · retry bytes{" "}
            {observed(totals.retry_wire_bytes)} · duplicates{" "}
            {observed(totals.receiver_duplicates)}
          </p>
          <p>
            ACK successes {observed(totals.ack_successes)} · timeouts{" "}
            {observed(totals.ack_timeouts)}
          </p>
        </>
      )}
      {!!result?.dispatched_unsettled_ordinals?.length && (
        <p>
          Started messages awaiting a final assessment{" "}
          {result.dispatched_unsettled_ordinals.join(", ")}
        </p>
      )}
      {!!result?.undispatched_ordinals?.length && (
        <p>Undispatched messages {result.undispatched_ordinals.join(", ")}</p>
      )}
      {!!result?.members?.length && (
        <ul>
          {result.members.map((member) => (
            <li key={member.ordinal}>
              Message {member.ordinal} · {member.outcome} ·{" "}
              {member.cleanup_verified
                ? "cleanup verified"
                : "cleanup unconfirmed"}
              {member.targeted_drop && (
                <>
                  {" "}
                  · after-control{" "}
                  {member.controls?.verified ? "verified" : "unconfirmed"}
                </>
              )}
              {member.run_id && (
                <>
                  {" · "}
                  <a
                    href={`/api/radio/runs/${encodeURIComponent(member.run_id)}/export`}
                  >
                    Radio evidence
                  </a>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

const protectionRoles = ["A", "B"] as const;

function PublicVectorResults({
  payloadBytes,
  runId,
  checks,
}: {
  payloadBytes: number;
  runId?: string;
  checks: ProtectionVectorCheck[];
}) {
  return (
    <div>
      <p>
        Public-vector prerequisite · {payloadBytes}-byte payload · Nodes A and B
      </p>
      {runId && (
        <div className="table-scroll">
          <table>
            <caption>Saved public-vector checks</caption>
            <thead>
              <tr>
                <th scope="col">Role</th>
                <th scope="col">Device, boot and firmware build</th>
                <th scope="col">Result</th>
              </tr>
            </thead>
            <tbody>
              {protectionRoles.map((role) => {
                const matches = checks.filter(
                  (check) =>
                    check.procedure_run_id === runId &&
                    check.binding.role === role &&
                    check.vector.payload_bytes === payloadBytes,
                );
                const check = matches.length === 1 ? matches[0] : undefined;
                return (
                  <tr key={role}>
                    <th scope="row">Node {role}</th>
                    <td>
                      {check ? (
                        <code>
                          {check.binding.device_id} · {check.binding.boot_id} ·{" "}
                          {check.implementation_build.firmware_build_id}
                        </code>
                      ) : (
                        "Unavailable"
                      )}
                    </td>
                    <td>
                      {check
                        ? check.verified
                          ? "Verified"
                          : "Unverified"
                        : "Unavailable"}
                      {!!check?.reasons?.length && (
                        <ul>
                          {check.reasons.map((reason) => (
                            <li key={reason}>{reason}</li>
                          ))}
                        </ul>
                      )}
                      {check?.diagnostic_run_id && (
                        <p>
                          <a
                            href={`/api/diagnostic-runs/${encodeURIComponent(check.diagnostic_run_id)}/evidence?include_records=true`}
                          >
                            Node {role} diagnostic evidence
                          </a>
                        </p>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function ProtectionComparison({ row }: { row: ProtectionComparisonRow }) {
  return (
    <div className="table-scroll">
      <table>
        <caption>Matched clear and AES-GCM DATA transfers</caption>
        <thead>
          <tr>
            <th scope="col">Security</th>
            <th scope="col">DATA bytes</th>
            <th scope="col">Delivery</th>
            <th scope="col">Sender transfer time</th>
            <th scope="col">Goodput</th>
          </tr>
        </thead>
        <tbody>
          {(["unprotected", "protected"] as const).map((mode) => {
            const metrics = row[mode];
            return (
              <tr key={mode}>
                <th scope="row">
                  {mode === "protected" ? "AES-GCM" : "Clear"}
                </th>
                <td>{observed(metrics?.wire_bytes ?? null, " B")}</td>
                <td>
                  {observedPercent(
                    metrics?.unique_original_delivery_ratio ?? null,
                  )}
                </td>
                <td>
                  {duration(metrics?.sender_transfer_duration_us ?? null)}
                </td>
                <td>{observed(metrics?.goodput_bps ?? null, " bit/s")}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p>
        Matched {row.matched_pairs}/{row.expected_pairs} · Timed{" "}
        {row.timed_pairs}/{row.expected_pairs}
      </p>
      <p>Added DATA bytes {observed(row.overhead_bytes ?? null, " B")}</p>
      {row.tag_bytes_per_protected_frame != null && (
        <p>
          Profile authentication tag{" "}
          {observed(row.tag_bytes_per_protected_frame, " B/frame")}
        </p>
      )}
    </div>
  );
}

function ProtectionRadioEvidence({ id, label }: { id: string; label: string }) {
  return (
    <a href={`/api/radio/runs/${encodeURIComponent(id)}/export`}>{label}</a>
  );
}

function ProtectionControls({
  measurements,
}: {
  measurements?: ProtectionMeasurements;
}) {
  const controls = measurements?.before_after_controls;
  const idle = measurements?.idle_after_recovery;
  return (
    <>
      <p>
        Matched recovery controls ·{" "}
        {controls
          ? controls.verified
            ? "Verified"
            : "Unverified"
          : "Unavailable"}
      </p>
      {controls && (
        <ul>
          <li>
            <ProtectionRadioEvidence
              id={controls.before_run_id}
              label="Before-trial delivery evidence"
            />
            {" · "}
            {controls.verified_readbacks.before
              ? "Readback verified"
              : "Readback unverified"}
          </li>
          <li>
            <ProtectionRadioEvidence
              id={controls.after_run_id}
              label="After-trial recovery evidence"
            />
            {" · "}
            {controls.verified_readbacks.after
              ? "Readback verified"
              : "Readback unverified"}
          </li>
          <li>
            {controls.fresh_distinct_sessions_and_key_sets
              ? "Distinct sessions and key sets verified"
              : "Distinct sessions and key sets unverified"}
          </li>
        </ul>
      )}
      {idle && (
        <ul aria-label="Post-recovery node states">
          {protectionRoles.map((role) => {
            const node = idle[role];
            return (
              <li key={role}>
                Node {role} · {node?.state ?? "Unavailable"}
                {node?.security_ready === false && " · Key readiness cleared"}
                {node?.security_ready === true && " · Key ready"}
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}

function ProtectionTrial({ caseData }: { caseData: ProtectionCaseData }) {
  const { measurements, variant } = caseData;
  if (variant === "wrong_key") {
    const trial = measurements?.wrong_key;
    return (
      <>
        <p>
          Receiver authentication rejection ·{" "}
          {trial ? (trial.verified ? "Verified" : "Unverified") : "Unavailable"}
          {trial && <> · Rejected fragments {observed(trial.auth_rejected)}</>}
        </p>
        {trial && (
          <ProtectionRadioEvidence
            id={trial.radio_run_id}
            label="Wrong-key trial evidence"
          />
        )}
      </>
    );
  }
  if (variant === "peer_profile_mismatch") {
    const trial = measurements?.profile_preflight;
    return (
      <>
        <p>
          Host preflight refusal ·{" "}
          {trial
            ? trial.verified
              ? "Verified without arming"
              : "Unverified"
            : "Unavailable"}
        </p>
        {trial && (
          <ul>
            {Object.entries(trial.requested_profiles).map(([role, profile]) => (
              <li key={role}>
                Node {role} requested {profile}
              </li>
            ))}
            {trial.blockers.map((blocker) => (
              <li key={blocker}>{blocker}</li>
            ))}
          </ul>
        )}
      </>
    );
  }
  return null;
}

export function ProcedureProtectionResults({
  caseData,
  vectorChecks = [],
  comparisons = [],
  runId,
  exportReady,
}: {
  caseData: ProtectionCaseData;
  vectorChecks?: ProtectionVectorCheck[];
  comparisons?: ProtectionComparisonRow[];
  runId?: string;
  exportReady?: boolean;
}) {
  const { group, measurements } = caseData;
  const row = comparisons.find(
    (item) =>
      item.group === group &&
      item.direction === (caseData.direction ?? caseData.role) &&
      item.message_bytes === caseData.message_bytes &&
      item.repetition === caseData.repetition,
  );
  const planned = caseData.status == null;

  if (planned && caseData.public_vector_bytes == null && group !== "C3") {
    return null;
  }

  return (
    <details>
      <summary>
        {planned && caseData.public_vector_bytes != null
          ? "Public-vector check required"
          : "Protection evidence"}
      </summary>
      {caseData.public_vector_bytes != null && (
        <PublicVectorResults
          payloadBytes={caseData.public_vector_bytes}
          checks={vectorChecks}
          runId={runId}
        />
      )}
      {group === "C3" ? (
        <>
          <ProtectionTrial caseData={caseData} />
          {!planned && <ProtectionControls measurements={measurements} />}
        </>
      ) : (
        !planned && (
          <>
            {measurements?.verified_messages != null && (
              <p>
                Verified messages {measurements.verified_messages}/
                {measurements.requested_messages ?? "Unavailable"}
              </p>
            )}
            {row ? (
              <ProtectionComparison row={row} />
            ) : (
              <p>Matched DATA overhead and goodput unavailable</p>
            )}
          </>
        )
      )}
      {runId && exportReady && (
        <p>
          <a
            href={`/api/procedures/runs/${encodeURIComponent(runId)}/export/zip?case_id=${encodeURIComponent(caseData.id)}`}
          >
            Export this protection case (ZIP)
          </a>
        </p>
      )}
    </details>
  );
}

function PacketSnapshotObservations({
  label,
  members,
  snapshots,
}: {
  label: string;
  members: number;
  snapshots: ObservedMemorySnapshots;
}) {
  const failures = snapshots.allocation_failure_counter;
  return (
    <div>
      <h6>{label}</h6>
      <p>
        Snapshots {snapshots.sample_count} · Members {members} · Allocation
        failure counter {observedRange(failures.minimum, failures.maximum)}
        {failures.reported_samples > 0 && (
          <> · Counter readings {failures.reported_samples}</>
        )}
      </p>
      {snapshots.ranges.length > 0 && (
        <div className="table-scroll">
          <table aria-label={`${label} named buffers`}>
            <thead>
              <tr>
                <th scope="col">Buffer</th>
                <th scope="col">Region</th>
                <th scope="col">Observed bytes</th>
                <th scope="col">Snapshots</th>
              </tr>
            </thead>
            <tbody>
              {snapshots.ranges.map((buffer) => (
                <tr key={`${buffer.name}/${buffer.region}`}>
                  <th scope="row">
                    <code>{buffer.name}</code>
                  </th>
                  <td>{buffer.region}</td>
                  <td>
                    {observedRange(buffer.minimum_bytes, buffer.maximum_bytes)}
                  </td>
                  <td>{buffer.sample_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function PacketReassemblyMeasurements({
  result,
}: {
  result: PacketReassemblyResult;
}) {
  const {
    coverage,
    receiver_duration: receiver,
    sender_goodput: sender,
    receiver_memory: memory,
  } = result;
  if (!coverage) return null;

  return (
    <section aria-label="Packet reassembly measurements">
      <h4>Packet reassembly measurements</h4>
      <p>
        {coverage.verified_deliveries} of {coverage.planned_members} planned
        messages verified · {coverage.recorded_members} recorded ·{" "}
        {coverage.verified_received_fragments} verified accepted fragments ·{" "}
        {coverage.verified_original_fragments} observed originals in verified
        transfers · {coverage.planned_fragments} planned fragments (
        {coverage.expected_fragments_per_member} per message)
      </p>
      <p>
        Complete-message ratio{" "}
        {observedPercent(coverage.complete_message_ratio)} · Original fragment
        delivery ratio {observedPercent(coverage.original_delivery_ratio)}
      </p>
      {receiver && (
        <>
          <h5>Receiver-local duration</h5>
          {result.phase && <p>{result.phase}</p>}
          <p>
            Samples {receiver.samples_us.length} in receiver boot uptime ·
            Minimum {duration(receiver.min_us)} · Median{" "}
            {duration(receiver.median_us)} · p95 {duration(receiver.p95_us)} ·
            Maximum {duration(receiver.max_us)}
          </p>
          <TimingEcdf
            values={receiver.samples_us}
            label="receiver-local reassembly duration"
            axisLabel="reassembly duration"
          />
        </>
      )}
      {sender && (
        <>
          <h5>Sender-window useful goodput</h5>
          <p>
            {observed(sender.bits_per_second, " bit/s")} · Measured windows{" "}
            {sender.measured_members} of {coverage.recorded_members} ·{" "}
            {observed(sender.verified_bytes, " B")} verified ·{" "}
            {observed(sender.summed_window_us, " µs")} total window
          </p>
          <p>{sender.basis}</p>
        </>
      )}
      {memory && (
        <>
          <h5>Receiver memory</h5>
          <p>
            Observer evidence for {memory.observer_members} of{" "}
            {coverage.recorded_members} recorded members · Verified collections{" "}
            {memory.verified_collections} · Raw samples in verified collections{" "}
            {observed(memory.raw_observer_samples)} · Transient peak{" "}
            {observed(memory.true_peak_bytes, " B")}
          </p>
          <PacketSnapshotObservations
            label="Before first fragment insertion"
            members={memory.before_insertion_members}
            snapshots={memory.before_insertion}
          />
          <PacketSnapshotObservations
            label="During reassembly"
            members={memory.in_phase_members}
            snapshots={memory.during_reassembly}
          />
          {memory.excluded_same_timestamp_boundary_samples > 0 && (
            <p>
              {memory.excluded_same_timestamp_boundary_samples} out-of-phase
              samples shared a timestamp with a reassembly boundary.
            </p>
          )}
          {memory.observer_exports.length > 0 && (
            <details>
              <summary>Raw receiver memory exports</summary>
              <ul>
                {memory.observer_exports.map(({ id, export: url }) => (
                  <li key={id}>
                    <a href={url}>Memory evidence {id}</a>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </>
      )}
    </section>
  );
}

function Time02CaptureEvidence({ capture }: { capture: Time02Capture }) {
  const observations = capture.live_observations;
  return (
    <details>
      <summary>
        TIME-02 capture evidence · {capture.state.replaceAll("_", " ")}
      </summary>
      {observations && (
        <p>
          {observations.valid} of {observations.total} live observations valid ·{" "}
          {observations.excluded} excluded
        </p>
      )}
      <dl>
        <dt>Calibration</dt>
        <dd>
          <code>{capture.calibration_id}</code>
        </dd>
        <dt>Archive SHA-256</dt>
        <dd>
          <code>{capture.archive_sha256 ?? "Unavailable"}</code>
        </dd>
        <dt>Observer evidence SHA-256</dt>
        <dd>
          <code>{capture.companion_sha256 ?? "Unavailable"}</code>
        </dd>
        {capture.snapshot_sha256 && (
          <>
            <dt>Terminal snapshot SHA-256</dt>
            <dd>
              <code>{capture.snapshot_sha256}</code>
            </dd>
          </>
        )}
        {capture.install_acknowledgements_sha256 && (
          <>
            <dt>Mapping install acknowledgements SHA-256</dt>
            <dd>
              <code>{capture.install_acknowledgements_sha256}</code>
            </dd>
          </>
        )}
        {capture.review && (
          <>
            <dt>Reviewed wiring SHA-256</dt>
            <dd>
              <code>{capture.review.board_wiring_sha256}</code>
            </dd>
            <dt>Reviewed instrument trace SHA-256</dt>
            <dd>
              <code>{capture.review.instrument_sha256}</code>
            </dd>
            {capture.review.applied_load_sha256 && (
              <>
                <dt>Applied-load review SHA-256</dt>
                <dd>
                  <code>{capture.review.applied_load_sha256}</code>
                </dd>
              </>
            )}
          </>
        )}
      </dl>
      {capture.failure && <p role="status">{capture.failure.reason}</p>}
      <ul aria-label="Clock cleanup">
        {Object.entries(capture.cleanup).map(([role, cleanup]) => (
          <li key={role}>
            {role === "attached_work" ? "Attached work" : `Node ${role}`} ·{" "}
            {cleanup.confirmed && cleanup.evidence_complete === true
              ? "Clock cleanup confirmed"
              : "Clock cleanup evidence incomplete"}
            {cleanup.reason && ` · ${cleanup.reason}`}
          </li>
        ))}
      </ul>
    </details>
  );
}

function Time02RecoveryEvidence({
  cohort,
  invalidated,
  condition = invalidated ? "pulse invalidity" : "expiry",
}: {
  cohort: Time02ExpiryCohort;
  invalidated?: Time02InvalidityCohort["invalidated_epoch"];
  condition?: string;
}) {
  const unmapped = cohort.recovery_review?.unmapped_ordinals ?? [];
  const pulseCondition =
    invalidated?.variant === "missing_edge"
      ? "Missing rising edge"
      : invalidated?.variant === "extra_edge"
        ? "Extra rising edge"
        : null;
  return (
    <details>
      <summary>
        TIME-02 {condition} and recovery ·{" "}
        {cohort.recovery_review ? "verified" : "incomplete"} ·{" "}
        {cohort.members.length} of {cohort.required} members retained
      </summary>
      {cohort.reason && <p role="status">{cohort.reason}</p>}
      {pulseCondition && <p>{pulseCondition}</p>}
      {invalidated?.rejected_edge && (
        <p>
          Rejected receiver interval ·{" "}
          {observed(invalidated.rejected_edge.local_interval_us, " µs")}
        </p>
      )}
      {invalidated?.intervention_sha256 && (
        <p>
          Instrument receipt SHA-256{" "}
          <code>{invalidated.intervention_sha256}</code>
        </p>
      )}
      {unmapped.length > 0 && (
        <p>
          Unmapped receiver observations verified for members{" "}
          {unmapped.join(", ")}.
        </p>
      )}
      {Object.entries(cohort.exclusions).map(([ordinal, reason]) => (
        <p key={ordinal}>
          Member {ordinal} · {reason}
        </p>
      ))}
      <ul aria-label={`TIME-02 ${condition} and recovery members`}>
        {cohort.members.map(({ ordinal, child_run_id, projection }) => (
          <li key={child_run_id}>
            <a href={`/api/radio/runs/${encodeURIComponent(child_run_id)}`}>
              Member {ordinal}
            </a>{" "}
            ·{" "}
            {projection
              ? projection.reason === "calibration_invalidated_by_reset"
                ? "One-way timing excluded after reset"
                : (projection.reason ??
                  `RX done ${observed(projection.tx_command_to_rx_done_us, " µs")} ·
                Application acceptance ${observed(projection.tx_command_to_application_accept_us, " µs")}`)
              : unmapped.includes(ordinal)
                ? `One-way timing excluded during ${condition}`
                : "Final timing evidence unavailable"}
          </li>
        ))}
      </ul>
    </details>
  );
}

export default function ProcedureTimingResults({
  measurements,
}: {
  measurements?: ProcedureTimingMeasurements | null;
}) {
  if (!measurements) return null;

  const {
    requester_rtt_groups: groups,
    rtt_us: rtt,
    reason,
    echo_recovery: recovery,
    distributions,
    identification,
    packet_reassembly: packet,
    time02_capture: time02Capture,
    time02_capture_epochs: time02Epochs,
    time02_cohort: time02Cohort,
    time02_expiry_cohort: time02Expiry,
    time02_invalidity_cohort: time02Invalidity,
    time02_reset: time02Reset,
  } = measurements;
  const cryptoRows = cryptoOperations.flatMap(([path, label]) => {
    const distribution = distributions?.[path];
    return distribution ? [{ path, label, ...distribution }] : [];
  });
  if (
    groups == null &&
    rtt === undefined &&
    !cryptoRows.length &&
    !packet?.coverage &&
    !time02Capture &&
    !time02Cohort &&
    !time02Expiry &&
    !time02Invalidity &&
    !time02Reset
  )
    return null;

  return (
    <>
      {time02Epochs?.length
        ? time02Epochs.map((capture) => (
            <Time02CaptureEvidence
              key={capture.calibration_id}
              capture={capture}
            />
          ))
        : time02Capture && <Time02CaptureEvidence capture={time02Capture} />}
      {time02Expiry && <Time02RecoveryEvidence cohort={time02Expiry} />}
      {time02Invalidity && (
        <Time02RecoveryEvidence
          cohort={time02Invalidity}
          invalidated={time02Invalidity.invalidated_epoch ?? {}}
        />
      )}
      {time02Reset && (
        <Time02RecoveryEvidence
          condition={
            time02Reset.role ? `node ${time02Reset.role} reset` : "reset"
          }
          cohort={{
            required: 10,
            members: time02Reset.partial_members
              ? [
                  ...(time02Reset.members ?? []).slice(0, 1),
                  ...time02Reset.partial_members,
                ]
              : (time02Reset.members ?? []),
            exclusions: Object.fromEntries(
              (time02Reset.unobserved_ordinals ?? []).map((ordinal) => [
                ordinal,
                "No radio observation retained",
              ]),
            ),
            recovery_review:
              time02Reset.state === "verified"
                ? {
                    unmapped_ordinals: (time02Reset.members ?? [])
                      .filter(
                        (member) =>
                          member.projection?.reason ===
                          "calibration_invalidated_by_reset",
                      )
                      .map((member) => member.ordinal),
                  }
                : undefined,
          }}
        />
      )}
      {time02Cohort && (
        <details>
          <summary>
            TIME-02 RF phases · {time02Cohort.verified_paired_phases} of{" "}
            {time02Cohort.required} members verified
          </summary>
          {Object.entries(time02Cohort.exclusions).map(([ordinal, reason]) => (
            <p key={ordinal}>
              Member {ordinal} · {reason}
            </p>
          ))}
          <ul aria-label="Captured RF timing members">
            {time02Cohort.members.map(
              ({ ordinal, child_run_id, projection }) => (
                <li key={child_run_id}>
                  <a
                    href={`/api/radio/runs/${encodeURIComponent(child_run_id)}`}
                  >
                    Member {ordinal}
                  </a>{" "}
                  ·{" "}
                  {projection
                    ? (projection.reason ??
                      `RX done ${observed(projection.tx_command_to_rx_done_us, " µs")} ·
                    Application acceptance ${observed(projection.tx_command_to_application_accept_us, " µs")} ·
                    Uncertainty ${observed(projection.uncertainty_us, " µs")}`)
                    : "Final timing evidence unavailable"}
                </li>
              ),
            )}
          </ul>
        </details>
      )}
      {packet?.coverage && <PacketReassemblyMeasurements result={packet} />}
      {groups != null && (
        <section aria-label="Requester-local RTT">
          <h4>Requester-local RTT</h4>
          {groups.length === 0 && <p>No requester samples were retained.</p>}
          {groups.map((group, index) => {
            const identity = group.requester_identity;
            return (
              <div
                key={`${group.requester}/${identity.device_id}/${identity.boot_id}/${index}`}
              >
                <p>
                  Node {group.requester} · Device{" "}
                  <code>{identity.device_id}</code> · Boot{" "}
                  <code>{identity.boot_id}</code>
                </p>
                <p>
                  {group.n} samples · {group.excluded_count} excluded · Median{" "}
                  {duration(group.median_us)} · p95 {duration(group.p95_us)}
                </p>
                <TimingEcdf
                  values={group.samples_us}
                  label="requester RTT"
                  axisLabel="RTT"
                />
                <EchoObservationDetails group={group} />
              </div>
            );
          })}
        </section>
      )}
      {rtt !== undefined && (
        <p>
          Requester RTT {duration(rtt)}
          {reason && <> · {timeoutReason(reason)}</>}
        </p>
      )}
      {recovery && (
        <div>
          <p>
            Echo recovery {recovery.verified ? "verified" : "unconfirmed"}
            {recovery.reason && <> · {recovery.reason}</>}
          </p>
          <ul>
            {recovery.controls.map((control) => (
              <li key={control.run_id}>
                <a
                  href={`/api/radio/runs/${encodeURIComponent(control.run_id)}/export`}
                >
                  {control.position === "before"
                    ? "Before timeout"
                    : "After timeout"}{" "}
                  · {duration(control.rtt_us)}
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}
      {cryptoRows.length > 0 && (
        <section aria-label="Local cryptographic operation timing">
          <h4>Local cryptographic operation timing</h4>
          {identification?.payload_bytes != null && (
            <p>{identification.payload_bytes} payload bytes</p>
          )}
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th scope="col">Operation</th>
                  <th scope="col">Samples</th>
                  <th scope="col">Median</th>
                  <th scope="col">p95</th>
                  <th scope="col">Minimum</th>
                  <th scope="col">Maximum</th>
                </tr>
              </thead>
              <tbody>
                {cryptoRows.map((row) => (
                  <tr key={row.path}>
                    <th scope="row">{row.label}</th>
                    <td>{row.n}</td>
                    <td>{duration(row.median_us)}</td>
                    <td>{duration(row.p95_us)}</td>
                    <td>{duration(row.min_us)}</td>
                    <td>{duration(row.max_us)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </>
  );
}
