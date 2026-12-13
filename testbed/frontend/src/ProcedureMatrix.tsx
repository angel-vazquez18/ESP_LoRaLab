import {
  useRef,
  useState,
  type ComponentProps,
  type SetStateAction,
} from "react";
import ModelComparison, { type ModelComparisonData } from "./ModelComparison";
import ProcedureModelTimingEvidence, {
  ModelHostTimingEvidence,
  ModelTimingDeclaration,
} from "./ProcedureModelTimingEvidence";
import ProcedureEvidenceFields, {
  attendedSlots,
  prepareEvidence,
  slotKey,
  type EvidenceDrafts,
  type EvidenceSelection,
} from "./ProcedureEvidenceFields";
import RFSweepComparison, { type SweepComparison } from "./RFSweepComparison";
import RFControlledEvidence from "./RFControlledEvidence";
import ProcedureResourceResults, {
  type ProcedureResourceMeasurements,
} from "./ProcedureResourceResults";
import ProcedurePacketResourceEvidence, {
  type PacketResourceMeasurements,
} from "./ProcedurePacketResourceEvidence";
import ProcedureTimingResults, {
  ProcedureProtectionResults,
  ProcedureNumberedPackets,
  ProcedureRetryResults,
  type NumberedPacketEvidence,
  type ProtectionVectorCheck,
  type ProcedureTimingMeasurements,
  type RetryBudget,
  type RetryObservations,
} from "./ProcedureTimingResults";
import ProcedureLocalAudio, {
  type LocalAudioEvidence,
} from "./ProcedureLocalAudio";
import ProcedureAudioEvidence from "./ProcedureAudioEvidence";
import ProcedureInstrumentEvidence from "./ProcedureInstrumentEvidence";
import ProcedureReferenceListening from "./ProcedureReferenceListening";
import ProcedureSustainedVoice, {
  type SustainedProfile,
} from "./ProcedureSustainedVoice";
import ProcedureVoiceTransferEvidence from "./ProcedureVoiceTransferEvidence";
import ProcedureKnownData from "./ProcedureKnownData";
import ProcedureSavedRejection from "./ProcedureSavedRejection";
import ProcedureLabTrialEvidence from "./ProcedureLabTrialEvidence";
import {
  ProcedureSec04CaseRecovery,
  ProcedureSec04RunRecovery,
  type Sec04CaseRecovery,
  type Sec04RunRecovery,
} from "./ProcedureSec04Recovery";
import ProcedureSerialSetup, {
  type ProcedureSerialSelection,
} from "./ProcedureSerialSetup";

export type MatrixOption = {
  groups: string[];
  kind:
    | "serial"
    | "local"
    | "link"
    | "campaign"
    | "memory"
    | "voice"
    | "voice_local";
  choose_security: boolean;
};

export type MatrixRunSummary = {
  id: string;
  catalog_id: string;
  status: string;
  assessment: string;
  procedure_revision?: string | null;
  case_count?: number;
  completed_cases?: number;
  active_case?: string | null;
  cases?: MatrixCase[];
  model_host_timing_finalization?: string;
  time02_reset_operator_action?: { role: "A" | "B" };
};

type SerialTransport = "native_usb" | "uart";

const transportLabels: Record<SerialTransport, string> = {
  native_usb: "Native USB",
  uart: "UART",
};

type MatrixCase = {
  id: string;
  group: string;
  variant: string;
  repetition: number;
  role: string;
  target_role?: string;
  target_ordinal?: number;
  target_fragment_index?: number;
  target_message_limit?: number | null;
  planning_message_limit?: number | null;
  control_message_bytes?: number | null;
  transport?: SerialTransport;
  message_bytes?: number;
  message_count?: number;
  fragment_payload_bytes?: number;
  public_vector_bytes?: number;
  echo_count?: number;
  echo_blockers?: string[];
  cycles?: number;
  iterations?: number;
  planned_campaign_cases?: number;
  rerun_case_ordinals?: number[];
  campaign_request?: Record<string, unknown>;
  condition?: "normal" | "loaded";
  load_profile?: {
    kind: string;
    profile_id: string;
    profile_sha256: string;
  } | null;
  reset_role?: "A" | "B";
  attended_stages?: { stage: string; requires: string }[];
  matched_rf_observations_required?: number;
  observation_s?: number;
  radio_load_period_s?: number | null;
  retry_budget?: RetryBudget;
  ack_suppression_scope?: {
    valid_ack_suppression: string;
    invalid_or_wrong_reference_ack: "unverified";
  };
  packet_workload_budget?: {
    serialized_sessions: number;
    planned_original_fragments: number;
    total_payload_bytes: number;
    payload_bytes_per_session: number;
    negotiated_payload_limit_bytes: number;
    within_payload_limit: boolean;
    member_window_ms: number;
    total_rf_windows_ms: number;
    modeled_worst_case_us: number;
  };
  known_data_budget?: {
    radio: {
      frequency_hz: number;
      spreading_factor: number;
      bandwidth_hz: number;
      coding_rate_denominator: number;
      tx_power_dbm: number;
    };
    link: { fragment_payload_bytes: number; ack_mode: string };
    security: string;
    member_timeout_ms: number;
    frame_airtime_us: number;
    drain_us: number;
    processing_budget_us: number;
  };
  measurements?: ProcedureTimingMeasurements &
    ProcedureResourceMeasurements &
    NumberedPacketEvidence &
    Partial<RetryObservations> & {
      time02_reset?: { state: string };
      unique_original_delivery_ratio?: number | null;
      unresolved_messages?: number;
      matched_rtt?: { verified: number; timeouts: number; unresolved: number };
      idle_memory?: {
        tracked_resources_restored: boolean | null;
        roles: Record<
          string,
          {
            reason: string | null;
            free_bytes_delta?: {
              internal: number | null;
              psram: number | null;
            };
            artifact_reservation_restored?: boolean | null;
            allocation_failures_delta?: number;
          }
        >;
      };
      power_setting?: {
        requested_driver_dbm: Record<string, number>;
        applied_driver_dbm: Record<string, number> | null;
        declared_board_front_ends: Record<
          string,
          { selected_board_variant?: string | null }
        > | null;
        after_control_idle: { status: string } | null;
        receiver_saturation: {
          reason: string;
          rssi_samples: number;
          snr_samples: number;
        };
      };
      capacity?: { finding: string };
      delivery?: { verified_messages: number | null };
      radio_profile?: SustainedProfile;
      export?: string;
      health?: Record<
        string,
        {
          samples: number;
          reasons: string[];
          max_gap_us?: number;
          node_resources?: {
            measurements: Record<string, { minimum: number; maximum: number }>;
          };
        }
      >;
      observed_host_seconds?: number;
      requested_seconds?: number;
      health_collection_error?: string | null;
      browser_observation?: {
        availability: string;
        reason?: string | null;
        retained_samples?: number;
        js_heap_status?: string;
      };
      host_resources_before?: { host_peak_rss_bytes: number };
      host_resources_after?: { host_peak_rss_bytes: number };
      verified_control_series?: { verified: boolean; reason: string | null };
      gap_assessment?: { verified: boolean; reason: string | null };
      planned_loads?: number;
      verified_loads?: number;
      original?: { id: string; cleanup: { confirmed: boolean } };
      recovery?: { id: string };
      fault_to_cleanup_ms?: number;
      faulted_radio_run?: string;
      recovery_radio_run?: string;
      reset_proof?: { procedure_id: string; case_id: string };
      campaign_trials?: number;
      browser_continuity?: { refresh: boolean; navigation: boolean };
      capture_wav?: string;
      decoded_wav?: string;
      encoded_artifact?: string;
      listening?: { heard: "heard" | "not_heard" | "not_checked" };
      voice_inspection?: string;
      serial_health?: {
        complete: boolean;
        samples: number;
        window_us: number | null;
        reasons: string[];
      };
    } & PacketResourceMeasurements;
  ready: boolean;
  blockers: string[];
  status?: string;
  assessment?: string;
  reason?: string;
  timing_assessment?: string;
  memory_recovery?: Sec04CaseRecovery;
  voice_run_id?: string;
  cleanup_verified?: boolean | null;
  run_ids?: string[];
  trial_ids?: string[];
  assertions?: { code: string; outcome: string }[];
};

