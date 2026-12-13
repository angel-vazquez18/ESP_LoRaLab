import { useRef, useState, type ComponentProps } from "react";
import type { HardwareNode } from "./HardwareBench";
import NodeAudio, { type AudioOperation } from "./NodeAudio";
import type { ArtifactState, Request } from "./NodeArtifacts";

type Role = "A" | "B";
type Group = "C1" | "C2";
type Slot = { group: Group; role: Role; utterance: number; repetition: number };
type Step = "capture" | "codec" | "playback";
type OperationIds = Partial<Record<Step, string>>;
type Slots = Record<string, OperationIds>;

export type LocalAudioEvidence = Slot & {
  capture: string;
  codec?: string;
  playback: string;
};

type Binding = { device_id: string; boot_id: string; connection_id: string };
type LocalOperation = AudioOperation & {
  updated_at?: string;
  physical_binding?: Binding;
  source_artifact_id?: string;
  source_audio_operation_id?: string | null;
  source_manifest?: { artifact_id: string; sha256: string } | null;
  verified_roundtrip?: boolean;
};
type LocalNode = HardwareNode & { codec_support?: { commands: string[] } };
type Props = {
  nodes: LocalNode[];
  audio: { active_id: string | null; operations: LocalOperation[] };
  transfers: ArtifactState;
  request: Request;
  pending: boolean;
  online: boolean;
  benchBusy: boolean;
  onAttach?: (row: LocalAudioEvidence) => void;
};

const threeSeconds = 24_000;
const storageKey = "loralab.voice01.local-case";
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const options = [1, 2, 3];
const stages = ["capture", "codec", "playback"] as const;
const labels = {
  capture: "Capture",
  codec: "Codec 2 round trip",
  playback: "Playback",
};
const actions = { capture: "capture", codec: "codec", playback: "play" };
const post = (body: unknown) => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const slotKey = ({ group, role, utterance, repetition }: Slot) =>
  `${group}:${role}:${utterance}:${repetition}`;
const operationPath = (id: string) =>
  `/api/audio/operations/${encodeURIComponent(id)}`;

function savedSlots(): Slots {
  try {
    const saved = JSON.parse(
      sessionStorage.getItem(storageKey) ?? "{}",
    ) as Slots;
    return Object.fromEntries(
      Object.entries(saved).flatMap(([key, row]) =>
        /^C[12]:[AB]:[123]:[123]$/.test(key) && row
          ? [
              [
                key,
                Object.fromEntries(
                  stages.flatMap((step) => {
                    const value = row[step];
                    return typeof value === "string" && uuid.test(value)
                      ? [[step, value]]
                      : [];
                  }),
                ),
              ],
            ]
          : [],
      ),
    );
  } catch {
    return {};
  }
}

function belongsToConnection(
  operation: LocalOperation | undefined,
  node: LocalNode | undefined,
) {
  const binding = operation?.physical_binding;
  return !!(
    node?.connected &&
    node?.identity &&
    node.connection_id &&
    operation &&
    operation.role === node.id &&
    binding?.device_id === node.identity.device_id &&
    binding.boot_id === node.identity.boot_id &&
    binding.connection_id === node.connection_id
  );
}

function sameConnection(left: LocalOperation, right: LocalOperation) {
  return (
    !!left.physical_binding &&
    left.role === right.role &&
    left.physical_binding.device_id === right.physical_binding?.device_id &&
    left.physical_binding.boot_id === right.physical_binding.boot_id &&
    left.physical_binding.connection_id === right.physical_binding.connection_id
  );
}

