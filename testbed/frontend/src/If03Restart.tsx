import { useCallback, useEffect, useRef, useState } from "react";
import type { CampaignState } from "./PhysicalCampaigns";

const endpoint = "/api/procedures/if-03/restart";
const executions = "/api/physical-campaigns/executions";
const storageKey = "loralab.if03.restart.execution";
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
const sha256 = /^[a-f0-9]{64}$/;
const post = (body: unknown = {}): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const executionPath = (id: string) => `${executions}/${encodeURIComponent(id)}`;
const conditions = {
  restart_active: "During transmission",
  restart_paused: "At a paused case boundary",
} as const;

type Variant = keyof typeof conditions;
type Choice = { variant: Variant; repetition: number };
type Preview = Choice & {
  case_id: string;
  case_count: number;
  messages_per_case: number;
  plan_sha256: string;
  ready: boolean;
  blockers: string[];
};
type Trial = {
  original: string;
  recovery: string;
  variant?: Variant;
  repetition?: number;
};
type ActiveExecution = NonNullable<CampaignState["active"]> & {
  restart_variant?: Variant | null;
};
type StartResult = { id: string; parent_execution_id?: string | null };

function readVariant(value: unknown): Variant | undefined {
  return value === "restart_active" || value === "restart_paused"
    ? value
    : undefined;
}

function readTrial(): Trial {
  const empty = { original: "", recovery: "" };
  try {
    const saved = sessionStorage.getItem(storageKey);
    if (!saved) return empty;
    if (uuid.test(saved.toLowerCase()))
      return { ...empty, original: saved.toLowerCase() };
    const trial = JSON.parse(saved) as Trial;
    if (!uuid.test(trial.original)) return empty;
    return {
      original: trial.original,
      recovery:
        uuid.test(trial.recovery) && trial.recovery !== trial.original
          ? trial.recovery
          : "",
      variant: readVariant(trial.variant),
      repetition: [1, 2, 3].includes(trial.repetition ?? 0)
        ? trial.repetition
        : undefined,
    };
  } catch {
    return empty;
  }
}

function ExecutionLink({
  id,
  label,
  active,
}: {
  id: string;
  label: string;
  active: boolean;
}) {
  return (
    <p>
      <a href={executionPath(id)} target="_blank" rel="noreferrer">
        {label}
      </a>
      {!active && (
        <>
          {" · "}
          <a href={`${executionPath(id)}/export`}>Evidence ZIP</a>
        </>
      )}
      <br />
      <code>{id}</code>
    </p>
  );
}

