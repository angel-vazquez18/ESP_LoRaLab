import { useCallback, useEffect, useRef, useState } from "react";
import VoiceWaveform, { type WaveBin } from "./VoiceWaveform";
import { VoiceStageDistributions, type StageDistribution } from "./VoiceReview";

type Reference = { id: string; name: string; sample_count: number };
type ReferenceDraft = {
  reference_id: string;
  transcript: string;
  microphone_instruction: string;
};
type ReferenceArchive = {
  reference_id: string;
  wav_sha256: string;
  pcm_sha256: string;
  sample_count: 24000;
};
type StudySetup = {
  study_id: string;
  configuration_id: string;
  gain_setting: string;
  listening_level: string;
  playback_equipment: string;
  environment: string;
  seed: number;
  radio: {
    spreading_factor: number;
    bandwidth_hz: number;
    coding_rate_denominator: number;
    tx_power_dbm: number;
  };
  link: { ack_mode: "none" | "stop_wait"; max_retries: number };
};
type Draft = StudySetup & { references: ReferenceDraft[] };
type StudySpec = StudySetup & {
  references: (ReferenceDraft & ReferenceArchive)[];
};
type Direction = "A_TO_B" | "B_TO_A";
type Case = {
  index: number;
  case_id: string;
  reference_id: string;
  source: "reference" | "microphone";
  direction: Direction;
  repetition: number;
  transcript: string;
  microphone_instruction: string | null;
};
type StudyPlan = {
  study: StudySpec;
  plan_sha256: string;
  case_count: number;
  cases: Case[];
};
type Binding = { plan_sha256: string; case_id: string };
type Run = { id: string; voice_study?: Binding };
type Readiness = {
  ready: boolean;
  blockers: string[];
  study_binding: Binding;
  clock_acquisition?: {
    status: "ready" | "unavailable" | "not_applicable";
    reason: string | null;
  };
};
type CheckedCase = { body: string; result: Readiness };
type CaseRuns = Record<string, string[]>;
type Session = { plan: StudyPlan; runs: CaseRuns };
type Rating = {
  listener_id: string;
  clip_code: string;
  audio_sha256: string;
  score: number;
  notes: string;
};
type Clip = { index: number; code: string; wav: string; sha256: string };
type RadioTransfer = {
  radio_run_id: string;
  sender_transfer_window?: { duration_us?: number | null } | null;
  host_transaction_ns?: number | null;
  data_attempt_frame_lengths: number[];
  receiver_reassembly?: {
    reassembly_duration_us: number | null;
    reason?: string | null;
  };
};
type HostStage = { elapsed_ns: number | null; reason: string | null };
type HostVoiceTiming = {
  voice_transaction: HostStage;
  encoded_radio_handoff: HostStage;
};
type ClipRatings = {
  clip_code: string;
  listener_count: number;
  ratings: Rating[];
};
type OneWayLatency = {
  valid: boolean;
  value_us: number | null;
  reason: string | null;
  uncertainty_us?: number | null;
  evidence?: {
    handoff_review?: {
      status: "retained" | "unavailable";
      reason?: string;
      install_acknowledgements_sha256?: string;
      transition_count?: number;
      firmware_semantics?: string;
    };
  };
};
type StudyReport = {
  reviewed_case_count: number;
  cases: (Case & {
    run_id: string | null;
    status: string;
    reasons: string[];
    radio_transfer?: RadioTransfer | null;
    host_timing?: HostVoiceTiming | null;
    one_way_latency?: OneWayLatency | null;
    timing_custody?: {
      status: "retained" | "unavailable";
      reason: string | null;
      receipt_sha256: string | null;
    };
    continuous_clock_custody?: {
      status: "retained" | "unavailable";
      state?: string | null;
      reason?: string | null;
      failure_reason?: string | null;
      clock_fence_confirmed?: boolean | null;
      snapshot_sha256?: string | null;
      archive_sha256?: string | null;
      install_acknowledgements_sha256?: string | null;
    };
  })[];
  one_way_latency: OneWayLatency & {
    valid_case_count?: number;
    microphone_case_count?: number;
  };
  listening_review: {
    runs?: {
      run_id: string;
      ratings: { source: ClipRatings; decoded: ClipRatings };
    }[];
    presentation_order: Clip[];
    stage_distributions?: StageDistribution[];
    rubric: Record<string, string>;
    clip_key: Record<string, { waveform: WaveBin[] | null }>;
    reference_coverage?: {
      rating_exclusions: {
        clip_code: string;
        listener_id: string;
        reason: string;
      }[];
    };
  };
};
type Props = {
  references: Reference[];
  online: boolean;
  pending: boolean;
  benchBusy: boolean;
  activeVoiceId: string | null;
  activeVoiceProgress?: { id: string; stage: string; status: string };
  request: (path: string, options?: RequestInit) => Promise<unknown>;
};

