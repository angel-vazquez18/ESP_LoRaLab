import { useEffect, useRef, useState } from "react";
import type { Request } from "./NodeArtifacts";
import {
  verifiedReceiverPlaybackId,
  voiceInspectionLabels,
  VoiceListeningNotes,
  type VoiceInspection,
} from "./VoiceRuns";

type Props = {
  voiceRunId: string;
  request: Request;
  online: boolean;
  pending: boolean;
};

const artifactKinds = ["source", "encoded", "recovered", "decoded"] as const;

const readable = (value: string) => value.replaceAll("_", " ");
const observedNumber = (value: number | null | undefined): value is number =>
  typeof value === "number" && Number.isFinite(value) && value >= 0;

function Transfers({ inspection }: { inspection: VoiceInspection }) {
  const equal = inspection.comparisons.equal_encoded_bytes;
  const standard = inspection.comparisons.standard_64_bytes;
  const rows: {
    label: string;
    run?: VoiceInspection["radio"];
    message_bytes?: number;
  }[] = [
    { label: "Encoded voice transfer", run: inspection.radio },
    { label: "Equal encoded bytes comparison", ...equal },
    { label: "Standard 64-byte comparison", ...standard },
  ];

  return (
    <div className="voice-findings" aria-label="Voice and comparison transfers">
      {rows.map(({ label, run, message_bytes }) => (
        <div className="voice-comparison" key={label}>
          <strong>{label}</strong>
          <span>
            {observedNumber(message_bytes) &&
              `${message_bytes.toLocaleString()} bytes · `}
            {run ? readable(run.status) : "No saved transfer"}
            {run?.security?.profile === "aes128_gcm" && " · AES-128-GCM"}
          </span>
          {run && (
            <>
              <span>
                {run.verification?.bytes_equal
                  ? "Exact bytes verified"
                  : "Verified delivery unavailable"}
              </span>
              {run.error && <p>{run.error}</p>}
              {run.id && (
                <a
                  href={`/api/radio/runs/${encodeURIComponent(run.id)}/export`}
                >
                  Export {label.toLowerCase()}
                </a>
              )}
            </>
          )}
        </div>
      ))}
    </div>
  );
}

function Details({
  inspection,
  path,
}: {
  inspection: VoiceInspection;
  path: string;
}) {
  return (
    <>
      <details>
        <summary>Audio artifacts</summary>
        <dl>
          {artifactKinds.map((kind) => {
            const file = inspection.files[kind];
            const artifactPath = `${path}/artifacts/${kind}`;
            const label = voiceInspectionLabels[kind];
            return (
              <div key={kind}>
                <dt>{label}</dt>
                <dd>
                  {file?.available ? (
                    <>
                      {observedNumber(file.length_bytes) &&
                        `${file.length_bytes.toLocaleString()} bytes · `}
                      {observedNumber(file.pcm?.sample_count) &&
                        `${file.pcm.sample_count.toLocaleString()} samples · `}
                      <a href={artifactPath}>Download {label} bytes</a>
                      {file.pcm && (
                        <>
                          {" "}
                          ·{" "}
                          <a href={`${artifactPath}?as_wav=true`}>
                            Download {label} WAV
                          </a>
                        </>
                      )}
                    </>
                  ) : (
                    file?.error || "Verified file unavailable"
                  )}
                </dd>
              </div>
            );
          })}
        </dl>
      </details>
      <details>
        <summary>Stage timings on the recorded node clocks</summary>
        <dl>
          {inspection.stages.map((stage) => (
            <div key={stage.name}>
              <dt>
                {voiceInspectionLabels[stage.name] ?? readable(stage.name)}
              </dt>
              <dd>
                {readable(stage.status)}
                {stage.provenance?.verified === true &&
                stage.timing.basis === "node_monotonic_us" &&
                observedNumber(stage.timing.duration_us)
                  ? ` · Node ${stage.timing.role}${stage.timing.boot_id ? ` · boot ${stage.timing.boot_id}` : ""} · ${stage.timing.duration_us.toLocaleString()} µs`
                  : ` · ${stage.provenance?.reason || stage.error || "Node interval unavailable"}`}
              </dd>
            </div>
          ))}
        </dl>
      </details>
    </>
  );
}

