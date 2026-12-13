import { useEffect, useState } from "react";
import { Download, Pause, Play, RefreshCw, Square, Upload } from "lucide-react";
import type { HardwareNode } from "./HardwareBench";
import "./physical-campaigns.css";

type Ref = { service: string; id: string };
type Header = {
  id: string;
  name: string;
  plan_id: string;
  status: string;
  mode?: "hardware" | "numerical";
  assessment?: string;
  stage: string;
  created_at: string;
  updated_at?: string;
  case_count: number;
  case_counts: Record<string, number>;
  parent_execution_id?: string | null;
  reason?: string | null;
  reason_code?: string | null;
  active_case_id?: string | null;
  active_batch_id?: string | null;
  restart_variant?: "restart_active" | "restart_paused" | null;
  pause_requested?: boolean;
  cancel_requested?: boolean;
  pending_outcome?: string | null;
  cleanup?: { confirmed: boolean } | null;
  physical_bindings?: Record<
    string,
    { device_id: string; boot_id: string; connection_id: string }
  >;
};
export type CampaignState = {
  execution_available: boolean;
  active: Header | null;
  executions: {
    id: string;
    status: string;
    created_at: string;
    plan_id: string;
  }[];
};
type Plan = {
  id: string;
  name: string;
  case_count: number;
  batch_count: number;
  duration_bound_s: number;
  plan_sha256: string;
  mode?: "hardware" | "numerical";
  if03?: { message_count: number; restart_variant?: string };
};
type Intent = {
  id: string;
  index: number;
  label: string;
  roles: string[];
  repetition: number;
  direction: string | null;
  case: Record<string, unknown>;
};
type ProcedureRadioResult = {
  procedure_id: string;
  matrix_case_id: string;
  assessment: string;
  cleanup_verified: boolean | null;
  planned_radio_children: number;
  linked_radio_run_ids: string[];
  public_vectors?: { role: string }[];
};
type Runtime = {
  case_id: string;
  index: number;
  status: string;
  intent: Intent;
  reason?: string | null;
  reason_code?: string | null;
  child: Ref | null;
  numerical_result?: {
    assessment: string;
    planned_vectors: number;
    verified_vectors: number;
    failed_vectors: number;
    unresolved_vectors: number;
  };
  if02_result?: ProcedureRadioResult;
  sec01_result?: ProcedureRadioResult;
  if01_result?: {
    procedure_id: string;
    matrix_case_id: string;
    assessment: string;
    role: "A" | "B";
    transport: "native_usb" | "uart";
    evidence_scope: string;
    cleanup_verified: boolean | null;
    ledger_entries: number;
  };
  mem01_result?: {
    procedure_id: string;
    matrix_case_id: string;
    assessment: string;
    observation_ms: number | null;
    observation_basis: string;
    cleanup_verified: boolean | null;
    observer_evidence: Partial<Record<"A" | "B", { export: string }>>;
  };
  grouped_known_data?: {
    message_count: number;
    session_id: string | null;
    members: {
      ordinal: number;
      status: string;
      child: Ref | null;
      reason: string | null;
    }[];
  };
  preflight?: { blockers: string[] };
};
type Page<T> = {
  rows: T[];
  offset: number;
  total: number;
  next_offset: number | null;
};
type PlanView = {
  record: Plan;
  cases: Page<Intent & { readiness: { ready: boolean; blockers: string[] } }>;
};
type ExecutionView = {
  record: Header;
  plan: Plan;
  cases: Page<Runtime>;
  active_case: Omit<Runtime, "intent"> | null;
  batch_runtime?:
    | {
        batch_id: string;
        case_ids: string[];
        status: string;
        elapsed_ns: number | null;
        duration_limit_s: number;
        within_limit: boolean | null;
      }[]
    | null;
};
type Request = (path: string, options?: RequestInit) => Promise<any>;
const terminal = new Set([
  "completed",
  "failed",
  "blocked",
  "cancelled",
  "interrupted",
]);
const root = "/api/physical-campaigns";
const storage = "loralab.physical-campaign.execution";
const label = (value: string) => value.replaceAll("_", " ");
const short = (value: string) => value.slice(0, 8);
const post = (body: unknown = {}) => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
function stored(key = storage) {
  try {
    return sessionStorage.getItem(key) || "";
  } catch {
    return "";
  }
}
async function read(path: string, signal?: AbortSignal) {
  const response = await fetch(path, { signal });
  const value = await response.json();
  if (!response.ok)
    throw new Error(
      typeof value.detail === "string"
        ? value.detail
        : "Campaign view unavailable",
    );
  return value;
}
function Pager({
  page,
  change,
  busy,
  name,
}: {
  page: Page<unknown>;
  change: (value: number) => void;
  busy: boolean;
  name: string;
}) {
  return (
    <div className="pc-pager">
      <span>
        {page.total
          ? `${page.offset + 1}–${page.offset + page.rows.length} of ${page.total}`
          : "No cases"}
      </span>
      <button
        className="button secondary"
        aria-label={`Previous ${name}`}
        disabled={busy || !page.offset}
        onClick={() => change(Math.max(0, page.offset - 32))}
      >
        Previous
      </button>
      <button
        className="button secondary"
        aria-label={`Next ${name}`}
        disabled={busy || page.next_offset == null}
        onClick={() => change(page.next_offset!)}
      >
        Next
      </button>
    </div>
  );
}
function ChildLink({ child }: { child: Ref }) {
  const bases: Record<string, string> = {
    diagnostic: "/api/diagnostic-runs",
    procedure: "/api/procedures/runs",
    audio: "/api/audio/operations",
    radio: "/api/radio/runs",
    voice: "/api/voice/runs",
  };
  return (
    <a
      href={`${bases[child.service]}/${child.id}`}
      target="_blank"
      rel="noreferrer"
    >
      {child.service} · {short(child.id)}
    </a>
  );
}
export default function PhysicalCampaigns({
  state = { execution_available: false, active: null, executions: [] },
  nodes,
  online,
  benchBusy,
  pending,
  request,
}: {
  state: CampaignState;
  nodes: HardwareNode[];
  online: boolean;
  benchBusy: boolean;
  pending: boolean;
  request: Request;
}) {
  const [plans, setPlans] = useState<Plan[]>([]),
    [planId, setPlanId] = useState(() => stored(`${storage}.plan`));
  const [planView, setPlanView] = useState<PlanView | null>(null),
    [planOffset, setPlanOffset] = useState(0),
    [planCases, setPlanCases] = useState<Set<string>>(new Set());
  const [selected, setSelected] = useState(stored),
    [view, setView] = useState<ExecutionView | null>(null);
  const [offset, setOffset] = useState(0),
    [picked, setPicked] = useState<Set<string>>(new Set());
  const [error, setError] = useState(""),
    [revision, setRevision] = useState(0);
  const [memoryRole, setMemoryRole] = useState<"" | "A" | "B">("");
  const [serialRole, setSerialRole] = useState<"A" | "B">("A");
  const [serialTransport, setSerialTransport] = useState<"native_usb" | "uart">(
    "native_usb",
  );
  const [loadingPlan, setLoadingPlan] = useState(false),
    [loading, setLoading] = useState(false);
  const [downloading, setDownloading] = useState(false),
    [downloaded, setDownloaded] = useState("");
  const active = state.active;
  const activeRevision =
    active?.id === selected
      ? active.updated_at
      : state.executions.find((row) => row.id === selected)?.status;
  const nodeRevision = nodes
    .map(
      (node) =>
        `${node.id}:${node.connection_id}:${node.connection_state}:${node.health?.state}`,
    )
    .join("|");
  const displayed = view?.record.id === selected ? view : null;
  const planDisplayed = planView?.record.id === planId ? planView : null;
  const selectablePlan = planDisplayed && !planDisplayed.record.if03;
  const canStartPlan =
    selectablePlan &&
    online &&
    !pending &&
    !benchBusy &&
    state.execution_available &&
    (planDisplayed.record.mode === "numerical" ||
      nodes.some((node) => node.connection_state === "connected"));
  const record = displayed?.record;
  const isTerminal = !!record && terminal.has(record.status);
  const isActive = !!record && active?.id === record.id;
  const controls =
    online &&
    !pending &&
    isActive &&
    record?.stage !== "cleanup" &&
    !record?.cancel_requested;
  function choosePlan(id: string) {
    setPlanId(id);
    setPlanOffset(0);
    setPlanView(null);
    setPlanCases(new Set());
  }
  function choose(id: string) {
    setSelected(id);
    setOffset(0);
    setPicked(new Set());
    setView(null);
    setDownloaded("");
    setError("");
    try {
      sessionStorage.setItem(storage, id);
    } catch {
      /* Selection remains local when storage is unavailable. */
    }
  }
  useEffect(() => {
    try {
      sessionStorage.setItem(`${storage}.plan`, planId);
    } catch {
      /* Optional UI preference. */
    }
  }, [planId]);
  useEffect(() => {
    if (!selected && (active || state.executions.length))
      choose(active?.id || state.executions[0].id);
  }, [selected, active?.id, state.executions.length]);
  useEffect(() => {
    if (!online) return;
    const controller = new AbortController();
    read(`${root}/plans?limit=100`, controller.signal)
      .then((data) => {
        setPlans(data.plans);
        if (data.plans.length)
          setPlanId((current) => current || data.plans[0].id);
      })
      .catch((cause) => {
        if (cause.name !== "AbortError") setError(String(cause));
      });
    return () => controller.abort();
  }, [online, revision]);
  useEffect(() => {
    if (!planId || !online) return;
    const controller = new AbortController();
    setLoadingPlan(true);
    read(`${root}/plans/${planId}/view?offset=${planOffset}`, controller.signal)
      .then(setPlanView)
      .catch((cause) => {
        if (cause.name !== "AbortError") {
          setPlanView(null);
          setError(String(cause));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingPlan(false);
      });
    return () => controller.abort();
  }, [planId, planOffset, online, nodeRevision, revision]);
  useEffect(() => {
    if (!selected || !online) return;
    const controller = new AbortController();
    setLoading(true);
    read(
      `${root}/executions/${selected}/view?offset=${offset}`,
      controller.signal,
    )
      .then(setView)
      .catch((cause) => {
        if (cause.name !== "AbortError") {
          setView(null);
          setError(String(cause));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [selected, offset, activeRevision, online, revision]);
  async function action(
    name: "start" | "start-selected" | "pause" | "resume" | "cancel" | "rerun",
  ) {
    const startPlan = name === "start" || name === "start-selected";
    if (
      startPlan &&
      (!canStartPlan || (name === "start-selected" && !planCases.size))
    )
      return;
    setError("");
    const path = startPlan
      ? `${root}/executions`
      : `${root}/executions/${selected}/${name}`;
    const body =
      name === "start-selected"
        ? { plan_id: planId, case_ids: [...planCases] }
        : name === "start"
          ? { plan_id: planId }
          : name === "rerun"
            ? { case_ids: [...picked] }
            : {};
    const result = await request(path, post(body));
    if (result) {
      if (startPlan || name === "rerun") choose(result.id);
      setRevision((value) => value + 1);
    }
  }
  async function saveProcedurePlan(
    kind: "crypto" | "numerical" | "if01" | "if02" | "mem01" | "sec01",
  ) {
    const crypto = kind === "crypto";
    const namedPlans = {
      if01: `if-01?role=${serialRole}&transport=${serialTransport}`,
      if02: "if-02",
      mem01: `mem-01${memoryRole ? `?role=${memoryRole}` : ""}`,
      sec01: "sec-01",
    };
    if (kind !== "crypto" && kind !== "numerical") {
      const result = await request(
        `${root}/plans/${namedPlans[kind]}`,
        post({}),
      );
      if (result) {
        choosePlan(result.id);
        setRevision((value) => value + 1);
      }
      return;
    }
    const result = await request(
      `${root}/plans`,
      post({
        name: crypto
          ? "SEC-04 paired local benchmarks"
          : "MODEL-01 C1 numerical",
        templates: [
          {
            label: crypto
              ? "Complete SEC-04 matrix"
              : "MODEL-01 C1 numerical vectors",
            case: crypto
              ? {
                  kind: "procedure",
                  catalog_id: "SEC-04",
                  roles: ["A", "B"],
                }
              : { kind: "model_numeric" },
          },
        ],
      }),
    );
    if (!result) return;
    choosePlan(result.id);
    setRevision((value) => value + 1);
  }
  async function exportEvidence() {
    if (!record) return;
    setError("");
    setDownloading(true);
    setDownloaded("");
    try {
      const response = await fetch(`${root}/executions/${record.id}/export`);
      if (!response.ok) {
        const value = await response.json();
        throw new Error(value.detail || "Campaign download failed");
      }
      const data = await response.arrayBuffer();
      const digest = [
        ...new Uint8Array(await crypto.subtle.digest("SHA-256", data)),
      ]
        .map((byte) => byte.toString(16).padStart(2, "0"))
        .join("");
      if (digest !== response.headers.get("X-Content-SHA256"))
        throw new Error("Campaign download hash differs");
      const url = URL.createObjectURL(
        new Blob([data], { type: "application/zip" }),
      );
      const link = document.createElement("a");
      link.href = url;
      link.download = `campaign-${record.id}.zip`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setDownloaded(`Downloaded campaign-${record.id}.zip · SHA-256 ${digest}`);
    } catch (cause) {
      setError(
        cause instanceof Error ? cause.message : "Campaign export failed",
      );
    } finally {
      setDownloading(false);
    }
  }
  const done = record
    ? Object.entries(record.case_counts)
        .filter(([name]) => !["pending", "running"].includes(name))
        .reduce((sum, [, count]) => sum + count, 0)
    : 0;
  return (
    <div className="physical-campaigns">
      {!online && (
        <p className="pc-warning" role="status">
          Backend connection unavailable. Retained views stay visible; controls
          are disabled.
        </p>
      )}
      {active && active.id !== selected && (
        <div className="pc-owner">
          <strong>A campaign owns the bench · {label(active.status)}</strong>
          <button
            className="button secondary"
            onClick={() => choose(active.id)}
          >
            View active campaign
          </button>
        </div>
      )}
      {error && (
        <div className="error-banner" role="alert">
          {error}
        </div>
      )}
      <section className="panel pc-plans" aria-label="Saved physical plans">
        <div className="panel-heading">
          <div>
            <h2>Saved plans</h2>
            <p>
              Starting creates a new execution. Unavailable cases remain
              recorded as blocked.
            </p>
          </div>
          <button
            className="button secondary"
            disabled={!online || loadingPlan || loading}
            onClick={() => {
              setError("");
              setRevision((value) => value + 1);
            }}
          >
            <RefreshCw size={14} /> Refresh campaign views
          </button>
        </div>
        <div className="pc-toolbar">
          <label>
            Campaign plan
            <select
              aria-label="Campaign plan"
              value={planId}
              onChange={(event) => choosePlan(event.target.value)}
            >
              <option value="">Select a saved plan</option>
              {plans.map((plan) => (
                <option key={plan.id} value={plan.id}>
                  {plan.name} · {plan.case_count} cases
                </option>
              ))}
            </select>
          </label>
          <button
            className="button primary"
            disabled={!canStartPlan}
            onClick={() => void action("start")}
          >
            <Play size={14} /> Start available cases
          </button>
          <button
            className="button secondary"
            disabled={!online || pending}
            onClick={() => void saveProcedurePlan("crypto")}
          >
            Save SEC-04 campaign plan
          </button>
          <button
            className="button secondary"
            disabled={!online || pending}
            aria-describedby="sec01-campaign-scope"
            onClick={() => void saveProcedurePlan("sec01")}
          >
            Save SEC-01 C3 campaign plan
          </button>
          <span id="sec01-campaign-scope">
            Run SEC-01 C1 and C2 in Experiments. Their full case windows exceed
            the campaign batch limit.
          </span>
          <button
            className="button secondary"
            disabled={!online || pending}
            onClick={() => void saveProcedurePlan("numerical")}
          >
            Save MODEL-01 C1 plan
          </button>
          <button
            className="button secondary"
            disabled={!online || pending}
            aria-describedby="if01-campaign-scope"
            onClick={() => void saveProcedurePlan("if01")}
          >
            Save IF-01 serial campaign plan
          </button>
          <label>
            IF-01 node
            <select
              value={serialRole}
              disabled={!online || pending}
              onChange={(event) =>
                setSerialRole(event.target.value as "A" | "B")
              }
            >
              <option value="A">Node A</option>
              <option value="B">Node B</option>
            </select>
          </label>
          <label>
            IF-01 transport
            <select
              value={serialTransport}
              disabled={!online || pending}
              onChange={(event) =>
                setSerialTransport(event.target.value as "native_usb" | "uart")
              }
            >
              <option value="native_usb">Native USB</option>
              <option value="uart">UART</option>
            </select>
          </label>
          <span id="if01-campaign-scope">
            Uses one already-owned connection. Three reconnect cases and three
            prior/current boot checks require attended steps in Experiments.
          </span>
          <button
            className="button secondary"
            disabled={!online || pending}
            onClick={() => void saveProcedurePlan("if02")}
          >
            Save complete IF-02 campaign plan
          </button>
          <label>
            MEM-01 scope
            <select
              value={memoryRole}
              disabled={!online || pending}
              onChange={(event) =>
                setMemoryRole(event.target.value as "" | "A" | "B")
              }
            >
              <option value="">Complete procedure, both nodes</option>
              <option value="A">Node A local cases</option>
              <option value="B">Node B local cases</option>
            </select>
          </label>
          <button
            className="button secondary"
            disabled={!online || pending}
            onClick={() => void saveProcedurePlan("mem01")}
          >
            Save MEM-01 campaign plan
          </button>
          <label
            className={`button secondary pc-import ${pending || !online ? "disabled" : ""}`}
          >
            <Upload size={14} /> Import plan settings
            <input
              type="file"
              accept=".json,application/json"
              aria-label="Import campaign settings JSON"
              disabled={pending || !online}
              onChange={async (event) => {
                const input = event.currentTarget,
                  file = input.files?.[0];
                if (!file) return;
                try {
                  if (file.size > 1048576)
                    throw new Error("Campaign settings must fit within 1 MiB");
                  const spec = JSON.parse(await file.text());
                  const saved = await request(`${root}/plans`, post(spec));
                  if (saved) {
                    choosePlan(saved.id);
                    setRevision((value) => value + 1);
                  }
                } catch (cause) {
                  setError(
                    cause instanceof Error
                      ? cause.message
                      : "Choose valid campaign settings JSON",
                  );
                } finally {
                  input.value = "";
                }
              }}
            />
          </label>
        </div>
        {planDisplayed?.record.if03 && (
          <p>Launch this grouped plan from the IF-03 procedure controls.</p>
        )}
        {benchBusy && (
          <p>
            The shared bench is owned. Finish or stop its active work before
            starting another execution.
          </p>
        )}
        {planDisplayed?.record.mode !== "numerical" &&
          !nodes.some((node) => node.connection_state === "connected") && (
            <p>
              Connect a compatible node in Bench overview. Local cases need one
              node; link cases need distinct A and B devices.
            </p>
          )}
        {!plans.length && (
          <p>
            No saved plans. Import campaign settings or save a plan through the
            CLI.
          </p>
        )}
        {loadingPlan && <p role="status">Updating plan requirements…</p>}
        {planDisplayed && (
          <>
            <p>
              {planDisplayed.record.case_count} saved cases ·{" "}
              {planDisplayed.record.batch_count} linked batches ·{" "}
              {planDisplayed.record.duration_bound_s} s declared scheduling
              reserve, not measured duration.
            </p>
            {selectablePlan && (
              <div className="pc-toolbar">
                <span role="status">
                  {planCases.size} planned cases selected
                </span>
                <button
                  className="button secondary"
                  disabled={!planCases.size}
                  onClick={() => setPlanCases(new Set())}
                >
                  Clear plan selection
                </button>
                <button
                  className="button primary"
                  disabled={!canStartPlan || !planCases.size}
                  onClick={() => void action("start-selected")}
                >
                  <Play size={14} /> Start selected cases
                </button>
              </div>
            )}
            <div className="pc-table">
              <table>
                <caption>
                  Saved case order and current page requirements
                </caption>
                <thead>
                  <tr>
                    {selectablePlan && <th>Select</th>}
                    <th>Order</th>
                    <th>Case</th>
                    <th>Node / repetition</th>
                    <th>Current requirements</th>
                  </tr>
                </thead>
                <tbody>
                  {planDisplayed.cases.rows.map((row) => (
                    <tr key={row.id}>
                      {selectablePlan && (
                        <td>
                          <input
                            type="checkbox"
                            aria-label={`Select planned case ${row.index + 1} ${row.label}`}
                            disabled={loadingPlan}
                            checked={planCases.has(row.id)}
                            onChange={({ currentTarget: { checked } }) =>
                              setPlanCases((previous) => {
                                const next = new Set(previous);
                                if (checked) next.add(row.id);
                                else next.delete(row.id);
                                return next;
                              })
                            }
                          />
                        </td>
                      )}
                      <td>{row.index + 1}</td>
                      <td>
                        {row.label}
                        <small>
                          {String(row.case.kind).replaceAll("_", " ")}
                        </small>
                        <small>
                          <code>{row.id}</code>
                        </small>
                      </td>
                      <td>
                        {row.direction ||
                          row.roles.join(", ") ||
                          "Numerical · no devices"}
                        <small>Repetition {row.repetition}</small>
                      </td>
                      <td>
                        <span className="badge neutral">
                          {row.readiness.ready
                            ? "Requirements available"
                            : "Blocked"}
                        </span>
                        {row.readiness.blockers.map((reason) => (
                          <small key={reason}>{reason}</small>
                        ))}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager
              page={planDisplayed.cases}
              change={setPlanOffset}
              busy={loadingPlan}
              name="planned cases"
            />
            <p className="pc-note">
              Requirements shown here are advisory for this page. Every case
              repeats its checks at execution.
            </p>
          </>
        )}
      </section>
      <section
        className="panel pc-execution"
        aria-label="Physical campaign execution"
      >
        <div className="panel-heading">
          <div>
            <h2>Execution history</h2>
            <p>
              Outcomes, child assessments and physical qualification remain
              separate.
            </p>
          </div>
        </div>
        <label className="pc-select">
          Saved execution
          <select
            aria-label="Saved campaign execution"
            value={selected}
            onChange={(event) => choose(event.target.value)}
          >
            <option value="">Select an execution</option>
            {selected &&
              !state.executions.some((row) => row.id === selected) && (
                <option value={selected}>
                  Saved execution · {short(selected)}
                </option>
              )}
            {state.executions.map((row) => (
              <option key={row.id} value={row.id}>
                {new Date(row.created_at).toLocaleString()} ·{" "}
                {label(row.status)} · {short(row.id)}
              </option>
            ))}
          </select>
        </label>
        {!state.executions.length && !selected && (
          <p>No executions yet. Saving or importing a plan starts no work.</p>
        )}
        {loading && <p role="status">Updating the saved case ledger…</p>}
        {displayed && record && (
          <>
            <div className="pc-heading">
              <div>
                <h3>{record.name}</h3>
                <span className="badge neutral">{label(record.status)}</span>
                <span className="pc-stage">{label(record.stage)}</span>
              </div>
              <code>{record.id}</code>
            </div>
            {record.parent_execution_id && (
              <p>
                Selected-case rerun of{" "}
                <button
                  className="text-button"
                  onClick={() => choose(record.parent_execution_id!)}
                >
                  {record.parent_execution_id}
                </button>
                . The original history is retained.
              </p>
            )}
            {record.reason && (
              <p className="pc-warning">
                {record.reason}
                {record.reason_code ? ` · ${label(record.reason_code)}` : ""}
              </p>
            )}
            {record.status === "interrupted" && (
              <p className="pc-warning">
                This execution will not resume. Reconnect as needed, then
                explicitly start fresh work or rerun selected cases.
              </p>
            )}
            <div
              className="pc-progress"
              role="progressbar"
              aria-label="Campaign cases finished"
              aria-valuemin={0}
              aria-valuemax={record.case_count}
              aria-valuenow={done}
            >
              <span style={{ width: `${(done / record.case_count) * 100}%` }} />
            </div>
            <p>
              {done} of {record.case_count} cases finished ·{" "}
              {Object.entries(record.case_counts)
                .map(([status, count]) => `${count} ${label(status)}`)
                .join(" · ")}
            </p>
            {record.name === "OPS-01 C7 linked bench campaign" && isActive && (
              <p>
                Navigate to another dashboard view and return to Campaigns in
                this tab during the run.
              </p>
            )}
            {record.name === "OPS-01 C7 operator Stop control" && isActive && (
              <p>
                During the control transmission, use Stop campaign. The
                completed baseline keeps its own evidence.
              </p>
            )}
            {displayed.batch_runtime && (
              <details className="pc-details">
                <summary>Observed campaign batches</summary>
                <ol>
                  {displayed.batch_runtime.map((batch) => (
                    <li key={batch.batch_id}>
                      {batch.case_ids.length} cases · {label(batch.status)}
                      {batch.elapsed_ns !== null &&
                        ` · ${(batch.elapsed_ns / 1e9).toFixed(1)} s of ${batch.duration_limit_s} s`}
                      {batch.within_limit === false && " · duration exceeded"}
                    </li>
                  ))}
                </ol>
              </details>
            )}
            <div className="pc-toolbar pc-actions">
              {record.pause_requested && !record.restart_variant ? (
                <button
                  className="button secondary"
                  disabled={!controls}
                  onClick={() => void action("resume")}
                >
                  <Play size={14} />
                  {record.status === "paused"
                    ? "Resume campaign"
                    : "Keep running"}
                </button>
              ) : (
                (!record.restart_variant ||
                  (record.restart_variant === "restart_paused" &&
                    !record.parent_execution_id &&
                    !record.pause_requested)) && (
                  <button
                    className="button secondary"
                    disabled={!controls}
                    onClick={() => void action("pause")}
                  >
                    <Pause size={14} /> Pause after current case
                  </button>
                )
              )}
              <button
                className="button secondary"
                disabled={!controls}
                onClick={() => void action("cancel")}
              >
                <Square size={14} /> Stop campaign
              </button>
              <button
                className="button secondary"
                disabled={!online || !isTerminal || downloading}
                onClick={() => void exportEvidence()}
              >
                <Download size={14} />
                {downloading
                  ? "Preparing verified download…"
                  : "Export campaign evidence"}
              </button>
            </div>
            {record.stage === "cleanup" && (
              <p role="status">
                Finishing cleanup before publishing the outcome
                {record.pending_outcome
                  ? ` (${label(record.pending_outcome)})`
                  : ""}
                .
              </p>
            )}
            {record.mode === "numerical" ? (
              <p>
                Numerical assessment {label(record.assessment ?? "pending")} ·
                no devices required.
              </p>
            ) : (
              <p>
                Cleanup:{" "}
                {record.cleanup == null
                  ? "not recorded yet"
                  : record.cleanup.confirmed
                    ? "confirmed idle"
                    : "unconfirmed"}
                . Physical qualification remains separate.
              </p>
            )}
            {downloaded && (
              <p className="pc-hash" role="status">
                {downloaded}
              </p>
            )}
            {record.physical_bindings && record.mode !== "numerical" && (
              <details className="pc-details">
                <summary>Enrolled devices and cleanup</summary>
                {Object.entries(record.physical_bindings).map(
                  ([role, binding]) => (
                    <p key={role}>
                      {role}: {binding.device_id} · boot {binding.boot_id} ·
                      connection {binding.connection_id}
                    </p>
                  ),
                )}
                <pre>{JSON.stringify(record.cleanup, null, 2)}</pre>
              </details>
            )}
            {!displayed.plan.if03 && (
              <div className="pc-toolbar">
                <span>{picked.size} selected for a new linked execution</span>
                <button
                  className="button secondary"
                  disabled={!isTerminal || !online}
                  onClick={() =>
                    setPicked(
                      new Set([
                        ...picked,
                        ...displayed.cases.rows.map((row) => row.case_id),
                      ]),
                    )
                  }
                >
                  Select this page
                </button>
                <button
                  className="button secondary"
                  disabled={!picked.size}
                  onClick={() => setPicked(new Set())}
                >
                  Clear selection
                </button>
                <button
                  className="button primary"
                  disabled={
                    !isTerminal ||
                    !picked.size ||
                    benchBusy ||
                    pending ||
                    !online
                  }
                  onClick={() => void action("rerun")}
                >
                  Rerun selected cases
                </button>
              </div>
            )}
            <div className="pc-table">
              <table>
                <caption>Saved execution case ledger</caption>
                <thead>
                  <tr>
                    <th>Select</th>
                    <th>Order / case</th>
                    <th>Outcome</th>
                    <th>Child / evidence</th>
                  </tr>
                </thead>
                <tbody>
                  {displayed.cases.rows.map((row) => (
                    <tr key={row.case_id}>
                      <td>
                        <input
                          type="checkbox"
                          aria-label={`Select case ${row.index + 1} ${row.intent.label}`}
                          disabled={!isTerminal || Boolean(displayed.plan.if03)}
                          checked={picked.has(row.case_id)}
                          onChange={(event) =>
                            setPicked((previous) => {
                              const next = new Set(previous);
                              if (event.target.checked) next.add(row.case_id);
                              else next.delete(row.case_id);
                              return next;
                            })
                          }
                        />
                      </td>
                      <td>
                        <strong>
                          {row.index + 1}. {row.intent.label}
                        </strong>
                        <small>
                          {row.intent.direction ||
                            row.intent.roles.join(", ") ||
                            "Numerical"}{" "}
                          · repetition {row.intent.repetition}
                        </small>
                        <details>
                          <summary>Saved settings</summary>
                          <pre>{JSON.stringify(row.intent.case, null, 2)}</pre>
                        </details>
                      </td>
                      <td>
                        <span className="badge neutral">
                          {label(row.status)}
                        </span>
                        {row.reason && <small>{row.reason}</small>}
                        {row.reason_code && (
                          <small>{label(row.reason_code)}</small>
                        )}
                        {row.numerical_result && (
                          <small>
                            {label(row.numerical_result.assessment)} ·{" "}
                            {row.numerical_result.verified_vectors}/
                            {row.numerical_result.planned_vectors} verified ·{" "}
                            {row.numerical_result.failed_vectors} failed ·{" "}
                            {row.numerical_result.unresolved_vectors} unresolved
                          </small>
                        )}
                        {row.if01_result && (
                          <div className="pc-case-detail">
                            Node {row.if01_result.role} ·{" "}
                            {label(row.if01_result.transport)} ·{" "}
                            {label(row.if01_result.assessment)} ·{" "}
                            {label(row.if01_result.evidence_scope)} ·{" "}
                            {row.if01_result.ledger_entries} evidence records ·{" "}
                            {row.if01_result.cleanup_verified === true
                              ? "Cleanup verified"
                              : "Cleanup unconfirmed"}
                            <a
                              href={`/api/procedures/runs/${encodeURIComponent(row.if01_result.procedure_id)}/export/zip?case_id=${encodeURIComponent(row.if01_result.matrix_case_id)}`}
                            >
                              IF-01 case evidence
                            </a>
                          </div>
                        )}
                        {row.mem01_result && (
                          <small>
                            {label(row.mem01_result.assessment)} ·{" "}
                            {row.mem01_result.observation_ms == null
                              ? row.mem01_result.observation_basis
                              : `${row.mem01_result.observation_ms / 1000} s observation`}{" "}
                            · cleanup{" "}
                            {row.mem01_result.cleanup_verified === true
                              ? "confirmed"
                              : "unconfirmed"}
                            {" · "}
                            <a
                              href={`/api/procedures/runs/${encodeURIComponent(row.mem01_result.procedure_id)}/export/zip?case_id=${encodeURIComponent(row.mem01_result.matrix_case_id)}`}
                            >
                              MEM-01 case ZIP
                            </a>
                            {Object.entries(
                              row.mem01_result.observer_evidence,
                            ).map(([role, entry]) => (
                              <span key={role}>
                                {" · "}
                                <a href={entry.export}>
                                  Node {role} observer export
                                </a>
                              </span>
                            ))}
                          </small>
                        )}
                        {[row.if02_result, row.sec01_result].map(
                          (result) =>
                            result && (
                              <small key={result.procedure_id}>
                                {label(result.assessment)} ·{" "}
                                {result.linked_radio_run_ids.length}/
                                {result.planned_radio_children} radio runs
                                {result.public_vectors &&
                                  ` · ${result.public_vectors.length} verified public-vector checks`}
                                {" · "}
                                <a
                                  href={`/api/procedures/runs/${encodeURIComponent(result.procedure_id)}/export/zip?case_id=${encodeURIComponent(result.matrix_case_id)}`}
                                >
                                  Case evidence ZIP
                                </a>
                              </small>
                            ),
                        )}
                      </td>
                      <td>
                        {row.grouped_known_data ? (
                          <details>
                            <summary>
                              {
                                row.grouped_known_data.members.filter(
                                  (member) => member.status === "completed",
                                ).length
                              }
                              {" of "}
                              {row.grouped_known_data.message_count} messages
                            </summary>
                            {row.grouped_known_data.session_id && (
                              <small>
                                Session {row.grouped_known_data.session_id}
                              </small>
                            )}
                            <ol>
                              {row.grouped_known_data.members.map((member) => (
                                <li key={member.ordinal}>
                                  {label(member.status)}{" "}
                                  {member.child && (
                                    <ChildLink child={member.child} />
                                  )}
                                  {member.reason && (
                                    <small>{member.reason}</small>
                                  )}
                                </li>
                              ))}
                            </ol>
                          </details>
                        ) : row.child ? (
                          <ChildLink child={row.child} />
                        ) : (
                          "No child started"
                        )}
                        <small>{short(row.case_id)}</small>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Pager
              page={displayed.cases}
              change={setOffset}
              busy={loading}
              name="execution cases"
            />
          </>
        )}
      </section>
    </div>
  );
}