type MatrixPlan = {
  sha256: string;
  case_count: number;
  ready_case_count: number;
  full_plan: boolean;
  cases: MatrixCase[];
};

type ProtectionMetrics = {
  wire_bytes: number;
  unique_original_delivery_ratio: number;
  sender_transfer_duration_us: number | null;
  goodput_bps: number | null;
};

type ProtectionComparison = {
  group: string;
  direction: string;
  message_bytes: number;
  repetition: number;
  expected_pairs: number;
  matched_pairs: number;
  timed_pairs: number;
  overhead_bytes?: number;
  tag_bytes_per_protected_frame?: number;
  unprotected?: ProtectionMetrics;
  protected?: ProtectionMetrics;
};

function ProtectionComparisonTable({ rows }: { rows: ProtectionComparison[] }) {
  const metrics = (value?: ProtectionMetrics) =>
    value
      ? [
          `${value.wire_bytes.toLocaleString()} B in DATA frames`,
          `${(100 * value.unique_original_delivery_ratio).toFixed(0)}% delivery`,
          value.sender_transfer_duration_us == null
            ? "Sender timing unavailable"
            : `${(value.sender_transfer_duration_us / 1000).toFixed(1)} ms sender time`,
          value.goodput_bps == null
            ? null
            : `${(value.goodput_bps / 1000).toFixed(1)} kbit/s`,
        ]
          .filter(Boolean)
          .join(" · ")
      : "Insufficient matching evidence";

  return (
    <section aria-label="Matched protection comparison">
      <h4>Protected and unprotected transfer comparison</h4>
      <table>
        <thead>
          <tr>
            <th scope="col">Series</th>
            <th scope="col">Matched / timed</th>
            <th scope="col">Unprotected</th>
            <th scope="col">AES-GCM</th>
            <th scope="col">Added bytes</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr
              key={`${row.group}-${row.direction}-${row.message_bytes}-${row.repetition}`}
            >
              <th scope="row">
                {row.direction.replace("_TO_", " → ")} · {row.message_bytes} B ·
                repeat {row.repetition}
              </th>
              <td>
                {row.matched_pairs}/{row.expected_pairs} · {row.timed_pairs}/
                {row.expected_pairs}
              </td>
              <td>{metrics(row.unprotected)}</td>
              <td>{metrics(row.protected)}</td>
              <td>{row.overhead_bytes ?? "Unavailable"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}

type MatrixPreview = { plan: MatrixPlan; body: string };

type MatrixRun = MatrixPlan &
  MatrixRunSummary & {
    finished_at: string | null;
    hardware_validated: boolean;
    timing_assessment?: string;
    sec04_memory_recovery?: Sec04RunRecovery;
    reason: string | null;
    sweep_comparison?: SweepComparison;
    model_comparison?: ModelComparisonData;
    security_comparison?: ProtectionComparison[];
    public_vector_checks?: ProtectionVectorCheck[];
    time02_reset_recovery_from?: { run_id: string; case_id: string };
    time02_reset_recovery_run_id?: string | null;
  };

type Props = {
  catalogId: string;
  option: MatrixOption;
  active: MatrixRunSummary | null;
  saved: MatrixRunSummary[];
  request: (path: string, options?: RequestInit) => Promise<unknown>;
  pending: boolean;
  online: boolean;
  benchBusy: boolean;
  references: { id: string; name: string; sample_count: number }[];
  localAudio?: Pick<
    ComponentProps<typeof ProcedureLocalAudio>,
    "nodes" | "audio" | "transfers"
  >;
  serialNodes?: ComponentProps<typeof ProcedureSerialSetup>["nodes"];
};

const perPage = 12;
const savedRunIdPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const endpoint = "/api/procedures/matrix";
const runPath = (id: string) =>
  `/api/procedures/runs/${encodeURIComponent(id)}`;

type CaseSelection = {
  ids: ReadonlySet<string>;
  disabled: boolean;
  toggle: (id: string) => void;
};

function CaseHeading({
  row,
  selection,
  packetResource = false,
}: {
  row: MatrixCase;
  selection?: CaseSelection;
  packetResource?: boolean;
}) {
  const title = (
    <>
      {row.group} · {row.variant.replaceAll("_", " ")} ·{" "}
      {row.role.replace("_TO_", " → ")}
      {row.transport && (
        <> · {transportLabels[row.transport] ?? row.transport}</>
      )}{" "}
      · repeat {row.repetition}
      {row.target_role && !packetResource && !row.retry_budget && (
        <> · interrupt Node {row.target_role}</>
      )}
    </>
  );
  return (
    <strong>
      {selection ? (
        <label>
          <input
            type="checkbox"
            checked={selection.ids.has(row.id)}
            disabled={selection.disabled}
            onChange={() => selection.toggle(row.id)}
          />{" "}
          {title}
        </label>
      ) : (
        title
      )}
    </strong>
  );
}

function Cases({
  rows,
  runId,
  exportReady,
  selection,
  referenceListening,
  voiceReview,
  rfControlled,
  modelTiming,
  savedRejection,
  labTrialEvidence,
  online = false,
  protection,
  knownData = false,
  packetResources = false,
  sec04Matched = false,
}: {
  rows: MatrixCase[];
  runId?: string;
  exportReady?: boolean;
  online?: boolean;
  selection?: CaseSelection;
  knownData?: boolean;
  packetResources?: boolean;
  sec04Matched?: boolean;
  protection?: {
    vectorChecks?: ProtectionVectorCheck[];
    comparisons?: ProtectionComparison[];
  };
  rfControlled?: Pick<
    ComponentProps<typeof RFControlledEvidence>,
    "request" | "online" | "pending"
  >;
  modelTiming?: Pick<
    ComponentProps<typeof ProcedureModelTimingEvidence>,
    "request" | "online" | "pending"
  >;
  labTrialEvidence?: Pick<
    ComponentProps<typeof ProcedureLabTrialEvidence>,
    "request" | "online" | "pending"
  >;
  savedRejection?: Pick<
    ComponentProps<typeof ProcedureSavedRejection>,
    "request" | "online" | "pending"
  >;
  referenceListening?: Pick<
    ComponentProps<typeof ProcedureReferenceListening>,
    "request" | "online" | "pending"
  >;
  voiceReview?: Omit<
    ComponentProps<typeof ProcedureVoiceTransferEvidence>,
    "voiceRunId"
  >;
}) {
  const [page, setPage] = useState(0);
  const first = page * perPage;
  return (
    <>
      <ol className="matrix-cases" start={first + 1}>
        {rows.slice(first, first + perPage).map((row) => (
          <li key={row.id}>
            <CaseHeading
              row={row}
              selection={selection}
              packetResource={packetResources && row.group === "C3"}
            />
            <span>
              {row.status
                ? sec04Matched
                  ? `Execution · ${row.status}`
                  : `${row.status} · ${row.assessment}`
                : row.ready
                  ? "Ready"
                  : "Blocked"}
              {typeof row.measurements?.unique_original_delivery_ratio ===
              "number"
                ? ` · ${(100 * row.measurements.unique_original_delivery_ratio).toFixed(1)}% delivered`
                : ""}
              {row.measurements?.unresolved_messages
                ? ` · ${row.measurements.unresolved_messages} unresolved`
                : ""}
              {row.message_bytes &&
              (row.ready || !packetResources || row.group !== "C3")
                ? ` · ${row.message_bytes} bytes`
                : ""}
              {row.message_count && row.message_count > 1
                ? ` · ${row.message_count} messages`
                : ""}
              {row.fragment_payload_bytes && !row.retry_budget
                ? ` · ${row.fragment_payload_bytes} B fragment capacity`
                : ""}
              {Boolean(row.echo_count) && (
                <>
                  {" "}
                  ·{" "}
                  {row.measurements?.matched_rtt
                    ? `${row.measurements.matched_rtt.verified}/${row.echo_count} RTT samples`
                    : `${row.echo_count} planned echoes`}
                </>
              )}
              {row.cycles && row.cycles > 1 ? ` · ${row.cycles} cycles` : ""}
              {row.iterations ? ` · ${row.iterations} iterations` : ""}
              {row.observation_s
                ? ` · ${row.observation_s} seconds of health telemetry`
                : ""}
              {row.radio_load_period_s
                ? ` · Transfer every ${row.radio_load_period_s} seconds`
                : ""}
              {row.planned_campaign_cases
                ? ` · ${row.planned_campaign_cases} campaign cases`
                : ""}
              {row.rerun_case_ordinals?.length
                ? ` · Rerun cases ${row.rerun_case_ordinals.join(", ")}`
                : ""}
            </span>
            {row.packet_workload_budget && (
              <details>
                <summary>Packet workload bounds</summary>
                <p>
                  {row.packet_workload_budget.serialized_sessions} sessions ·{" "}
                  {row.packet_workload_budget.planned_original_fragments.toLocaleString()}{" "}
                  original fragments ·{" "}
                  {row.packet_workload_budget.total_payload_bytes.toLocaleString()}{" "}
                  total payload bytes
                </p>
                <p>
                  {row.packet_workload_budget.payload_bytes_per_session.toLocaleString()}{" "}
                  B per session · negotiated limit{" "}
                  {row.packet_workload_budget.negotiated_payload_limit_bytes.toLocaleString()}{" "}
                  B
                  {row.packet_workload_budget.within_payload_limit
                    ? ""
                    : " · required size exceeds the limit"}
                </p>
                <p>
                  Modeled upper duration{" "}
                  {(
                    row.packet_workload_budget.modeled_worst_case_us / 1_000_000
                  ).toLocaleString()}{" "}
                  s · configured RF windows{" "}
                  {(
                    row.packet_workload_budget.total_rf_windows_ms / 1000
                  ).toLocaleString()}{" "}
                  s total ( {row.packet_workload_budget.member_window_ms / 1000}{" "}
                  s each). Host setup, export and cleanup take additional time.
                </p>
              </details>
            )}
            {row.known_data_budget && (
              <details>
                <summary>Requested modem settings and member budget</summary>
                <p>
                  {row.known_data_budget.radio.frequency_hz / 1_000_000} MHz ·
                  SF{row.known_data_budget.radio.spreading_factor} ·{" "}
                  {row.known_data_budget.radio.bandwidth_hz / 1000} kHz · 4/
                  {row.known_data_budget.radio.coding_rate_denominator} ·{" "}
                  {row.known_data_budget.radio.tx_power_dbm} dBm
                </p>
                <p>
                  {row.known_data_budget.link.fragment_payload_bytes} B fragment
                  limit · security {row.known_data_budget.security} · ACK{" "}
                  {row.known_data_budget.link.ack_mode}
                </p>
                <p>
                  Predicted frame airtime{" "}
                  {row.known_data_budget.frame_airtime_us / 1000} ms · drain{" "}
                  {row.known_data_budget.drain_us / 1000} ms · processing
                  allowance {row.known_data_budget.processing_budget_us / 1000}{" "}
                  ms · per-member timeout{" "}
                  {row.known_data_budget.member_timeout_ms} ms
                </p>
              </details>
            )}
            {row.retry_budget && (
              <ProcedureRetryResults
                budget={row.retry_budget}
                result={row.measurements}
                target={
                  row.target_role &&
                  row.target_ordinal != null &&
                  row.target_fragment_index != null
                    ? {
                        role: row.target_role,
                        ordinal: row.target_ordinal,
                        fragmentIndex: row.target_fragment_index,
                      }
                    : undefined
                }
              />
            )}
            {row.ack_suppression_scope && (
              <p>
                Valid ACK suppression. Invalid or wrong-reference ACK evidence
                is pending.
              </p>
            )}
            {row.measurements && (
              <ProcedureNumberedPackets evidence={row.measurements} />
            )}
            {row.measurements?.serial_health && (
              <details>
                <summary>
                  Periodic health · {row.measurements.serial_health.samples}{" "}
                  samples
                </summary>
                <p>
                  {row.measurements.serial_health.complete
                    ? "Approximately 1 Hz on the recorded device clock"
                    : row.measurements.serial_health.reasons.join(" · ")}
                </p>
              </details>
            )}
            {row.measurements?.idle_memory && (
              <details>
                <summary>
                  Idle memory recovery ·{" "}
                  {row.measurements.idle_memory.tracked_resources_restored ==
                  null
                    ? "unavailable"
                    : row.measurements.idle_memory.tracked_resources_restored
                      ? "tracked resources restored"
                      : "tracked resources changed"}
                </summary>
                <ul>
                  {Object.entries(row.measurements.idle_memory.roles).map(
                    ([role, reading]) => (
                      <li key={role}>
                        Node {role} ·{" "}
                        {reading.reason ??
                          [
                            `Artifact reservations ${reading.artifact_reservation_restored == null ? "unavailable" : reading.artifact_reservation_restored ? "restored" : "changed"}`,
                            `Allocation failures change ${reading.allocation_failures_delta ?? "unavailable"}`,
                            `Free internal heap change ${reading.free_bytes_delta?.internal ?? "unavailable"} B`,
                            `Free PSRAM change ${reading.free_bytes_delta?.psram ?? "unavailable"} B`,
                          ].join(" · ")}
                      </li>
                    ),
                  )}
                </ul>
              </details>
            )}
            {row.measurements?.power_setting && (
              <details>
                <summary>Requested and applied driver power</summary>
                <ul>
                  {Object.entries(
                    row.measurements.power_setting.requested_driver_dbm,
                  ).map(([role, requested]) => {
                    const power = row.measurements?.power_setting;
                    const applied = power?.applied_driver_dbm?.[role];
                    const board =
                      power?.declared_board_front_ends?.[role]
                        ?.selected_board_variant;
                    return (
                      <li key={role}>
                        Node {role} · {requested} dBm requested ·{" "}
                        {applied == null
                          ? "Applied value unavailable"
                          : `${applied} dBm applied`}
                        {board && ` · ${board}`}
                      </li>
                    );
                  })}
                </ul>
                {row.measurements.power_setting.after_control_idle && (
                  <p>
                    Final idle power readback{" "}
                    {row.measurements.power_setting.after_control_idle.status}
                  </p>
                )}
                <p>
                  {
                    row.measurements.power_setting.receiver_saturation
                      .rssi_samples
                  }{" "}
                  RSSI and{" "}
                  {
                    row.measurements.power_setting.receiver_saturation
                      .snr_samples
                  }{" "}
                  SNR samples ·{" "}
                  {row.measurements.power_setting.receiver_saturation.reason}
                </p>
              </details>
            )}
            {row.observation_s && row.measurements?.health && (
              <span>
                {Object.entries(row.measurements.health)
                  .map(
                    ([role, health]) =>
                      `Node ${role} · ${health.samples} health samples`,
                  )
                  .join(" · ")}
                {row.measurements.planned_loads
                  ? ` · ${row.measurements.verified_loads}/${row.measurements.planned_loads} transfers verified`
                  : ""}
              </span>
            )}
            {row.measurements?.verified_control_series && (
              <details>
                <summary>Control and recovery evidence</summary>
                <p>
                  {row.measurements.verified_control_series.verified
                    ? "Verified payloads on fresh, matched sessions"
                    : (row.measurements.verified_control_series.reason ??
                      "Matched recovery is unavailable")}
                </p>
                {row.measurements.gap_assessment && (
                  <p>
                    {row.measurements.gap_assessment.verified
                      ? "Verified telemetry omission. Dependent delivery and rate measurements are unavailable."
                      : (row.measurements.gap_assessment.reason ??
                        "Gap verification is unavailable")}
                  </p>
                )}
              </details>
            )}
            {row.measurements?.observed_host_seconds != null &&
              row.measurements.health && (
                <details>
                  <summary>Observed stability and node buffers</summary>
                  <p>
                    {row.measurements.observed_host_seconds.toFixed(2)} s
                    observed · {row.measurements.requested_seconds} s requested
                  </p>
                  {row.measurements.health_collection_error && (
                    <p role="alert">
                      {row.measurements.health_collection_error}
                    </p>
                  )}
                  {row.measurements.browser_observation && (
                    <p>
                      Dashboard resource evidence{" "}
                      {row.measurements.browser_observation.availability}
                      {row.measurements.browser_observation.retained_samples !=
                        null &&
                        ` · ${row.measurements.browser_observation.retained_samples} observed samples`}
                      {row.measurements.browser_observation.js_heap_status ===
                        "unavailable" && " · Browser heap unavailable"}
                      {row.measurements.browser_observation.reason &&
                        ` · ${row.measurements.browser_observation.reason.replaceAll("_", " ")}`}
                    </p>
                  )}
                  <ul>
                    {Object.entries(row.measurements.health).map(
                      ([role, health]) => {
                        const queue =
                          health.node_resources?.measurements.serial_tx_queued;
                        return (
                          <li key={role}>
                            Node {role} · Maximum health interval{" "}
                            {health.max_gap_us == null
                              ? "unavailable"
                              : `${(health.max_gap_us / 1000).toFixed(1)} ms`}{" "}
                            · Observed serial transmit queue{" "}
                            {queue == null
                              ? "unavailable"
                              : `${queue.minimum}–${queue.maximum} B`}
                            {health.reasons.length > 0 &&
                              ` · ${health.reasons.join(" · ")}`}
                          </li>
                        );
                      },
                    )}
                  </ul>
                  {row.measurements.host_resources_before &&
                    row.measurements.host_resources_after && (
                      <p>
                        Host peak resident memory ·{" "}
                        {row.measurements.host_resources_before.host_peak_rss_bytes.toLocaleString()}{" "}
                        B before ·{" "}
                        {row.measurements.host_resources_after.host_peak_rss_bytes.toLocaleString()}{" "}
                        B after
                      </p>
                    )}
                </details>
              )}
            {row.measurements?.radio_profile &&
            "source_trace" in row.measurements.radio_profile ? (
              <ProcedureSustainedVoice
                profile={row.measurements.radio_profile}
                windowReview={
                  runId && exportReady && row.measurements.radio_profile.matched
                    ? { runId, caseId: row.id, online }
                    : undefined
                }
                rawCaseExport={
                  runId && exportReady
                    ? `${runPath(runId)}/export/zip?case_id=${encodeURIComponent(row.id)}&include_voice03_raw=true`
                    : undefined
                }
              />
            ) : (
              row.measurements?.capacity && (
                <span>
                  Queue assessment{" "}
                  {row.measurements.capacity.finding.replaceAll("_", " ")}
                  {row.measurements.delivery?.verified_messages != null &&
                    ` · ${row.measurements.delivery.verified_messages} verified messages`}
                </span>
              )
            )}
            {row.measurements?.browser_continuity && (
              <span>
                Navigation{" "}
                {row.measurements.browser_continuity.navigation
                  ? "observed"
                  : "unobserved"}
                {" · "}Refresh{" "}
                {row.measurements.browser_continuity.refresh
                  ? "observed"
                  : "unobserved"}
              </span>
            )}
            {row.measurements?.capture_wav && (
              <>
                <a href={row.measurements.capture_wav}>
                  {row.group === "C4"
                    ? "Recovery capture WAV"
                    : "Original microphone WAV"}
                </a>
                {row.measurements.decoded_wav && (
                  <a href={row.measurements.decoded_wav}>Decoded WAV</a>
                )}
                {row.measurements.encoded_artifact && (
                  <a href={row.measurements.encoded_artifact}>Codec 2 bytes</a>
                )}
                {row.measurements.listening && (
                  <span>
                    Playback{" "}
                    {row.measurements.listening.heard.replaceAll("_", " ")}
                  </span>
                )}
              </>
            )}
            {!voiceReview && row.measurements?.voice_inspection && (
              <a href={row.measurements.voice_inspection}>
                Voice transfer and matched data evidence
              </a>
            )}
            {voiceReview && row.voice_run_id && exportReady && (
              <ProcedureVoiceTransferEvidence
                {...voiceReview}
                voiceRunId={row.voice_run_id}
              />
            )}
            {referenceListening &&
              runId &&
              exportReady &&
              row.group === "C3" && (
                <ProcedureReferenceListening
                  {...referenceListening}
                  runId={runId}
                  caseId={row.id}
                />
              )}
            {referenceListening && runId && exportReady && (
              <>
                <ProcedureAudioEvidence
                  {...referenceListening}
                  runId={runId}
                  caseId={row.id}
                />
                {row.status === "completed" && (
                  <ProcedureInstrumentEvidence
                    {...referenceListening}
                    runId={runId}
                    caseId={row.id}
                  />
                )}
              </>
            )}
            {row.measurements?.export && (
              <a href={row.measurements.export}>Source assessment</a>
            )}
            {row.measurements?.faulted_radio_run &&
              row.measurements.recovery_radio_run && (
                <>
                  <span>
                    Peer cleanup confirmed in{" "}
                    {row.measurements.fault_to_cleanup_ms?.toFixed(1)} ms
                  </span>
                  <a
                    href={`/api/radio/runs/${row.measurements.faulted_radio_run}/export`}
                  >
                    Interrupted transfer archive
                  </a>
                  <a
                    href={`/api/radio/runs/${row.measurements.recovery_radio_run}/export`}
                  >
                    Recovery transfer archive
                  </a>
                </>
              )}
            {row.measurements?.original && row.measurements.recovery && (
              <>
                {row.measurements.campaign_trials && (
                  <span>
                    {row.measurements.campaign_trials} campaign trials retained
                  </span>
                )}
                <span>
                  Original cleanup{" "}
                  {row.measurements.original.cleanup.confirmed
                    ? "confirmed"
                    : "unconfirmed"}
                </span>
                <a
                  href={`/api/physical-campaigns/executions/${row.measurements.original.id}/export`}
                >
                  Interrupted campaign evidence
                </a>
                <a
                  href={`/api/physical-campaigns/executions/${row.measurements.recovery.id}/export`}
                >
                  Recovery campaign evidence
                </a>
              </>
            )}
            {row.measurements?.reset_proof && (
              <a
                href={`${runPath(row.measurements.reset_proof.procedure_id)}/evidence?case_id=${encodeURIComponent(row.measurements.reset_proof.case_id)}`}
              >
                Stale-boot rejection evidence
              </a>
            )}
            {!runId && row.campaign_request && (
              <a
                href={`data:application/json,${encodeURIComponent(JSON.stringify(row.campaign_request, null, 2))}`}
                download={`${row.id}-campaign.json`}
              >
                Download campaign setup
              </a>
            )}
            {(row.reason || row.blockers.length > 0) && (
              <span>{row.reason || row.blockers.join(" · ")}</span>
            )}
            {row.attended_stages && (
              <details>
                <summary>
                  {row.condition === "loaded" ? "Loaded" : "Normal"} timing
                  condition and attended steps
                </summary>
                {row.load_profile && (
                  <dl>
                    <dt>Declared load profile</dt>
                    <dd>
                      {row.load_profile.kind} · {row.load_profile.profile_id}
                    </dd>
                    <dt>Declared load profile SHA-256</dt>
                    <dd>
                      <code>{row.load_profile.profile_sha256}</code>
                    </dd>
                  </dl>
                )}
                {(row.matched_rf_observations_required ?? 0) > 0 && (
                  <p>
                    {row.matched_rf_observations_required} matched RF
                    observations
                  </p>
                )}
                <ul>
                  {row.attended_stages.map((stage) => (
                    <li key={stage.stage}>{stage.requires}</li>
                  ))}
                </ul>
              </details>
            )}
            {sec04Matched && (
              <ProcedureSec04CaseRecovery
                report={row.memory_recovery}
                timingAssessment={row.timing_assessment}
              />
            )}
            {runId && (
              <ProcedureTimingResults measurements={row.measurements} />
            )}
            {protection && (
              <ProcedureProtectionResults
                caseData={row}
                vectorChecks={protection.vectorChecks}
                comparisons={protection.comparisons}
                runId={runId}
                exportReady={exportReady}
              />
            )}
            {runId && exportReady && row.group === "C3" && rfControlled && (
              <RFControlledEvidence
                runId={runId}
                caseId={row.id}
                {...rfControlled}
              />
            )}
            {runId && exportReady && row.group === "C2" && modelTiming && (
              <ProcedureModelTimingEvidence
                runId={runId}
                caseId={row.id}
                {...modelTiming}
              />
            )}
            {runId && exportReady && row.group === "C3" && modelTiming && (
              <ModelHostTimingEvidence
                key={`${runId}:${row.id}`}
                runId={runId}
                caseId={row.id}
                {...modelTiming}
              />
            )}
            {runId && (
              <ProcedureResourceResults
                measurements={row.measurements}
                knownDataCase={knownData ? row : undefined}
              />
            )}
            {packetResources && row.group === "C3" && (
              <ProcedurePacketResourceEvidence
                row={row}
                inspected={Boolean(runId)}
              />
            )}
            {Boolean(row.echo_blockers?.length) && (
              <span>
                Matched RTT unavailable · {row.echo_blockers?.join(" · ")}
              </span>
            )}
            {runId && (
              <a
                href={`${runPath(runId)}/evidence?case_id=${encodeURIComponent(row.id)}`}
              >
                Case evidence
              </a>
            )}
            {labTrialEvidence &&
              runId &&
              exportReady &&
              Boolean(row.trial_ids?.length) && (
                <ProcedureLabTrialEvidence
                  runId={runId}
                  trialIds={row.trial_ids ?? []}
                  {...labTrialEvidence}
                />
              )}
            {savedRejection &&
              runId &&
              exportReady &&
              row.status === "completed" &&
              (row.group === "C1" || row.group === "C2") && (
                <ProcedureSavedRejection
                  runPath={runPath(runId)}
                  caseId={row.id}
                  {...savedRejection}
                />
              )}
            {runId && exportReady && !protection && (
              <a
                href={`${runPath(runId)}/export/zip?case_id=${encodeURIComponent(row.id)}`}
              >
                Export case evidence ZIP
              </a>
            )}
          </li>
        ))}
      </ol>
      {rows.length > perPage && (
        <div className="matrix-pagination">
          <button
            className="button secondary"
            disabled={page === 0}
            onClick={() => setPage(page - 1)}
          >
            Previous cases
          </button>
          <span>
            {first + 1}–{Math.min(first + perPage, rows.length)} of{" "}
            {rows.length}
          </span>
          <button
            className="button secondary"
            disabled={first + perPage >= rows.length}
            onClick={() => setPage(page + 1)}
          >
            Next cases
          </button>
        </div>
      )}
    </>
  );
}

export default function ProcedureMatrix({
  catalogId,
  option,
  active,
  saved,
  request,
  pending,
  online,
  benchBusy,
  references,
  localAudio,
  serialNodes,
}: Props) {
  const [group, setGroup] = useState("");
  const [role, setRole] = useState<EvidenceSelection["role"]>("both");
  const [transport, setTransport] = useState<SerialTransport | "both">(
    "native_usb",
  );
  const [direction, setDirection] =
    useState<EvidenceSelection["direction"]>("both");
  const [security, setSecurity] = useState("none");
  const clockPlan = catalogId === "TIME-02";
  const [loadKind, setLoadKind] = useState<"" | "audio" | "processing">("");
  const [loadId, setLoadId] = useState("");
  const [loadHash, setLoadHash] = useState("");
  const [timingRepetitions, setTimingRepetitions] = useState(3);
  const [size, setSize] = useState("quick");
  const [modelMessageSize, setModelMessageSize] = useState("");
  const modelDelivery = catalogId === "MODEL-01" && group === "C3";
  const [echoMode, setEchoMode] = useState("default");
  const [rerunSlots, setRerunSlots] = useState<number[]>([1, 6]);
  const canChooseRerun = catalogId === "IF-03" && (!group || group === "C7");
  const [evidenceDrafts, setEvidenceDrafts] = useState<EvidenceDrafts>({});
  const [evidenceSlot, setEvidenceSlot] = useState("");
  const [evidenceError, setEvidenceError] = useState("");
  const rfSweep = /^RF-0[1-4]$/.test(catalogId);
  const [referenceIds, setReferenceIds] = useState<string[]>([]);
  const [preview, setPreview] = useState<MatrixPreview | null>(null);
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string> | null>(
    null,
  );
  const [selectedPreview, setSelectedPreview] = useState<MatrixPreview | null>(
    null,
  );
  const [selectionError, setSelectionError] = useState("");
  const [matrixPending, setMatrixPending] = useState(false);
  const requestInFlight = useRef(false);
  const previewRevision = useRef(0);
  const startablePreview = useRef<MatrixPreview | null>(null);
  const controlsPending = pending || matrixPending;
  const [inspected, setInspected] = useState<MatrixRun | null>(null);
  const [savedRunId, setSavedRunId] = useState("");
  const [inspectionError, setInspectionError] = useState("");
  const inspectionInFlight = useRef(false);
  const [inspecting, setInspecting] = useState(false);
  const [resetEnrollmentRun, setResetEnrollmentRun] = useState("");
  const memory = option.kind === "memory";
  const local =
    option.kind === "serial" ||
    option.kind === "local" ||
    option.kind === "voice_local" ||
    (memory && (group === "C1" || group === "C3"));
  const fixedSource = catalogId === "VOICE-03";
  const referenceLimit = fixedSource ? 1 : 3;
  const voice =
    (option.kind === "voice" && (fixedSource || group !== "C2")) ||
    (option.kind === "voice_local" && (!group || group === "C3"));
  const stability = catalogId === "OPS-01" && group === "C6";
  const selectDirection =
    option.kind === "link" ||
    option.kind === "voice" ||
    (memory && !local) ||
    stability;
  const currentEvidenceSlots = attendedSlots({
    catalogId,
    group,
    role,
    direction: selectDirection ? direction : "both",
    quick: size === "quick",
  });
  const recent = saved.filter(
    (run) =>
      run.catalog_id === catalogId &&
      run.procedure_revision &&
      run.id !== active?.id,
  );

  function clearPreview() {
    previewRevision.current++;
    startablePreview.current = null;
    setPreview(null);
    setSelectedIds(null);
    setSelectedPreview(null);
    setSelectionError("");
  }

  function attachLocalAudio(row: LocalAudioEvidence) {
    const slot = attendedSlots({
      catalogId: "VOICE-01",
      group: row.group,
      role: row.role,
      direction: "both",
      quick: false,
    }).find(
      ({ coordinates }) =>
        "utterance" in coordinates &&
        coordinates.utterance === row.utterance &&
        coordinates.repetition === row.repetition,
    );
    if (!slot) return;
    const key = slotKey(slot);
    setEvidenceDrafts((drafts) => ({
      ...drafts,
      [key]: {
        capture: row.capture,
        codec: row.codec,
        playback: row.playback,
      },
    }));
    if (group && group !== row.group) setGroup(row.group);
    if (role !== "both" && role !== row.role) setRole(row.role);
    if (row.repetition !== 1) setSize("default");
    setEvidenceSlot(key);
    setEvidenceError("");
    clearPreview();
  }

  function selectSerialScope(scope: ProcedureSerialSelection) {
    if (requestInFlight.current || controlsPending || benchBusy) return;
    setRole(scope.role);
    setTransport(scope.transport);
    clearPreview();
  }

  function changeSelection(ids: SetStateAction<ReadonlySet<string> | null>) {
    if (requestInFlight.current) return;
    previewRevision.current++;
    startablePreview.current = ids === null ? preview : null;
    setSelectedIds(ids);
    setSelectedPreview(null);
    setSelectionError("");
  }

  function toggleCase(id: string) {
    changeSelection((ids) => {
      const next = new Set(ids);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function sendMatrixRequest<Result>(
    url: string,
    body: string,
    accept: (result: Result | null) => void,
  ) {
    if (!online || pending || requestInFlight.current) return;
    const revision = previewRevision.current;
    requestInFlight.current = true;
    setMatrixPending(true);
    try {
      const result = (await request(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body,
      })) as Result | null;
      if (revision === previewRevision.current) accept(result);
    } finally {
      requestInFlight.current = false;
      setMatrixPending(false);
    }
  }

  async function previewCases() {
    if (!online || pending || requestInFlight.current) return;
    clearPreview();
    const evidence = prepareEvidence(currentEvidenceSlots, evidenceDrafts);
    if (evidence.status !== "ready") {
      setEvidenceSlot(slotKey(evidence.issue));
      setEvidenceError(
        evidence.status === "incomplete"
          ? "Finish or clear the selected case’s evidence IDs before previewing."
          : "Enter the full saved record IDs for the selected case before previewing.",
      );
      return;
    }
    setEvidenceError("");
    const document = {
      catalog_id: catalogId,
      ...(group && { groups: [group] }),
      ...(modelDelivery &&
        modelMessageSize && { subset_sizes: [Number(modelMessageSize)] }),
      ...(canChooseRerun && { rerun_case_ordinals: rerunSlots }),
      ...(local && role !== "both" && { roles: [role] }),
      ...(option.kind === "serial" && {
        transports: transport === "both" ? ["native_usb", "uart"] : [transport],
      }),
      ...(selectDirection &&
        direction !== "both" && { directions: [direction] }),
      ...(option.choose_security && { rf_security: security }),
      ...(clockPlan &&
        timingRepetitions !== 3 && { repetitions: timingRepetitions }),
      ...(clockPlan &&
        loadKind && {
          time02_load_condition: {
            kind: loadKind,
            profile_id: loadId.trim(),
            profile_sha256: loadHash.trim().toLowerCase(),
          },
        }),
      ...(rfSweep &&
        echoMode !== "default" && {
          rf_echoes_per_case:
            echoMode === "skip" ? 0 : size === "quick" ? 1 : 100,
        }),
      ...(voice &&
        referenceIds.length > 0 && { voice_reference_ids: referenceIds }),
      ...evidence.document,
      ...(!clockPlan &&
        size === "quick" && {
          repetitions: 1,
          ...(catalogId === "OPS-01" && { ops_observation_s: 10 }),
          ...(option.kind === "serial"
            ? { valid_cycles: 1 }
            : option.kind === "local"
              ? { diagnostic_iterations: 10 }
              : memory
                ? { memory_window_ms: 1000 }
                : { messages_per_case: catalogId === "PKT-02" ? 4 : 1 }),
        }),
    };
    const body = JSON.stringify(document);
    await sendMatrixRequest<MatrixPlan>(`${endpoint}/preview`, body, (plan) => {
      if (!plan) return;
      const next = { plan, body };
      startablePreview.current = next;
      setPreview(next);
    });
  }

  async function previewSelectedCases() {
    if (
      !preview ||
      !selectedIds?.size ||
      !online ||
      pending ||
      requestInFlight.current
    )
      return;
    const caseIds = preview.plan.cases
      .filter((row) => selectedIds.has(row.id))
      .map((row) => row.id);
    const body = JSON.stringify({
      ...JSON.parse(preview.body),
      case_ids: caseIds,
    });
    startablePreview.current = null;
    setSelectedPreview(null);
    setSelectionError("");
    await sendMatrixRequest<MatrixPlan>(`${endpoint}/preview`, body, (plan) => {
      if (!plan) return;
      if (
        plan.case_count !== caseIds.length ||
        plan.cases.length !== caseIds.length ||
        plan.cases.some((row, index) => row.id !== caseIds[index])
      ) {
        setSelectionError(
          "The returned preview did not match the selected cases. Preview the cases again.",
        );
        return;
      }
      const next = { plan, body };
      startablePreview.current = next;
      setSelectedPreview(next);
    });
  }

  async function startCases() {
    const candidate = selectedIds === null ? preview : selectedPreview;
    if (
      !candidate?.plan.ready_case_count ||
      startablePreview.current !== candidate ||
      !online ||
      pending ||
      benchBusy ||
      requestInFlight.current
    )
      return;

    // A start consumes the preview. The operator can preview again after a refusal.
    startablePreview.current = null;
    await sendMatrixRequest<MatrixRun>(
      `${endpoint}?expected_plan_sha256=${candidate.plan.sha256}`,
      candidate.body,
      (run) => {
        if (run || selectedIds === null) clearPreview();
        else setSelectedPreview(null);
        if (run) setInspected(null);
      },
    );
  }

  async function inspect(id: string) {
    if (!online || controlsPending || inspectionInFlight.current) return;
    inspectionInFlight.current = true;
    setInspecting(true);
    setInspectionError("");
    setInspected(null);
    try {
      const result = (await request(runPath(id))) as MatrixRun | null;
      if (!result) {
        setInspectionError("Could not open the saved procedure run.");
        return;
      }
      if (
        result.id !== id ||
        result.catalog_id !== catalogId ||
        !result.procedure_revision ||
        !result.finished_at ||
        !Array.isArray(result.cases)
      ) {
        setInspectionError("Choose a finished matrix run for this procedure.");
        return;
      }
      setResetEnrollmentRun("");
      setInspected(result);
    } finally {
      inspectionInFlight.current = false;
      setInspecting(false);
    }
  }

  const runPreview = selectedIds === null ? preview : selectedPreview;
  const activeCase = active?.cases?.find(({ id }) => id === active.active_case);
  const validSavedRunId = savedRunIdPattern.test(savedRunId.trim());
  const invalidResetSelection =
    catalogId === "TIME-02" &&
    runPreview?.plan.cases.some((row) => row.group === "C5" && row.ready) &&
    (selectedIds === null || runPreview.plan.cases.length !== 1);
  const resetHandoff = inspected?.cases.find(
    (row) => row.measurements?.time02_reset?.state === "awaiting_reenrollment",
  );
  const resetRecovery = inspected?.time02_reset_recovery_run_id;
  const originalReset = inspected?.time02_reset_recovery_from?.run_id;
  const refreshed = selectedPreview
    ? new Map(selectedPreview.plan.cases.map((row) => [row.id, row]))
    : null;

  return (
    <section
      className="panel physical-check matrix-panel"
      aria-label="Procedure matrix"
    >
      <h3>Procedure matrix</h3>
      {serialNodes && (
        <ProcedureSerialSetup
          nodes={serialNodes}
          online={online}
          disabled={controlsPending || benchBusy}
          onSelectScope={selectSerialScope}
        />
      )}
      {localAudio && (
        <ProcedureLocalAudio
          {...localAudio}
          request={request}
          pending={controlsPending}
          online={online}
          benchBusy={benchBusy}
          onAttach={attachLocalAudio}
        />
      )}
      <form
        className="physical-controls"
        onChange={() => {
          clearPreview();
          setEvidenceError("");
        }}
        onSubmit={(event) => {
          event.preventDefault();
          void previewCases();
        }}
      >
        {catalogId === "IF-02" ? (
          <ProcedureKnownData
            groups={option.groups}
            group={group}
            disabled={controlsPending}
            onGroupChange={setGroup}
          />
        ) : (
          <label>
            Case group
            <select
              value={group}
              disabled={controlsPending}
              onChange={(event) => setGroup(event.target.value)}
            >
              <option value="">Default groups</option>
              {option.groups.map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          </label>
        )}
        {canChooseRerun && (
          <fieldset className="matrix-references">
            <legend>IF-03 C7 cases to rerun</legend>
            {[1, 2, 3, 4, 5, 6].map((ordinal) => (
              <label key={ordinal}>
                <input
                  type="checkbox"
                  checked={rerunSlots.includes(ordinal)}
                  disabled={
                    controlsPending ||
                    (rerunSlots.includes(ordinal)
                      ? rerunSlots.length === 1
                      : rerunSlots.length === 5)
                  }
                  onChange={(event) => {
                    const checked = event.target.checked;
                    setRerunSlots((previous) =>
                      checked
                        ? [...previous, ordinal]
                        : previous.filter((item) => item !== ordinal),
                    );
                  }}
                />
                Case {ordinal} · repetition {Math.ceil(ordinal / 2)} ·{" "}
                {ordinal % 2 ? "A → B" : "B → A"}
              </label>
            ))}
          </fieldset>
        )}
        {modelDelivery && (
          <label>
            Delivery payload size
            <select
              value={modelMessageSize}
              disabled={controlsPending}
              onChange={(event) => setModelMessageSize(event.target.value)}
            >
              <option value="">All authored sizes</option>
              <option value="64">64 bytes</option>
              <option value="160">160 bytes</option>
              <option value="1200">1200 bytes</option>
            </select>
          </label>
        )}
        {!clockPlan && (
          <label>
            Workload
            <select
              value={size}
              disabled={controlsPending}
              onChange={(event) => setSize(event.target.value)}
            >
              <option value="quick">Quick check</option>
              <option value="default">Procedure defaults</option>
            </select>
          </label>
        )}
        {clockPlan && (
          <>
            <label>
              Timing repetitions
              <select
                value={timingRepetitions}
                disabled={controlsPending}
                onChange={(event) =>
                  setTimingRepetitions(Number(event.target.value))
                }
              >
                <option value={3}>3 (procedure default)</option>
                <option value={2}>2</option>
                <option value={1}>1</option>
              </select>
            </label>
            <label>
              Representative load
              <select
                value={loadKind}
                disabled={controlsPending}
                onChange={(event) =>
                  setLoadKind(event.target.value as "" | "audio" | "processing")
                }
              >
                <option value="">Undeclared</option>
                <option value="audio">Audio</option>
                <option value="processing">Processing</option>
              </select>
            </label>
            {loadKind && (
              <>
                <label>
                  Load profile ID
                  <input
                    value={loadId}
                    onChange={(event) => setLoadId(event.target.value)}
                    disabled={controlsPending}
                    pattern="[A-Za-z0-9][A-Za-z0-9._\-]{0,95}"
                    required
                  />
                </label>
                <label>
                  Load profile SHA-256
                  <input
                    value={loadHash}
                    onChange={(event) => setLoadHash(event.target.value)}
                    disabled={controlsPending}
                    pattern="[A-Fa-f0-9]{64}"
                    required
                  />
                </label>
              </>
            )}
          </>
        )}
        {local && (
          <label>
            Node
            <select
              value={role}
              disabled={controlsPending}
              onChange={(event) =>
                setRole(event.target.value as EvidenceSelection["role"])
              }
            >
              <option value="both">A and B</option>
              <option value="A">A</option>
              <option value="B">B</option>
            </select>
          </label>
        )}
        {option.kind === "serial" && (
          <label>
            Transport
            <select
              value={transport}
              disabled={controlsPending}
              onChange={(event) => {
                setTransport(event.target.value as SerialTransport | "both");
              }}
            >
              <option value="native_usb">Native USB</option>
              <option value="uart">UART</option>
              <option value="both">Both transports</option>
            </select>
          </label>
        )}
        {selectDirection && (
          <label>
            Direction
            <select
              value={direction}
              disabled={controlsPending}
              onChange={(event) =>
                setDirection(
                  event.target.value as EvidenceSelection["direction"],
                )
              }
            >
              <option value="both">Both directions</option>
              <option value="A_TO_B">A → B</option>
              <option value="B_TO_A">B → A</option>
            </select>
          </label>
        )}
        {voice && (
          <fieldset className="matrix-references">
            <legend>
              {fixedSource
                ? "Three-second reference clip"
                : "Three-second reference clips"}
            </legend>
            {references.filter((entry) => entry.sample_count === 24000)
              .length === 0 && (
              <p>Upload a 24,000-sample reference in Voice workspace.</p>
            )}
            {references
              .filter((entry) => entry.sample_count === 24000)
              .map((entry) => (
                <label key={entry.id}>
                  <input
                    type="checkbox"
                    checked={referenceIds.includes(entry.id)}
                    disabled={
                      controlsPending ||
                      (referenceIds.length >= referenceLimit &&
                        !referenceIds.includes(entry.id))
                    }
                    onChange={(event) =>
                      setReferenceIds(
                        event.target.checked
                          ? [...referenceIds, entry.id]
                          : referenceIds.filter((id) => id !== entry.id),
                      )
                    }
                  />
                  {entry.name}
                </label>
              ))}
          </fieldset>
        )}
        {rfSweep && (
          <p>
            Record placement, antennas, and power supply before the first
            baseline. Keep the setup fixed through the final baseline and save
            the conditions observed for each direction and repetition.
          </p>
        )}
        {catalogId === "RF-04" && (
          <p>
            Verify the board’s supported transmitter settings, RF front end, and
            receiver operating range before the low-power baseline. Retain these
            observations with the after-control evidence.
          </p>
        )}
        {rfSweep && (
          <label>
            Companion round trips
            <select
              value={echoMode}
              disabled={controlsPending}
              onChange={(event) => setEchoMode(event.target.value)}
            >
              <option value="default">Procedure default</option>
              <option value="matched">Match workload count</option>
              <option value="skip">Skip</option>
            </select>
          </label>
        )}
        {option.choose_security && (
          <label>
            Security
            <select
              value={security}
              disabled={controlsPending}
              onChange={(event) => setSecurity(event.target.value)}
            >
              <option value="none">Unprotected</option>
              <option value="aes128_gcm">AES-128-GCM</option>
            </select>
          </label>
        )}
        {currentEvidenceSlots.length > 0 && (
          <ProcedureEvidenceFields
            slots={currentEvidenceSlots}
            drafts={evidenceDrafts}
            selectedKey={evidenceSlot}
            hasPreviewError={Boolean(evidenceError)}
            onSelect={setEvidenceSlot}
            onChange={(drafts) => {
              setEvidenceDrafts(drafts);
              setEvidenceError("");
              clearPreview();
            }}
            pending={controlsPending}
          />
        )}
        {evidenceError && <span role="alert">{evidenceError}</span>}
        <button
          type="submit"
          className="button secondary"
          disabled={!online || controlsPending}
        >
          Preview cases
        </button>
      </form>
      {catalogId === "MODEL-01" && (
        <ModelTimingDeclaration
          request={request}
          online={online}
          pending={controlsPending}
        />
      )}
      {preview && (
        <div className="matrix-plan">
          <p role="status">
            {selectedIds === null ? (
              <>
                {preview.plan.ready_case_count} of {preview.plan.case_count}{" "}
                cases ready ·{" "}
                {preview.plan.full_plan
                  ? "Procedure defaults"
                  : "Selected subset"}
              </>
            ) : selectedPreview ? (
              <>
                {selectedPreview.plan.ready_case_count} of{" "}
                {selectedPreview.plan.case_count} selected cases ready
              </>
            ) : (
              <>
                {selectedIds.size} of {preview.plan.case_count} cases selected.
                Preview the selection to check readiness.
              </>
            )}
          </p>
          {selectionError && <p role="alert">{selectionError}</p>}
          <div className="matrix-pagination">
            {selectedIds === null ? (
              <button
                className="button secondary"
                disabled={controlsPending || preview.plan.case_count === 0}
                onClick={() => changeSelection(new Set())}
              >
                Select exact cases
              </button>
            ) : (
              <>
                <button
                  className="button secondary"
                  disabled={controlsPending}
                  onClick={() => changeSelection(null)}
                >
                  Use whole preview
                </button>
                <button
                  className="button secondary"
                  disabled={controlsPending || selectedIds.size === 0}
                  onClick={() => changeSelection(new Set())}
                >
                  Clear selection
                </button>
                <button
                  className="button secondary"
                  disabled={
                    !online || controlsPending || selectedIds.size === 0
                  }
                  onClick={() => void previewSelectedCases()}
                >
                  Preview selected cases
                </button>
              </>
            )}
            {runPreview && (
              <button
                className="button primary"
                disabled={
                  !online ||
                  controlsPending ||
                  benchBusy ||
                  invalidResetSelection ||
                  runPreview.plan.ready_case_count === 0
                }
                onClick={() => void startCases()}
              >
                {selectedIds === null
                  ? "Run ready cases"
                  : "Run ready selected cases"}
              </button>
            )}
            {invalidResetSelection && (
              <p>Preview exactly one attended TIME-02 reset case to start.</p>
            )}
          </div>
          <Cases
            key={preview.plan.sha256}
            packetResources={catalogId === "PKT-01"}
            protection={catalogId === "SEC-01" ? {} : undefined}
            rows={
              refreshed
                ? preview.plan.cases.map((row) => refreshed.get(row.id) ?? row)
                : preview.plan.cases
            }
            selection={
              selectedIds === null
                ? undefined
                : {
                    ids: selectedIds,
                    disabled: controlsPending,
                    toggle: toggleCase,
                  }
            }
          />
        </div>
      )}
      {active?.catalog_id === catalogId && active.procedure_revision && (
        <div className="physical-history">
          <div>
            <strong role="status">
              {active.model_host_timing_finalization === "pending"
                ? "Checking retained host timing"
                : active.status === "preparing"
                  ? "Preparing host timing"
                  : "Matrix running"}
            </strong>
            <span>
              {active.completed_cases} of {active.case_count} cases settled
            </span>
            {activeCase && (
              <p>
                Active case · <CaseHeading row={activeCase} />
              </p>
            )}
            {active.time02_reset_operator_action && (
              <p role="status">
                If your bench approval is active, reset only node{" "}
                {active.time02_reset_operator_action.role}. Wait for the
                original run to finish before re-enrolling the device.
              </p>
            )}
          </div>
          <button
            className="button secondary"
            disabled={
              !online ||
              active.model_host_timing_finalization === "pending" ||
              (controlsPending && active.status !== "preparing")
            }
            onClick={() =>
              void request(
                `/api/procedures/stop?expected_run_id=${encodeURIComponent(active.id)}`,
                { method: "POST" },
              )
            }
          >
            Stop matrix
          </button>
        </div>
      )}
      <h4>Saved runs</h4>
      <form
        className="physical-controls"
        onSubmit={(event) => {
          event.preventDefault();
          if (validSavedRunId) void inspect(savedRunId.trim());
        }}
      >
        <label>
          Saved matrix run ID
          <input
            value={savedRunId}
            onChange={(event) => {
              setSavedRunId(event.target.value);
              setInspectionError("");
            }}
            disabled={inspecting}
            aria-invalid={Boolean(savedRunId.trim()) && !validSavedRunId}
            autoComplete="off"
            spellCheck={false}
            placeholder="Full run UUID"
          />
        </label>
        <button
          type="submit"
          className="button secondary"
          disabled={
            !online || controlsPending || inspecting || !validSavedRunId
          }
        >
          {inspecting ? "Opening saved run…" : "Open saved run"}
        </button>
      </form>
      {inspectionError && <p role="alert">{inspectionError}</p>}
      {recent.length > 0 && (
        <>
          {recent.map((run) => (
            <div key={run.id} className="physical-history">
              <div>
                <strong>{run.id.slice(0, 8)}</strong>
                <span>
                  {run.model_host_timing_finalization === "pending"
                    ? "Checking retained host timing"
                    : run.catalog_id === "SEC-04"
                      ? `Execution · ${run.status}`
                      : `${run.status} · ${run.assessment}`}
                </span>
              </div>
              <button
                className="button secondary"
                disabled={
                  !online ||
                  controlsPending ||
                  inspecting ||
                  run.model_host_timing_finalization === "pending"
                }
                onClick={() => void inspect(run.id)}
              >
                Inspect cases
              </button>
              {run.model_host_timing_finalization !== "pending" && (
                <a href={`${runPath(run.id)}/export/zip`}>Evidence ZIP</a>
              )}
            </div>
          ))}
        </>
      )}
      {inspected && (
        <div className="matrix-plan">
          <h4>Cases from {inspected.id.slice(0, 8)}</h4>
          <p>
            Run <code>{inspected.id}</code> · Execution {inspected.status} ·
            Assessment {inspected.assessment}
          </p>
          {inspected.model_host_timing_finalization !== "pending" && (
            <a href={`${runPath(inspected.id)}/export/zip`}>
              Export run evidence ZIP
            </a>
          )}
          {inspected.reason && <p>{inspected.reason}</p>}
          {originalReset && (
            <button
              className="button secondary"
              onClick={() => void inspect(originalReset)}
            >
              Inspect original reset stage
            </button>
          )}
          {resetRecovery ? (
            <button
              className="button secondary"
              onClick={() => void inspect(resetRecovery)}
            >
              Inspect linked recovery
            </button>
          ) : (
            resetHandoff && (
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  void sendMatrixRequest<MatrixRun>(
                    `/api/procedures/time-02/reset/${encodeURIComponent(inspected.id)}/recover`,
                    JSON.stringify({
                      case_id: resetHandoff.id,
                      if01_run_id: resetEnrollmentRun.trim(),
                    }),
                    (run) => {
                      if (run) setInspected(null);
                    },
                  );
                }}
              >
                <p>
                  Re-enroll the same physical device as node{" "}
                  {resetHandoff.reset_role}. Keep the peer connection unchanged.
                  Run the IF-01 stale-boot check for the re-enrolled node.
                </p>
                <label>
                  Saved IF-01 run ID
                  <input
                    value={resetEnrollmentRun}
                    onChange={(event) =>
                      setResetEnrollmentRun(event.target.value)
                    }
                    required
                  />
                </label>
                <button
                  className="button primary"
                  disabled={
                    !online ||
                    controlsPending ||
                    benchBusy ||
                    !resetEnrollmentRun.trim()
                  }
                >
                  Start linked TIME-02 recovery
                </button>
              </form>
            )
          )}
          {inspected.catalog_id === "SEC-04" ? (
            <ProcedureSec04RunRecovery
              report={inspected.sec04_memory_recovery}
              timingAssessment={inspected.timing_assessment}
              recordedAssessment={inspected.assessment}
              hardwareValidated={inspected.hardware_validated}
            />
          ) : (
            <p>
              Physical qualification{" "}
              {inspected.hardware_validated ? "recorded" : "pending"}
            </p>
          )}
          {inspected.sweep_comparison && (
            <>
              <RFSweepComparison
                key={`sweep-${inspected.id}`}
                data={inspected.sweep_comparison}
              />
              {Boolean(inspected.sweep_comparison.rtt_metrics?.length) && (
                <RFSweepComparison
                  key={`rtt-${inspected.id}`}
                  data={inspected.sweep_comparison}
                  timing
                />
              )}
            </>
          )}
          {inspected.model_comparison && (
            <ModelComparison
              key={`model-${inspected.id}`}
              data={inspected.model_comparison}
            />
          )}
          {!!inspected.security_comparison?.length && (
            <ProtectionComparisonTable rows={inspected.security_comparison} />
          )}
          <Cases
            key={inspected.id}
            packetResources={catalogId === "PKT-01"}
            sec04Matched={
              inspected.catalog_id === "SEC-04" &&
              Boolean(
                inspected.sec04_memory_recovery || inspected.timing_assessment,
              )
            }
            protection={
              catalogId === "SEC-01"
                ? {
                    vectorChecks: inspected.public_vector_checks,
                    comparisons: inspected.security_comparison,
                  }
                : undefined
            }
            rows={inspected.cases}
            runId={inspected.id}
            online={online}
            exportReady={
              Boolean(inspected.finished_at) &&
              inspected.model_host_timing_finalization !== "pending"
            }
            knownData={catalogId === "IF-02"}
            labTrialEvidence={
              inspected.catalog_id === "SEC-03" ||
              inspected.catalog_id === "PKT-03"
                ? { request, online, pending: controlsPending }
                : undefined
            }
            savedRejection={
              inspected.catalog_id === "SEC-02"
                ? { request, online, pending: controlsPending }
                : undefined
            }
            referenceListening={
              catalogId === "VOICE-01"
                ? { request, online, pending: controlsPending }
                : undefined
            }
            voiceReview={
              catalogId === "VOICE-02"
                ? { request, online, pending: controlsPending }
                : undefined
            }
            rfControlled={
              rfSweep
                ? { request, online, pending: controlsPending }
                : undefined
            }
            modelTiming={
              catalogId === "MODEL-01"
                ? { request, online, pending: controlsPending }
                : undefined
            }
          />
        </div>
      )}
    </section>
  );
}