function TransferEvidence({ voiceRunId, request, online, pending }: Props) {
  const [inspection, setInspection] = useState<VoiceInspection | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const alive = useRef(false);
  const inFlight = useRef(false);
  const path = `/api/voice/runs/${encodeURIComponent(voiceRunId)}`;
  const inspectionPath = `${path}/inspection`;
  const listeningPath = `${path}/listening`;

  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  async function perform(action: () => Promise<void>) {
    if (!alive.current || !online || pending || inFlight.current) return;
    inFlight.current = true;
    setWorking(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (cause) {
      if (alive.current)
        setError(
          cause instanceof Error
            ? cause.message
            : "Voice evidence is unavailable.",
        );
    } finally {
      inFlight.current = false;
      if (alive.current) setWorking(false);
    }
  }

  async function readInspection() {
    const value = (await request(inspectionPath)) as VoiceInspection | null;
    if (value?.record?.id !== voiceRunId || !Array.isArray(value.stages)) {
      throw new Error("Could not inspect the linked voice run.");
    }
    return value;
  }

  function load() {
    void perform(async () => {
      setInspection(null);
      const result = await readInspection();
      if (alive.current) setInspection(result);
    });
  }

  const playbackId = inspection && verifiedReceiverPlaybackId(inspection);
  const save: Request = (url, options) =>
    perform(async () => {
      if (!playbackId || url !== listeningPath || options?.method !== "POST")
        return;
      const current = await readInspection();
      if (!alive.current) return;
      if (verifiedReceiverPlaybackId(current) !== playbackId) {
        setInspection(current);
        throw new Error(
          "The receiver playback evidence changed. Review the current evidence before recording an observation.",
        );
      }
      const updated = (await request(listeningPath, options)) as
        VoiceInspection["record"] | null;
      if (!alive.current) return;
      if (updated?.id !== voiceRunId)
        throw new Error("The listening observation could not be confirmed.");
      const refreshed = await readInspection();
      if (!alive.current) return;
      setInspection(refreshed);
      const saved = updated.listening;
      const observed = refreshed.record.listening;
      if (
        verifiedReceiverPlaybackId(refreshed) !== playbackId ||
        !saved?.recorded_at ||
        !observed ||
        saved.recorded_at !== observed.recorded_at ||
        saved.heard !== observed.heard ||
        saved.notes !== observed.notes
      ) {
        throw new Error(
          "The saved listening observation could not be matched to the reviewed receiver playback.",
        );
      }
      setNotice("Saved receiver listening observation rechecked.");
    });

  const disabled = !online || pending || working;
  return (
    <section
      className="voice-inspection"
      aria-label="Saved voice transfer evidence"
    >
      <button
        className="button secondary"
        type="button"
        onClick={load}
        disabled={disabled}
      >
        {inspection ? "Refresh voice evidence" : "Inspect saved voice transfer"}
      </button>
      {working && <p role="status">Checking saved voice evidence…</p>}
      {notice && <p role="status">{notice}</p>}
      {error && (
        <p role="alert" className="hw-error">
          {error}
        </p>
      )}
      {inspection && (
        <>
          <p>
            <strong>Receiver Node {inspection.record.receiver}</strong> ·{" "}
            {readable(inspection.record.status)}
          </p>
          <p>
            {inspection.encoded_integrity.verified
              ? "Saved encoded and recovered bytes verified."
              : "Current encoded file integrity unavailable."}
          </p>
          <p>
            Calibrated one-way latency{" "}
            {inspection.one_way_latency.valid &&
            observedNumber(inspection.one_way_latency.value_us)
              ? `${inspection.one_way_latency.value_us.toLocaleString()} µs`
              : `unavailable${inspection.one_way_latency.reason ? ` · ${inspection.one_way_latency.reason}` : ""}`}
          </p>
          <p>
            Cleanup{" "}
            {inspection.record.cleanup == null
              ? "unavailable"
              : inspection.record.cleanup.confirmed
                ? "confirmed"
                : "unconfirmed"}{" "}
            · Physical qualification{" "}
            {inspection.record.hardware_qualified ? "recorded" : "pending"}
          </p>
          <Transfers inspection={inspection} />
          <Details inspection={inspection} path={path} />
          {playbackId && (
            <a href={`/api/audio/operations/${encodeURIComponent(playbackId)}`}>
              Receiver playback operation record
            </a>
          )}
          <VoiceListeningNotes
            key={playbackId || "unverified"}
            record={inspection.record}
            request={save}
            pending={disabled}
            playbackVerified={Boolean(playbackId)}
            unavailableReason={
              inspection.stages.find((stage) => stage.name === "playback")
                ?.provenance?.reason
            }
          />
        </>
      )}
    </section>
  );
}

export default function ProcedureVoiceTransferEvidence(props: Props) {
  return <TransferEvidence key={props.voiceRunId} {...props} />;
}
