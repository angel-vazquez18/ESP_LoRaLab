import { useEffect, useRef, useState } from "react";
import { ListeningNotes, type AudioOperation } from "./NodeAudio";
import type { Request } from "./NodeArtifacts";

type Props = {
  runId: string;
  caseId: string;
  request: Request;
  online: boolean;
  pending: boolean;
};

type Projection = {
  status: "pending" | "observed" | "unavailable";
  reason: string | null;
  playback_id: string | null;
  listening: AudioOperation["listening"] | null;
};

const playbackIdPattern = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;

function editable(value: Projection | null): value is Projection & {
  playback_id: string;
  listening: AudioOperation["listening"];
} {
  return Boolean(
    value &&
    (value.status === "pending" || value.status === "observed") &&
    typeof value.playback_id === "string" &&
    playbackIdPattern.test(value.playback_id) &&
    value.listening,
  );
}

function ReferenceListening({
  runId,
  caseId,
  request,
  online,
  pending,
}: Props) {
  const [projection, setProjection] = useState<Projection | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(false);
  const inFlight = useRef(false);
  const path = `/api/procedures/runs/${encodeURIComponent(runId)}/reference-listening?case_id=${encodeURIComponent(caseId)}`;

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  async function perform(action: () => Promise<void>) {
    if (!mounted.current || !online || pending || inFlight.current) return;
    inFlight.current = true;
    setWorking(true);
    setError("");
    try {
      await action();
    } catch (cause) {
      if (mounted.current) {
        setProjection(null);
        setError(
          cause instanceof Error
            ? cause.message
            : "Playback listening could not be read.",
        );
      }
    } finally {
      inFlight.current = false;
      if (mounted.current) setWorking(false);
    }
  }

  async function readReview() {
    const value = (await request(path)) as Projection | null;
    return value ?? null;
  }

  function load() {
    void perform(async () => {
      setProjection(null);
      const result = await readReview();
      if (mounted.current) setProjection(result);
    });
  }

  const playback = editable(projection) ? projection : null;
  const operationPath =
    playback &&
    `/api/audio/operations/${encodeURIComponent(playback.playback_id)}`;

  const save: Request = (url, options) =>
    perform(async () => {
      if (
        !playback ||
        url !== `${operationPath}/listening` ||
        options?.method !== "POST"
      )
        return;
      const id = playback.playback_id;
      const before = await readReview();
      if (!mounted.current) return;
      if (!editable(before) || before.playback_id !== id) {
        setProjection(null);
        setError(
          before?.reason ??
            "This case no longer has the same validated playback. Inspect the saved proof again.",
        );
        return;
      }

      const updated = await request(url, options);
      if (!updated || !mounted.current) return;
      const refreshed = await readReview();
      if (!mounted.current) return;
      if (!editable(refreshed) || refreshed.playback_id !== id) {
        setProjection(null);
        setError(
          refreshed?.reason ??
            "The saved listening could not be attributed to this case. Inspect the saved proof again.",
        );
        return;
      }
      setProjection(refreshed);
    });

  return (
    <section aria-label="Reference playback listening">
      <p role="status">
        {playback?.status === "observed"
          ? "Physical speaker observation recorded for this case."
          : projection
            ? "Physical listening pending."
            : "Inspect the saved playback to view its physical listening observation."}
      </p>
      {projection?.reason && <p>{projection.reason}</p>}
      {error && <p role="alert">{error}</p>}
      {!playback && (
        <button
          className="button secondary"
          type="button"
          disabled={!online || pending || working}
          onClick={load}
        >
          Inspect saved playback
        </button>
      )}
      {playback && operationPath && (
        <>
          <a href={operationPath} target="_blank" rel="noreferrer">
            Playback operation record
          </a>
          <ListeningNotes
            key={JSON.stringify([
              playback.playback_id,
              playback.listening.recorded_at,
              playback.listening.heard,
            ])}
            record={{
              id: playback.playback_id,
              status: "completed",
              listening: playback.listening,
            }}
            request={save}
            pending={!online || pending || working}
          />
        </>
      )}
    </section>
  );
}

export default function ProcedureReferenceListening(props: Props) {
  return (
    <ReferenceListening
      key={JSON.stringify([props.runId, props.caseId])}
      {...props}
    />
  );
}