const endpoint = "/api/voice/studies";
const storageKey = "loralab.voice-study.v1";
const sha256 = /^[a-f0-9]{64}$/;
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const directions = { A_TO_B: "A → B", B_TO_A: "B → A" };
const sourceLabels = { reference: "Fixed reference", microphone: "Microphone" };
const textFields = [
  ["study_id", "Study ID", 96],
  ["configuration_id", "Configuration ID", 96],
  ["gain_setting", "Microphone and playback gain", 1000],
  ["listening_level", "Listening level", 1000],
  ["playback_equipment", "Playback equipment", 1000],
  ["environment", "Environment", 1000],
] as const;

const radioChoices = [
  ["spreading_factor", "Spreading factor", [7, 8, 9, 10, 11, 12]],
  ["bandwidth_hz", "Bandwidth", [125000, 250000, 500000]],
  ["coding_rate_denominator", "Coding rate", [5, 6, 7, 8]],
] as const;

const post = (data: unknown) => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(data),
});
const voiceRunPath = (id: string) =>
  `/api/voice/runs/${encodeURIComponent(id)}`;

function VoiceRadioTransfer({ transfer }: { transfer: RadioTransfer }) {
  const sender = transfer.sender_transfer_window?.duration_us;
  const host = transfer.host_transaction_ns;
  const receiver = transfer.receiver_reassembly;
  return (
    <details>
      <summary>Verified protected RF transfer</summary>
      <dl>
        <dt>Sender DATA command to final TX completion</dt>
        <dd>
          {sender == null ? "Unavailable" : `${sender.toLocaleString()} µs`}
        </dd>
        <dt>Host RF configuration through readback and cleanup</dt>
        <dd>
          {host == null
            ? "Unavailable"
            : `${(host / 1_000_000).toLocaleString()} ms`}
        </dd>
        <dt>Observed DATA frame lengths</dt>
        <dd>{transfer.data_attempt_frame_lengths.join(", ")} bytes</dd>
        {receiver && (
          <>
            <dt>Receiver fragment acceptance to application completion</dt>
            <dd>
              {receiver.reassembly_duration_us == null
                ? (receiver.reason ?? "Unavailable")
                : `${receiver.reassembly_duration_us.toLocaleString()} µs`}
            </dd>
          </>
        )}
      </dl>
      <a
        href={`/api/radio/runs/${encodeURIComponent(transfer.radio_run_id)}/export`}
      >
        Export protected RF evidence
      </a>
    </details>
  );
}