export default function If03Restart({
  campaigns,
  radioStage,
  online,
  busy,
  pending,
  request,
}: {
  campaigns: CampaignState;
  radioStage?: string;
  online: boolean;
  busy: boolean;
  pending: boolean;
  request: (path: string, options: RequestInit) => Promise<any>;
}) {
  const [choice, setChoice] = useState<Choice>({
    variant: "restart_active",
    repetition: 1,
  });
  const choiceRef = useRef(choice);
  const [preview, setPreview] = useState<Preview | null>(null);
  const previewRef = useRef<Preview | null>(null);
  const revision = useRef(0);
  const [trial, setTrial] = useState(readTrial);
  const trialRef = useRef(trial);
  const [working, setWorking] = useState(false);
  const actionRef = useRef(false);
  const [error, setError] = useState("");
  const [storageError, setStorageError] = useState(false);

  const active: ActiveExecution | null = campaigns.active;
  const activeVariant = readVariant(active?.restart_variant);
  const activeOrigin = active ? active.parent_execution_id || active.id : null;
  const observing = Boolean(
    active && trial.original && activeOrigin === trial.original,
  );
  const execution = observing && active?.id === trial.original ? active : null;
  const recoveryActive =
    observing && active?.parent_execution_id === trial.original;
  const origin = campaigns.executions.find(({ id }) => id === trial.original);
  const validId = uuid.test(trial.original);
  const disabled = !online || pending || working;
  const benchUnavailable = busy || Boolean(active);
  const canRun = !disabled && !benchUnavailable;
  const canRecover =
    canRun && validId && (!origin || origin.status === "interrupted");
  const canPause =
    !disabled &&
    execution?.status === "running" &&
    execution.stage === "child" &&
    !execution.pause_requested;

  const clearPreview = useCallback(() => {
    revision.current++;
    previewRef.current = null;
    setPreview(null);
  }, []);

  const remember = useCallback((next: Trial) => {
    trialRef.current = next;
    setTrial(next);
    try {
      if (uuid.test(next.original))
        sessionStorage.setItem(storageKey, JSON.stringify(next));
      else sessionStorage.removeItem(storageKey);
      setStorageError(false);
    } catch {
      setStorageError(true);
    }
  }, []);

  useEffect(() => {
    if (!online || benchUnavailable) clearPreview();
  }, [online, benchUnavailable, clearPreview]);

  useEffect(() => {
    if (
      !active ||
      !activeVariant ||
      !activeOrigin ||
      !uuid.test(activeOrigin) ||
      !uuid.test(active.id)
    )
      return;
    const previous = trialRef.current;
    const sameOrigin = previous.original === activeOrigin;
    const recovery = active.parent_execution_id
      ? active.id
      : sameOrigin
        ? previous.recovery
        : "";
    if (
      sameOrigin &&
      previous.variant === activeVariant &&
      previous.recovery === recovery
    )
      return;
    remember({
      original: activeOrigin,
      recovery,
      variant: activeVariant,
      repetition: sameOrigin ? previous.repetition : undefined,
    });
  }, [active, activeOrigin, activeVariant, remember]);

  async function perform(action: () => Promise<void>) {
    if (!online || pending || actionRef.current) return;
    actionRef.current = true;
    setWorking(true);
    setError("");
    try {
      await action();
    } catch (cause) {
      setError(
        cause instanceof Error
          ? cause.message
          : "The restart trial action failed.",
      );
    } finally {
      actionRef.current = false;
      setWorking(false);
    }
  }

  function updateChoice(next: Choice) {
    choiceRef.current = next;
    setChoice(next);
    setError("");
    clearPreview();
  }

  function previewTrial() {
    if (!canRun) return;
    void perform(async () => {
      clearPreview();
      const expected = revision.current;
      const selected = choiceRef.current;
      const value = (await request(
        `${endpoint}/preview`,
        post(selected),
      )) as Preview | null;
      if (!value || expected !== revision.current) return;
      if (
        value.variant !== selected.variant ||
        value.repetition !== selected.repetition ||
        !sha256.test(value.plan_sha256)
      ) {
        setError(
          "The returned preview does not match the selected restart case. Preview it again.",
        );
        return;
      }
      previewRef.current = value;
      setPreview(value);
    });
  }

  function start() {
    const selected = choiceRef.current;
    if (
      !canRun ||
      !preview?.ready ||
      preview !== previewRef.current ||
      preview.variant !== selected.variant ||
      preview.repetition !== selected.repetition
    )
      return;
    void perform(async () => {
      clearPreview();
      const value = (await request(
        endpoint,
        post({ ...selected, digest: preview.plan_sha256 }),
      )) as StartResult | null;
      if (!value) return;
      if (!uuid.test(value.id) || value.parent_execution_id) {
        setError(
          "The start response did not identify an original restart trial. Check Campaigns.",
        );
        return;
      }
      remember({ original: value.id, recovery: "", ...selected });
    });
  }

  function recover() {
    if (!canRecover || trial !== trialRef.current) return;
    const source = trial.original;
    void perform(async () => {
      const value = (await request(
        `${endpoint}/${encodeURIComponent(source)}/recover`,
        post(),
      )) as StartResult | null;
      if (!value || trialRef.current.original !== source) return;
      if (
        !uuid.test(value.id) ||
        value.id === source ||
        value.parent_execution_id !== source
      ) {
        setError(
          "The returned recovery could not be linked to this original. Check Campaigns.",
        );
        return;
      }
      remember({ ...trialRef.current, recovery: value.id });
    });
  }

  return (
    <section
      className="panel physical-check"
      aria-label="IF-03 attended restart"
    >
      <h3>IF-03 C6 attended restart</h3>
      <p>Use two enrolled nodes that advertise numbered clear data.</p>
      {!observing && (
        <div className="physical-controls">
          <label>
            Restart condition
            <select
              value={choice.variant}
              disabled={pending || working}
              onChange={(event) => {
                const variant = readVariant(event.target.value);
                if (variant) updateChoice({ ...choiceRef.current, variant });
              }}
            >
              {Object.entries(conditions).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label>
            Repetition
            <select
              value={choice.repetition}
              disabled={pending || working}
              onChange={(event) =>
                updateChoice({
                  ...choiceRef.current,
                  repetition: Number(event.target.value),
                })
              }
            >
              {[1, 2, 3].map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </label>
          <button
            className="button secondary"
            disabled={!canRun}
            onClick={previewTrial}
          >
            Preview restart trial
          </button>
          <button
            className="button primary"
            disabled={!canRun || !preview?.ready}
            onClick={start}
          >
            Start restart trial
          </button>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
      {storageError && (
        <p role="status">
          This tab could not retain trial links. Keep both execution IDs from
          Campaigns.
        </p>
      )}
      {preview && (
        <>
          <p>
            {preview.case_id} · {preview.case_count} campaign cases of{" "}
            {preview.messages_per_case} messages
          </p>
          {preview.ready ? (
            <p role="status">Both nodes passed preflight.</p>
          ) : (
            <ul>
              {preview.blockers.map((blocker) => (
                <li key={blocker}>{blocker}</li>
              ))}
            </ul>
          )}
        </>
      )}
      {execution && (
        <>
          <p role="status">
            {activeVariant === "restart_paused"
              ? execution.status === "paused" && execution.stage === "paused"
                ? "Pause confirmed. The operator can perform the approved host restart."
                : "Wait for the paused case boundary before the approved host restart."
              : activeVariant === "restart_active"
                ? execution.stage === "child" && radioStage === "transmitting"
                  ? "The radio reports transmitting. Perform the approved host restart during the attended transmission."
                  : "Wait for active transmission before the approved host restart."
                : "Inspect the execution in Campaigns to confirm its authored restart condition."}
          </p>
          {activeVariant === "restart_paused" && (
            <button
              className="button secondary"
              disabled={!canPause}
              onClick={() => {
                if (!canPause) return;
                void perform(async () => {
                  await request(`${executionPath(execution.id)}/pause`, post());
                });
              }}
            >
              Pause after current case
            </button>
          )}
        </>
      )}
      {recoveryActive && active && (
        <p role="status">
          Linked recovery · {active.status.replaceAll("_", " ")}
        </p>
      )}
      {observing && <a href="#campaigns">Monitor or stop in Campaigns</a>}
      <p>
        After restarting the host, enroll the same two devices and recover the
        selected case explicitly. Attach the interrupted and recovery execution
        IDs to the matching C6 condition and repetition in the procedure matrix.
      </p>
      <div className="physical-controls">
        <label>
          Interrupted execution ID
          <input
            value={trial.original}
            disabled={pending || working || observing}
            autoComplete="off"
            spellCheck={false}
            onChange={(event) => {
              setError("");
              remember({
                original: event.target.value.trim().toLowerCase(),
                recovery: "",
              });
            }}
          />
        </label>
        <button
          className="button secondary"
          disabled={!canRecover}
          onClick={recover}
        >
          Recover interrupted case
        </button>
      </div>
      {validId && (
        <>
          {trial.variant && (
            <p>
              {conditions[trial.variant]}
              {trial.repetition && ` · repeat ${trial.repetition}`}
            </p>
          )}
          {origin && (
            <p>
              Original execution status · {origin.status.replaceAll("_", " ")}
            </p>
          )}
          <ExecutionLink
            id={trial.original}
            label="Original execution record"
            active={Boolean(execution)}
          />
        </>
      )}
      {trial.recovery && (
        <ExecutionLink
          id={trial.recovery}
          label="Recovery execution record"
          active={recoveryActive}
        />
      )}
    </section>
  );
}