export default function ProcedureLocalAudio({
  nodes,
  audio,
  transfers,
  request,
  pending,
  online,
  benchBusy,
  onAttach,
}: Props) {
  const [slot, setSlot] = useState<Slot>({
    group: "C1",
    role: "A",
    utterance: 1,
    repetition: 1,
  });
  const [slots, setSlots] = useState(savedSlots);
  const slotsRef = useRef(slots);
  const [storageFailed, setStorageFailed] = useState(false);
  const [retained, setRetained] = useState<Record<string, LocalOperation>>({});
  const [working, setWorking] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const inFlight = useRef(false);
  const key = slotKey(slot);
  const currentSlot = useRef(slot);
  const links = slots[key] ?? {};
  const node = nodes.find(({ id }) => id === slot.role);
  const nodePath = `/api/nodes/${slot.role}/audio`;
  function read(id?: string) {
    if (!id) return undefined;
    const snapshot = audio.operations.find((record) => record.id === id);
    const recent = retained[id];
    const recency = (record?: LocalOperation) =>
      record?.updated_at ?? record?.listening.recorded_at ?? "";
    return recent && (!snapshot || recency(recent) > recency(snapshot))
      ? recent
      : snapshot;
  }
  const capture = read(links.capture);
  const codec = read(links.codec);
  const playback = read(links.playback);
  const selectedRecords = [capture, codec, playback].filter(
    (record): record is LocalOperation => Boolean(record),
  );
  const selectedActive = selectedRecords.find(
    ({ id }) => id === audio.active_id,
  );
  const neverReady =
    !node?.connected ||
    node.wire_profile !== "node_control" ||
    node.connection_state !== "connected" ||
    !node.connection_id ||
    node.health?.state !== "idle";
  const blocked = !online || pending || working;
  const hardwareBusy =
    benchBusy ||
    Boolean(audio.active_id || transfers.active_id || node?.active_operation);
  const filesReady = ["artifact.list", "artifact.get", "artifact.delete"].every(
    (name) => node?.artifact_support?.commands.includes(name),
  );
  const codecReady = ["audio.encode", "audio.decode"].every((name) =>
    node?.codec_support?.commands.includes(name),
  );
  const canOperate = !blocked && !hardwareBusy && !neverReady && filesReady;
  const shouldCodec = slot.group === "C2";
  const canCapture =
    canOperate &&
    !links.capture &&
    !!node?.audio_support?.commands.includes("audio.capture");
  const captureComplete = capture?.status === "completed" && !!capture.clip;
  const codecComplete =
    captureComplete &&
    codec?.status === "completed" &&
    codec.verified_roundtrip &&
    sameConnection(capture, codec) &&
    codec.source_artifact_id === capture.artifact_id &&
    (codec.source_audio_operation_id
      ? codec.source_audio_operation_id === capture.id
      : codec.source_manifest?.sha256 === capture.clip?.pcm_sha256);
  const canCodec =
    shouldCodec &&
    canOperate &&
    codecReady &&
    !links.codec &&
    captureComplete &&
    belongsToConnection(capture, node);
  const source = shouldCodec
    ? codecComplete
      ? codec
      : undefined
    : captureComplete
      ? capture
      : undefined;
  const canPlay =
    canOperate &&
    !links.playback &&
    belongsToConnection(source, node) &&
    !!node?.audio_support?.commands.includes("audio.play");
  const readyToAttach =
    captureComplete &&
    playback?.status === "completed" &&
    !!source &&
    !!capture &&
    sameConnection(capture, source) &&
    sameConnection(capture, playback) &&
    playback.artifact_id === source.artifact_id;
  const missingArchive = stages.some((step) => {
    const id = links[step];
    return (
      id &&
      !audio.operations.some((operation) => operation.id === id) &&
      (!retained[id] || retained[id].status === "running")
    );
  });

  function remember(next: OperationIds) {
    const updated = { ...slotsRef.current, [key]: next };
    slotsRef.current = updated;
    setSlots(updated);
    try {
      sessionStorage.setItem(storageKey, JSON.stringify(updated));
      setStorageFailed(false);
    } catch {
      setStorageFailed(true);
    }
  }

  function choose(patch: Partial<Slot>) {
    if (inFlight.current || selectedActive) return;
    const next = { ...currentSlot.current, ...patch };
    currentSlot.current = next;
    setSlot(next);
    setMessage("");
    setError("");
  }

  async function perform(action: () => Promise<unknown>) {
    if (blocked || inFlight.current || slotKey(currentSlot.current) !== key)
      return null;
    inFlight.current = true;
    setWorking(true);
    setMessage("");
    setError("");
    try {
      return await action();
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "The local audio action failed.",
      );
      return null;
    } finally {
      inFlight.current = false;
      setWorking(false);
    }
  }

  function track(record: LocalOperation) {
    setRetained((old) => ({ ...old, [record.id]: record }));
  }

  async function startStep(step: Step, artifactId?: string) {
    if (
      !(step === "capture" ? canCapture : step === "codec" ? canCodec : canPlay)
    )
      return null;
    return perform(async () => {
      const record = (await request(
        `${nodePath}/${actions[step]}`,
        post(
          step === "capture"
            ? { sample_count: threeSeconds }
            : { artifact_id: artifactId },
        ),
      )) as LocalOperation | null;
      if (!record) return null;
      if (
        !uuid.test(record.id) ||
        record.action !== actions[step] ||
        record.sample_count !== threeSeconds ||
        !belongsToConnection(record, node) ||
        (step === "playback" && record.artifact_id !== artifactId) ||
        (step === "codec" && record.source_artifact_id !== artifactId)
      ) {
        throw new Error(
          "The returned audio operation could not be assigned to this case. Inspect the saved operation in Bench.",
        );
      }
      track(record);
      remember({ ...links, [step]: record.id });
      return record;
    });
  }

  const scopedRequest: Request = (path, init) => {
    if (path === `${nodePath}/capture`) return startStep("capture");
    if (path === `${nodePath}/play` && source) {
      const submitted = JSON.parse(String(init?.body ?? "{}"));
      if (submitted.artifact_id === source.artifact_id)
        return startStep("playback", source.artifact_id);
    }
    if (selectedActive && path === `${operationPath(selectedActive.id)}/stop`) {
      return perform(() => request(path, init));
    }
    if (playback && path === `${operationPath(playback.id)}/listening`) {
      return perform(async () => {
        const recorded = (await request(path, init)) as LocalOperation | null;
        if (recorded?.id === playback.id) {
          track(recorded);
          setMessage("Listening observation saved for this playback.");
        }
        return recorded;
      });
    }
    return Promise.resolve(null);
  };

  function loadRecords() {
    void perform(async () => {
      for (const step of stages) {
        const id = links[step];
        if (!id) continue;
        const record = (await request(
          operationPath(id),
        )) as LocalOperation | null;
        if (
          record?.id === id &&
          record.role === slot.role &&
          record.action === actions[step] &&
          record.sample_count === threeSeconds
        )
          track(record);
      }
    });
  }

  function attach() {
    if (!readyToAttach || !capture || !playback || (shouldCodec && !codec))
      return;
    void perform(async () => {
      if (shouldCodec && codec) {
        const result = await request(
          `${operationPath(codec.id)}/playback`,
          post({
            operation_id: playback.id,
            stage: "decoded",
          }),
        );
        if (!result) return;
        if (result.id !== codec.id) {
          throw new Error(
            "The decoded playback link returned a different codec operation.",
          );
        }
      }
      onAttach?.({
        ...slot,
        capture: capture.id,
        playback: playback.id,
        ...(shouldCodec && codec && { codec: codec.id }),
      });
      setMessage(
        onAttach
          ? "The operation IDs are ready in the case evidence fields."
          : "Decoded playback is linked to the saved codec operation.",
      );
    });
  }

  const nodeAudioProps = node
    ? ({
        node,
        audio: { active_id: audio.active_id, operations: selectedRecords },
        transfers,
        request: scopedRequest,
        pending: blocked || hardwareBusy,
        hostError: "",
        procedure: {
          playbackSourceId: canPlay ? (source?.id ?? null) : null,
          captureDisabled: !canCapture,
          listeningOperationId: playback?.id ?? null,
        },
      } satisfies ComponentProps<typeof NodeAudio> & {
        procedure: {
          playbackSourceId: string | null;
          captureDisabled: boolean;
          listeningOperationId: string | null;
        };
      })
    : null;

  return (
    <section
      className="panel physical-check"
      aria-label="VOICE-01 attended local audio"
    >
      <h3>VOICE-01 local microphone cases</h3>
      <p>
        Use an approved audio window. Keep the microphone, gain and room
        conditions fixed. Speak the assigned utterance after capture begins and
        listen at the selected node’s physical speaker.
      </p>
      <fieldset
        className="voice-form"
        disabled={working || Boolean(selectedActive)}
      >
        <legend>Case slot</legend>
        <div className="voice-fields">
          <label>
            Case
            <select
              value={slot.group}
              onChange={(event) =>
                choose({ group: event.target.value as Group })
              }
            >
              <option value="C1">C1 · Raw capture and playback</option>
              <option value="C2">C2 · Codec 2 capture and playback</option>
            </select>
          </label>
          <label>
            Node
            <select
              value={slot.role}
              onChange={(event) => choose({ role: event.target.value as Role })}
            >
              <option value="A">Node A</option>
              <option value="B">Node B</option>
            </select>
          </label>
          <label>
            Utterance
            <select
              value={slot.utterance}
              onChange={(event) =>
                choose({ utterance: Number(event.target.value) })
              }
            >
              {options.map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          </label>
          <label>
            Repeat
            <select
              value={slot.repetition}
              onChange={(event) =>
                choose({ repetition: Number(event.target.value) })
              }
            >
              {options.map((value) => (
                <option key={value}>{value}</option>
              ))}
            </select>
          </label>
        </div>
      </fieldset>
      {!node && (
        <p role="status">Enroll Node {slot.role} in Bench for acquisition.</p>
      )}
      {node?.connected && !filesReady && (
        <p role="status">
          Local acquisition requires compatible artifact list, read and cleanup
          support.
        </p>
      )}
      {shouldCodec && node?.connected && !codecReady && (
        <p role="status">
          Codec 2 encode and decode are unavailable on Node {slot.role}.
        </p>
      )}
      {captureComplete && !belongsToConnection(capture, node) && (
        <p>
          Continuation needs the capture’s original device, boot and connection.
          Its saved record remains available.
        </p>
      )}
      {shouldCodec && (
        <div className="radio-actions">
          <button
            className="button secondary"
            disabled={!canCodec}
            onClick={() => void startStep("codec", capture?.artifact_id)}
          >
            Run Codec 2 on the captured PCM
          </button>
        </div>
      )}
      {nodeAudioProps && <NodeAudio {...nodeAudioProps} />}
      {codecComplete && codec && (
        <p>
          <a href={`${operationPath(codec.id)}/artifacts/encoded`}>
            Save verified Codec 2 bytes
          </a>
        </p>
      )}
      {links.capture && (
        <div>
          <h4>Saved operation IDs</h4>
          <ol className="matrix-cases">
            {stages.flatMap((step) => {
              const id = links[step];
              return id
                ? [
                    <li key={step}>
                      {labels[step]} ·{" "}
                      <a
                        href={operationPath(id)}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {id}
                      </a>
                    </li>,
                  ]
                : [];
            })}
          </ol>
          {playback?.status === "completed" &&
            !playback.listening.recorded_at && (
              <p>
                Record the physical speaker observation on the playback
                operation above.
              </p>
            )}
          <div className="radio-actions">
            {missingArchive && (
              <button
                className="button secondary"
                disabled={blocked}
                onClick={loadRecords}
              >
                Load archived operation records
              </button>
            )}
            {(onAttach || shouldCodec) && (
              <button
                className="button secondary"
                disabled={blocked || !readyToAttach}
                onClick={attach}
              >
                {onAttach
                  ? "Use saved operations in the procedure case"
                  : "Link decoded playback to codec evidence"}
              </button>
            )}
            <button
              className="button secondary"
              disabled={blocked || Boolean(selectedActive)}
              onClick={() => {
                if (inFlight.current) return;
                remember({});
                setMessage(
                  "The slot is clear for another acquisition. Prior audio records are still saved.",
                );
              }}
            >
              Clear this slot for another acquisition
            </button>
          </div>
          {!onAttach && (
            <p>
              Enter these IDs in the matrix for {slot.group}, Node {slot.role},
              utterance {slot.utterance}, repeat {slot.repetition}.
            </p>
          )}
        </div>
      )}
      {storageFailed && (
        <p role="status">
          Copy the saved operation IDs before refreshing this tab.
        </p>
      )}
      {message && <p role="status">{message}</p>}
      {error && <p role="alert">{error}</p>}
    </section>
  );
}