function HostVoiceIntervals({ timing }: { timing: HostVoiceTiming }) {
  const fields = [
    ["Voice request admission through cleanup", timing.voice_transaction],
    [
      "Verified encoded source to radio reservation",
      timing.encoded_radio_handoff,
    ],
  ] as const;
  return (
    <details>
      <summary>Host monotonic intervals</summary>
      <dl>
        {fields.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>
              {value.elapsed_ns == null
                ? (value.reason ?? "Unavailable")
                : `${(value.elapsed_ns / 1_000_000).toLocaleString()} ms`}
            </dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

function storedSession(): Session | null {
  try {
    const saved = sessionStorage.getItem(storageKey);
    if (!saved) return null;
    const { plan, runs } = JSON.parse(saved) as Session;
    if (
      !sha256.test(plan.plan_sha256) ||
      !Array.isArray(plan.cases) ||
      !plan.cases.length ||
      plan.study.references.length !== 3
    )
      return null;
    return {
      plan,
      runs: Object.fromEntries(
        plan.cases.flatMap(({ case_id }) => {
          const ids = runs[case_id];
          return Array.isArray(ids)
            ? [[case_id, ids.filter((id) => uuid.test(id))]]
            : [];
        }),
      ),
    };
  } catch {
    return null;
  }
}

function initialDraft(study?: StudySpec): Draft {
  if (study) {
    return {
      ...study,
      references: study.references.map(
        ({ reference_id, transcript, microphone_instruction }) => ({
          reference_id,
          transcript,
          microphone_instruction,
        }),
      ),
    };
  }
  return {
    study_id: "",
    configuration_id: "",
    gain_setting: "",
    listening_level: "",
    playback_equipment: "",
    environment: "",
    seed: 743,
    radio: {
      spreading_factor: 7,
      bandwidth_hz: 125000,
      coding_rate_denominator: 5,
      tx_power_dbm: 14,
    },
    link: { ack_mode: "none", max_retries: 0 },
    references: Array.from({ length: 3 }, () => ({
      reference_id: "",
      transcript: "",
      microphone_instruction: "",
    })),
  };
}

function StudySetupFields({
  draft,
  references,
  disabled,
  onChange,
  onPrepare,
  onCancel,
}: {
  draft: Draft;
  references: Reference[];
  disabled: boolean;
  onChange: (draft: Draft) => void;
  onPrepare: () => void;
  onCancel: (() => void) | null;
}) {
  const eligible = references.filter(
    (reference) => reference.sample_count === 24000,
  );
  function updateReference(index: number, patch: Partial<ReferenceDraft>) {
    onChange({
      ...draft,
      references: draft.references.map((reference, i) =>
        i === index ? { ...reference, ...patch } : reference,
      ),
    });
  }
  function radio(field: keyof StudySetup["radio"], value: string) {
    onChange({ ...draft, radio: { ...draft.radio, [field]: Number(value) } });
  }
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onPrepare();
      }}
    >
      <fieldset className="voice-form" disabled={disabled}>
        <legend>Study setup</legend>
        <div className="voice-fields">
          {textFields.map(([field, label, length]) => (
            <label key={field}>
              {label}
              <input
                value={draft[field]}
                maxLength={length}
                required
                onChange={(event) =>
                  onChange({ ...draft, [field]: event.target.value })
                }
              />
            </label>
          ))}
        </div>
        {eligible.length < 3 && (
          <p>
            Upload three distinct three-second WAV references in Voice before
            preparing a study.
          </p>
        )}
        {draft.references.map((reference, index) => (
          <fieldset className="voice-form" key={index}>
            <legend>Reference {index + 1}</legend>
            <div className="voice-fields">
              <label>
                Reference audio
                <select
                  required
                  value={reference.reference_id}
                  onChange={(event) =>
                    updateReference(index, { reference_id: event.target.value })
                  }
                >
                  <option value="">Choose a three-second WAV</option>
                  {eligible.map(({ id, name }) => (
                    <option
                      key={id}
                      value={id}
                      disabled={draft.references.some(
                        (row, i) => i !== index && row.reference_id === id,
                      )}
                    >
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                Fixed reference transcript
                <input
                  value={reference.transcript}
                  maxLength={1000}
                  required
                  onChange={(event) =>
                    updateReference(index, { transcript: event.target.value })
                  }
                />
              </label>
              <label>
                Microphone utterance and instruction
                <input
                  value={reference.microphone_instruction}
                  maxLength={1000}
                  required
                  onChange={(event) =>
                    updateReference(index, {
                      microphone_instruction: event.target.value,
                    })
                  }
                />
              </label>
            </div>
          </fieldset>
        ))}
        <details className="radio-settings">
          <summary>Radio and listening order settings</summary>
          <div className="voice-fields">
            {radioChoices.map(([field, label, values]) => (
              <label key={field}>
                {label}
                <select
                  value={draft.radio[field]}
                  onChange={(event) => radio(field, event.target.value)}
                >
                  {values.map((value) => (
                    <option key={value} value={value}>
                      {field === "bandwidth_hz"
                        ? `${value / 1000} kHz`
                        : field === "coding_rate_denominator"
                          ? `4/${value}`
                          : value}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            <label>
              Requested power (dBm)
              <input
                type="number"
                min={2}
                max={20}
                required
                value={draft.radio.tx_power_dbm}
                onChange={(event) => radio("tx_power_dbm", event.target.value)}
              />
            </label>
            <label>
              Acknowledgments
              <select
                value={draft.link.ack_mode}
                onChange={(event) => {
                  const ack_mode =
                    event.target.value === "stop_wait" ? "stop_wait" : "none";
                  onChange({
                    ...draft,
                    link: {
                      ...draft.link,
                      ack_mode,
                      max_retries: ack_mode === "none" ? 0 : 2,
                    },
                  });
                }}
              >
                <option value="none">No ACK</option>
                <option value="stop_wait">Stop and wait</option>
              </select>
            </label>
            <label>
              Retries
              <input
                type="number"
                min={0}
                max={5}
                required
                disabled={draft.link.ack_mode === "none"}
                value={draft.link.max_retries}
                onChange={(event) =>
                  onChange({
                    ...draft,
                    link: {
                      ...draft.link,
                      max_retries: Number(event.target.value),
                    },
                  })
                }
              />
            </label>
            <label>
              Listening order seed
              <input
                type="number"
                min={0}
                max={4294967295}
                required
                value={draft.seed}
                onChange={(event) =>
                  onChange({ ...draft, seed: Number(event.target.value) })
                }
              />
            </label>
          </div>
        </details>
        <div className="radio-actions">
          <button
            type="submit"
            className="button primary"
            disabled={eligible.length < 3}
          >
            Prepare study cases
          </button>
          {onCancel && (
            <button
              type="button"
              className="button secondary"
              onClick={onCancel}
            >
              Use prepared study
            </button>
          )}
        </div>
      </fieldset>
    </form>
  );
}

function CaseDelay({ timing }: { timing: OneWayLatency }) {
  if (!timing.valid || timing.value_us == null) {
    const handoff = timing.evidence?.handoff_review;
    return (
      <>
        <p>
          Capture start to receiver playback completion unavailable.
          {timing.reason ? ` ${timing.reason.replaceAll("_", " ")}` : ""}
        </p>
        {handoff && (
          <details>
            <summary>Clock handoff evidence · {handoff.status}</summary>
            {handoff.reason && <p>{handoff.reason}</p>}
            {handoff.transition_count != null && (
              <p>
                Local mapping transitions reviewed · {handoff.transition_count}
              </p>
            )}
            {handoff.firmware_semantics && (
              <p>
                Firmware activation evidence ·{" "}
                {handoff.firmware_semantics.replaceAll("_", " ")}
              </p>
            )}
            {handoff.install_acknowledgements_sha256 && (
              <p>
                Install acknowledgements SHA-256{" "}
                <code>{handoff.install_acknowledgements_sha256}</code>
              </p>
            )}
          </details>
        )}
      </>
    );
  }
  return (
    <p>
      Capture start to receiver playback completion ·{" "}
      {timing.value_us.toLocaleString()} µs
      {timing.uncertainty_us == null
        ? " · Uncertainty unavailable"
        : ` ± ${timing.uncertainty_us.toLocaleString()} µs`}
    </p>
  );
}

function VoiceRatingFindings({
  run,
}: {
  run: NonNullable<StudyReport["listening_review"]["runs"]>[number];
}) {
  const clips = [run.ratings.source, run.ratings.decoded].sort((left, right) =>
    left.clip_code.localeCompare(right.clip_code),
  );
  return (
    <dl>
      {clips.map((clip) => (
        <div key={clip.clip_code}>
          <dt>
            Clip {clip.clip_code} · {clip.listener_count}{" "}
            {clip.listener_count === 1 ? "listener" : "listeners"}
          </dt>
          {clip.ratings.length === 0 ? (
            <dd>No verified ratings</dd>
          ) : (
            clip.ratings.map((rating) => (
              <dd key={rating.listener_id}>
                {rating.listener_id} · {rating.score}/5
                {rating.notes && ` · ${rating.notes}`}
              </dd>
            ))
          )}
        </div>
      ))}
    </dl>
  );
}

function ListeningRatings({
  report,
  ratings,
  disabled,
  onRate,
}: {
  report: StudyReport;
  ratings: Rating[];
  disabled: boolean;
  onRate: (ratings: Rating[]) => void;
}) {
  const [selectedCode, setSelectedCode] = useState("");
  const [listener, setListener] = useState("");
  const [score, setScore] = useState("");
  const [notes, setNotes] = useState("");
  const {
    presentation_order: clips,
    rubric,
    clip_key,
  } = report.listening_review;
  const clip = clips.find(({ code }) => code === selectedCode) ?? clips[0];
  if (!clip)
    return <p>No verified clips are available for listening ratings.</p>;
  const waveform = clip_key[clip.code]?.waveform;
  const saved = ratings.find(
    (rating) =>
      rating.listener_id === listener.trim() && rating.clip_code === clip.code,
  );
  const exclusion =
    report.listening_review.reference_coverage?.rating_exclusions.find(
      (row) =>
        row.listener_id === listener.trim() && row.clip_code === clip.code,
    );
  return (
    <form
      className="voice-review"
      onSubmit={(event) => {
        event.preventDefault();
        onRate([
          ...ratings.filter((rating) => rating !== saved),
          {
            listener_id: listener.trim(),
            clip_code: clip.code,
            audio_sha256: clip.sha256,
            score: Number(score),
            notes: notes.trim(),
          },
        ]);
      }}
    >
      <fieldset className="voice-form" disabled={disabled}>
        <legend>Coded listening ratings</legend>
        <div className="voice-fields">
          <label>
            Clip
            <select
              value={clip.code}
              onChange={(event) => {
                setSelectedCode(event.target.value);
                setScore("");
                setNotes("");
              }}
            >
              {clips.map(({ index, code }) => (
                <option key={code} value={code}>
                  {index} · {code}
                </option>
              ))}
            </select>
          </label>
          <label>
            Listener ID
            <input
              value={listener}
              required
              maxLength={96}
              onChange={(event) => setListener(event.target.value)}
            />
          </label>
          <label>
            Intelligibility score
            <select
              value={score}
              required
              onChange={(event) => setScore(event.target.value)}
            >
              <option value="">Choose a score</option>
              {Object.entries(rubric).map(([value, label]) => (
                <option key={value} value={value}>
                  {value} · {label}
                </option>
              ))}
            </select>
          </label>
          <label>
            Listening notes
            <input
              value={notes}
              maxLength={1000}
              onChange={(event) => setNotes(event.target.value)}
            />
          </label>
        </div>
        {waveform && (
          <VoiceWaveform
            bins={waveform}
            label="Coded listening clip waveform"
          />
        )}
        <audio
          key={clip.code}
          controls
          preload="none"
          src={clip.wav}
          aria-label="Coded listening clip"
        />
        {exclusion ? (
          <p role="status">{exclusion.reason}</p>
        ) : (
          saved && (
            <p>Submitted score {saved.score}/5 for this listener and clip.</p>
          )
        )}
        <div className="radio-actions">
          <button
            type="submit"
            className="button secondary"
            disabled={
              !listener.trim() || !score || (!saved && ratings.length >= 216)
            }
          >
            Record score
          </button>
        </div>
      </fieldset>
    </form>
  );
}

export default function VoiceStudy({
  references,
  online,
  pending,
  benchBusy,
  activeVoiceId,
  activeVoiceProgress,
  request,
}: Props) {
  const [session, setSession] = useState(storedSession);
  const [draft, setDraft] = useState(() => initialDraft(session?.plan.study));
  const [editing, setEditing] = useState(session === null);
  const [selectedCase, setSelectedCase] = useState("");
  const [checked, setChecked] = useState<CheckedCase | null>(null);
  const [microphoneReady, setMicrophoneReady] = useState(false);
  const [requireCalibratedTiming, setRequireCalibratedTiming] = useState(false);
  const [archivedId, setArchivedId] = useState("");
  const [ratings, setRatings] = useState<Rating[]>([]);
  const [report, setReport] = useState<StudyReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const inFlight = useRef(false);
  const accepted = useRef<CheckedCase | null>(null);
  const readinessRevision = useRef(0);
  const disabled = !online || pending || busy;
  const benchUnavailable = benchBusy || Boolean(activeVoiceId);
  const plan = session?.plan;
  const current =
    plan?.cases.find(({ case_id }) => case_id === selectedCase) ??
    plan?.cases[0];
  const attempts = current ? (session?.runs[current.case_id] ?? []) : [];
  const clockAcquisition = checked?.result.clock_acquisition;
  const microphoneCaseBlocked =
    current?.source === "microphone" &&
    (!microphoneReady ||
      (requireCalibratedTiming && clockAcquisition?.status !== "ready"));
  const runId = attempts[0];
  const activeStudyRun =
    activeVoiceId &&
    session &&
    Object.values(session.runs).some((ids) => ids.includes(activeVoiceId))
      ? activeVoiceId
      : null;
  const reviewedRuns = new Map(
    report?.listening_review.runs?.map((run) => [run.run_id, run]),
  );
  const referenceName = (id: string) =>
    references.find((reference) => reference.id === id)?.name ?? id.slice(0, 8);

  const clearReadiness = useCallback(() => {
    readinessRevision.current++;
    accepted.current = null;
    setChecked(null);
    setMicrophoneReady(false);
  }, []);

  useEffect(() => {
    if (!online || benchUnavailable) clearReadiness();
  }, [online, benchUnavailable, clearReadiness]);

  async function perform(action: () => Promise<void>) {
    if (!online || pending || inFlight.current) return;
    inFlight.current = true;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await action();
    } catch (cause) {
      setError(
        cause instanceof Error ? cause.message : "The study action failed.",
      );
    } finally {
      inFlight.current = false;
      setBusy(false);
    }
  }

  function saveSession(next: Session) {
    setSession(next);
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(next));
    } catch {
      setError(
        "This tab could not retain study links across refresh. Keep the run IDs before leaving.",
      );
    }
  }

  function linkRun(id: string) {
    if (!session || !current) return;
    saveSession({
      ...session,
      runs: {
        ...session.runs,
        [current.case_id]: [id, ...attempts.filter((old) => old !== id)],
      },
    });
    setReport(null);
  }

  function matching(binding: Binding | undefined) {
    return Boolean(
      binding &&
      plan &&
      current &&
      binding.plan_sha256 === plan.plan_sha256 &&
      binding.case_id === current.case_id,
    );
  }

  function prepare() {
    void perform(async () => {
      const ids = draft.references.map(({ reference_id }) => reference_id);
      if (
        new Set(ids).size !== 3 ||
        !ids.every((id) =>
          references.some(
            (item) => item.id === id && item.sample_count === 24000,
          ),
        )
      )
        throw new Error("Choose three distinct three-second reference clips.");
      const archives: StudySpec["references"] = [];
      for (const reference of draft.references) {
        const archive = (await request(
          `${endpoint}/references/${encodeURIComponent(reference.reference_id)}`,
        )) as ReferenceArchive | null;
        if (!archive) return;
        if (
          archive.reference_id !== reference.reference_id ||
          archive.sample_count !== 24000
        ) {
          throw new Error(
            "The archived reference does not match the selected three-second clip.",
          );
        }
        archives.push({
          ...archive,
          transcript: reference.transcript,
          microphone_instruction: reference.microphone_instruction,
        });
      }
      const prepared = (await request(
        `${endpoint}/plan`,
        post({ ...draft, references: archives }),
      )) as StudyPlan | null;
      if (!prepared) return;
      const same = prepared.plan_sha256 === session?.plan.plan_sha256;
      saveSession({ plan: prepared, runs: same ? session.runs : {} });
      setDraft(initialDraft(prepared.study));
      if (!same) {
        setSelectedCase("");
        setRatings([]);
        setReport(null);
      }
      clearReadiness();
      setEditing(false);
    });
  }

  function checkCase() {
    if (!plan || !current || editing || benchUnavailable) return;
    void perform(async () => {
      clearReadiness();
      const revision = readinessRevision.current;
      const init = post({
        study: plan.study,
        plan_sha256: plan.plan_sha256,
        case_id: current.case_id,
      });
      const result = (await request(
        `${endpoint}/case/preflight`,
        init,
      )) as Readiness | null;
      if (!result || revision !== readinessRevision.current) return;
      if (!matching(result.study_binding))
        throw new Error(
          "The readiness result does not match the selected study case.",
        );
      const next = { body: init.body, result };
      setChecked(next);
      accepted.current = result.ready ? next : null;
    });
  }

  function startCase() {
    if (
      !current ||
      editing ||
      benchUnavailable ||
      !checked?.result.ready ||
      accepted.current !== checked ||
      microphoneCaseBlocked
    )
      return;
    void perform(async () => {
      clearReadiness();
      const expected = checked.result.clock_acquisition?.status;
      const startBody = JSON.parse(checked.body);
      if (expected === "ready" || expected === "unavailable")
        startBody.expected_clock_acquisition = expected;
      const started = (await request(
        `${endpoint}/case/start`,
        post(startBody),
      )) as Run | null;
      if (!started) return;
      if (!uuid.test(started.id) || !matching(started.voice_study)) {
        throw new Error(
          "The returned voice run could not be linked to this case. Inspect the existing Voice workflow.",
        );
      }
      linkRun(started.id);
      setMessage("Voice case started. Follow the run in the Voice workspace.");
    });
  }

  function attachRun() {
    const id = archivedId.trim().toLowerCase();
    if (!uuid.test(id)) {
      setError("Enter the full saved voice run ID.");
      return;
    }
    void perform(async () => {
      const run = (await request(voiceRunPath(id))) as Run | null;
      if (!run) return;
      if (run.id !== id || !matching(run.voice_study))
        throw new Error(
          "This saved run belongs to a different study plan or case.",
        );
      linkRun(id);
      setArchivedId("");
    });
  }

  function reviewBody(nextRatings: Rating[]) {
    if (!session) return null;
    return {
      study: session.plan.study,
      plan_sha256: session.plan.plan_sha256,
      runs: session.plan.cases.flatMap(({ case_id }) => {
        const run_id = session.runs[case_id]?.[0];
        return run_id ? [{ case_id, run_id }] : [];
      }),
      ratings: nextRatings,
    };
  }

  function review(nextRatings: Rating[]) {
    const body = reviewBody(nextRatings);
    if (!body) return;
    void perform(async () => {
      const result = (await request(
        `${endpoint}/review`,
        post(body),
      )) as StudyReport | null;
      if (result) {
        setRatings(nextRatings);
        setReport(result);
      }
    });
  }

  function exportReview() {
    const body = reviewBody(ratings);
    if (!body) return;
    void perform(async () => {
      const response = await fetch(`${endpoint}/review/export`, post(body));
      if (!response.ok)
        throw new Error("The study export could not be prepared.");
      const bytes = await response.arrayBuffer();
      const digest = Array.from(
        new Uint8Array(await crypto.subtle.digest("SHA-256", bytes)),
        (byte) => byte.toString(16).padStart(2, "0"),
      ).join("");
      if (digest !== response.headers.get("X-Content-SHA256"))
        throw new Error("The study export hash differs from the backend hash.");
      const url = URL.createObjectURL(
        new Blob([bytes], { type: "application/json" }),
      );
      const link = document.createElement("a");
      link.href = url;
      link.download = "voice-study.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setMessage(`Downloaded voice-study.json · SHA-256 ${digest}`);
    });
  }

  return (
    <section
      className="panel voice-runs"
      aria-label="VOICE-04 acquisition and listening study"
    >
      <h2>VOICE-04 acquisition and listening study</h2>
      {activeStudyRun && (
        <div className="radio-actions">
          {activeVoiceProgress?.id === activeStudyRun && (
            <p role="status">
              Voice workflow · {activeVoiceProgress.status.replaceAll("_", " ")}
              {" · "}
              {activeVoiceProgress.stage.replaceAll("_", " ")}
            </p>
          )}
          <button
            className="button secondary"
            disabled={disabled}
            onClick={() => {
              void perform(async () => {
                await request(`${voiceRunPath(activeStudyRun)}/stop`, post({}));
              });
            }}
          >
            Stop active study run
          </button>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      {editing ? (
        <StudySetupFields
          draft={draft}
          references={references}
          disabled={disabled}
          onChange={setDraft}
          onPrepare={prepare}
          onCancel={
            plan
              ? () => {
                  setDraft(initialDraft(plan.study));
                  setEditing(false);
                }
              : null
          }
        />
      ) : (
        plan &&
        current && (
          <>
            <div className="radio-actions">
              <button
                className="button secondary"
                disabled={disabled || Boolean(activeStudyRun)}
                onClick={() => {
                  clearReadiness();
                  setEditing(true);
                }}
              >
                Edit study setup
              </button>
            </div>
            <div className="voice-inspection">
              <p>
                {plan.study.study_id} · {plan.study.configuration_id} ·{" "}
                {plan.case_count} planned cases
              </p>
              <code>{plan.plan_sha256}</code>
              <p>
                Case and run links stay in this tab after refresh. Every start
                requires a fresh readiness check.
              </p>
              <div className="voice-fields">
                <label>
                  Study case
                  <select
                    value={current.case_id}
                    disabled={disabled}
                    onChange={(event) => {
                      clearReadiness();
                      setArchivedId("");
                      setSelectedCase(event.target.value);
                    }}
                  >
                    {plan.cases.map((item) => (
                      <option value={item.case_id} key={item.case_id}>
                        {item.index} · {sourceLabels[item.source]} ·{" "}
                        {referenceName(item.reference_id)} ·{" "}
                        {directions[item.direction]} · repeat {item.repetition}
                        {session?.runs[item.case_id]?.length
                          ? " · Run linked"
                          : ""}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <code>{current.case_id}</code>
              <p>Transcript · {current.transcript}</p>
              {current.source === "microphone" && (
                <>
                  <label className="voice-checkbox">
                    <input
                      type="checkbox"
                      checked={requireCalibratedTiming}
                      disabled={disabled || benchUnavailable}
                      onChange={(event) =>
                        setRequireCalibratedTiming(event.target.checked)
                      }
                    />
                    Require calibrated timing for this microphone case
                  </label>
                  <p>{current.microphone_instruction}</p>
                  <p>
                    Use an approved voice window. Speak when the Voice workflow
                    shows capture and record the observation from the receiving
                    speaker in that workflow.
                  </p>
                  <label className="voice-checkbox">
                    <input
                      type="checkbox"
                      checked={microphoneReady}
                      disabled={
                        disabled || benchUnavailable || !checked?.result.ready
                      }
                      onChange={(event) =>
                        setMicrophoneReady(event.target.checked)
                      }
                    />
                    Source operator is at the microphone and ready for this
                    utterance
                  </label>
                </>
              )}
              {checked &&
                (checked.result.ready ? (
                  <p role="status">Selected case is ready.</p>
                ) : (
                  <ul>
                    {checked.result.blockers.map((blocker, index) => (
                      <li key={index}>{blocker}</li>
                    ))}
                  </ul>
                ))}
              {current.source === "microphone" &&
                clockAcquisition?.status === "ready" && (
                  <p>Paired clock preparation is ready for this case.</p>
                )}
              {current.source === "microphone" &&
                clockAcquisition?.status === "unavailable" && (
                  <p>
                    Calibrated capture-to-playback timing is unavailable.{" "}
                    {clockAcquisition.reason}
                  </p>
                )}
              {current.source === "microphone" &&
                requireCalibratedTiming &&
                checked &&
                clockAcquisition?.status !== "ready" && (
                  <p role="status">
                    Start requires a ready paired clock preparation for this
                    case.
                  </p>
                )}
              <div className="radio-actions">
                <button
                  className="button secondary"
                  disabled={disabled || benchUnavailable}
                  onClick={checkCase}
                >
                  Check case readiness
                </button>
                <button
                  className="button primary"
                  disabled={
                    disabled ||
                    benchUnavailable ||
                    !checked?.result.ready ||
                    microphoneCaseBlocked
                  }
                  onClick={startCase}
                >
                  {current.source === "microphone"
                    ? "Start attended microphone case"
                    : "Start fixed-reference case"}
                </button>
              </div>
              {benchUnavailable && <p>The bench has an active operation.</p>}
              <details className="radio-settings">
                <summary>Link an archived run</summary>
                <div className="voice-fields">
                  <label>
                    Saved voice run ID
                    <input
                      value={archivedId}
                      disabled={disabled}
                      autoComplete="off"
                      spellCheck={false}
                      onChange={(event) => setArchivedId(event.target.value)}
                    />
                  </label>
                  <button
                    className="button secondary"
                    disabled={disabled || !archivedId.trim()}
                    onClick={attachRun}
                  >
                    Verify and link run
                  </button>
                </div>
              </details>
              {runId && (
                <div className="physical-history">
                  {attempts.length > 1 && (
                    <label>
                      Run for this case’s review{" "}
                      <select
                        value={runId}
                        disabled={disabled}
                        onChange={(event) => linkRun(event.target.value)}
                      >
                        {attempts.map((id) => (
                          <option value={id} key={id}>
                            {id}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  <a
                    href={`${voiceRunPath(runId)}/inspection`}
                    target="_blank"
                    rel="noreferrer"
                  >
                    Inspect saved voice run
                  </a>
                </div>
              )}
            </div>
            <div className="voice-review">
              <h3>Study evidence</h3>
              {report?.one_way_latency.microphone_case_count != null && (
                <p>
                  {report.one_way_latency.valid_case_count ?? 0} of{" "}
                  {report.one_way_latency.microphone_case_count} microphone
                  cases have calibrated capture-to-playback timing.
                </p>
              )}
              {!report?.one_way_latency.valid && (
                <p>
                  {report?.one_way_latency.reason ??
                    "Calibrated one-way latency requires a TIME-02 capture and playback mapping."}
                </p>
              )}
              <div className="radio-actions">
                <button
                  className="button secondary"
                  disabled={disabled}
                  onClick={() => review(ratings)}
                >
                  Review saved case evidence
                </button>
                {report && (
                  <button
                    className="button secondary"
                    disabled={disabled}
                    onClick={exportReview}
                  >
                    Export study evidence
                  </button>
                )}
              </div>
              {report && (
                <>
                  <p role="status">
                    {report.reviewed_case_count} of {plan.case_count} cases
                    reviewed.
                  </p>
                  <details className="radio-settings">
                    <summary>Case review findings</summary>
                    <ol className="matrix-cases">
                      {report.cases.map((row) => {
                        const reviewedRun = row.run_id
                          ? reviewedRuns.get(row.run_id)
                          : undefined;
                        return (
                          <li key={row.case_id}>
                            <strong>
                              {sourceLabels[row.source]} ·{" "}
                              {referenceName(row.reference_id)} ·{" "}
                              {directions[row.direction]} · repeat{" "}
                              {row.repetition}
                            </strong>
                            <span>
                              {row.status}
                              {row.reasons.length > 0 &&
                                ` · ${row.reasons.join(" · ")}`}
                            </span>
                            {row.radio_transfer && (
                              <VoiceRadioTransfer
                                transfer={row.radio_transfer}
                              />
                            )}
                            {row.host_timing && (
                              <HostVoiceIntervals timing={row.host_timing} />
                            )}
                            {row.one_way_latency && (
                              <CaseDelay timing={row.one_way_latency} />
                            )}
                            {row.timing_custody && (
                              <details>
                                <summary>
                                  Capture and playback evidence ·{" "}
                                  {row.timing_custody.status}
                                </summary>
                                {row.timing_custody.reason && (
                                  <p>{row.timing_custody.reason}</p>
                                )}
                                {row.timing_custody.receipt_sha256 && (
                                  <p>
                                    Receipt SHA-256{" "}
                                    <code>
                                      {row.timing_custody.receipt_sha256}
                                    </code>
                                  </p>
                                )}
                              </details>
                            )}
                            {row.continuous_clock_custody && (
                              <details>
                                <summary>
                                  Continuous clock evidence ·{" "}
                                  {row.continuous_clock_custody.status}
                                </summary>
                                {row.continuous_clock_custody.state && (
                                  <p>{row.continuous_clock_custody.state}</p>
                                )}
                                {row.continuous_clock_custody
                                  .clock_fence_confirmed != null && (
                                  <p>
                                    Clock cleanup{" "}
                                    {row.continuous_clock_custody
                                      .clock_fence_confirmed
                                      ? "confirmed"
                                      : "unconfirmed"}
                                  </p>
                                )}
                                {(row.continuous_clock_custody.reason ??
                                  row.continuous_clock_custody
                                    .failure_reason) && (
                                  <p>
                                    {row.continuous_clock_custody.reason ??
                                      row.continuous_clock_custody
                                        .failure_reason}
                                  </p>
                                )}
                                {row.continuous_clock_custody
                                  .snapshot_sha256 && (
                                  <p>
                                    Clock snapshot SHA-256{" "}
                                    <code>
                                      {
                                        row.continuous_clock_custody
                                          .snapshot_sha256
                                      }
                                    </code>
                                  </p>
                                )}
                              </details>
                            )}
                            {reviewedRun && (
                              <VoiceRatingFindings run={reviewedRun} />
                            )}
                            {row.run_id && (
                              <a
                                href={`${voiceRunPath(row.run_id)}/inspection`}
                                target="_blank"
                                rel="noreferrer"
                              >
                                Inspect voice run
                              </a>
                            )}
                          </li>
                        );
                      })}
                    </ol>
                  </details>
                  <VoiceStageDistributions
                    stages={report.listening_review.stage_distributions ?? []}
                  />
                  <ListeningRatings
                    report={report}
                    ratings={ratings}
                    disabled={disabled}
                    onRate={review}
                  />
                </>
              )}
            </div>
          </>
        )
      )}
    </section>
  );
}
