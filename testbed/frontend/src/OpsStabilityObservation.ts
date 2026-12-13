import { useEffect, useRef, useState } from "react";

export type OpsStabilityTarget = {
  run_id: string;
  case_id: string;
  window_id: string;
};

type NodeState = {
  id: "A" | "B";
  samples: readonly unknown[];
  diagnostics: readonly unknown[];
  operation_results: readonly unknown[];
};

type AppSnapshot = {
  hardware_nodes: readonly NodeState[];
  procedures: { runs: readonly unknown[]; active_run: unknown };
  radio_runs: { runs: readonly unknown[] };
  voice_runs: { runs: readonly unknown[] };
  physical_campaigns: { executions: readonly unknown[] };
  artifact_transfers: { transfers: readonly unknown[] };
  audio_operations: { operations: readonly unknown[] };
};

type View = "bench" | "experiments" | "campaigns" | "voice" | "results";
type Visibility = "visible" | "hidden" | "unavailable";
type FrameProbe = {
  status: "observed" | "unavailable" | "hidden" | "timed_out";
  first_callback_us: number | null;
  second_callback_us: number | null;
};

type Progress = { recorded: boolean; reason?: string };

const SEND_COOLDOWN_US = 10_000_000; // Transport admission bound, not a measured cadence.
const FRAME_PROBE_TIMEOUT_MS = 250;

function ticks(millis: number) {
  return Math.round(millis * 1000);
}

function visibility(): Visibility {
  const value: string = document.visibilityState;
  return value === "visible" || value === "hidden" ? value : "unavailable";
}

function arrays(snapshot: AppSnapshot) {
  const node = (role: "A" | "B") => {
    const hit = snapshot.hardware_nodes.find(({ id }) => id === role);
    return hit
      ? {
          health_samples: hit.samples.length,
          diagnostics: hit.diagnostics.length,
          operation_results: hit.operation_results.length,
        }
      : null;
  };
  const active = snapshot.procedures.active_run;
  const cases =
    active && typeof active === "object" && "cases" in active
      ? active.cases
      : null;
  return {
    node_a: node("A"),
    node_b: node("B"),
    procedure_runs: snapshot.procedures.runs.length,
    active_procedure_cases: Array.isArray(cases) ? cases.length : null,
    radio_runs: snapshot.radio_runs.runs.length,
    voice_runs: snapshot.voice_runs.runs.length,
    campaign_executions: snapshot.physical_campaigns.executions.length,
    artifact_transfers: snapshot.artifact_transfers.transfers.length,
    audio_operations: snapshot.audio_operations.operations.length,
  };
}

function browserHeap() {
  const source = (
    performance as Performance & {
      memory?: {
        usedJSHeapSize?: number;
        totalJSHeapSize?: number;
        jsHeapSizeLimit?: number;
      };
    }
  ).memory;
  const size = (value?: number) =>
    typeof value === "number" && Number.isSafeInteger(value) && value >= 0
      ? value
      : null;
  const used = size(source?.usedJSHeapSize);
  const total = size(source?.totalJSHeapSize);
  const limit = size(source?.jsHeapSizeLimit);
  if (
    used === null ||
    (total !== null && used > total) ||
    (limit !== null && (total ?? used) > limit)
  ) {
    return null;
  }
  return {
    used_js_heap_bytes: used,
    total_js_heap_bytes: total,
    js_heap_limit_bytes: limit,
  };
}

function framePair(
  observed: number,
  page: Visibility,
  signal: AbortSignal,
): Promise<FrameProbe> {
  const probe = (
    status: FrameProbe["status"],
    first: number | null = null,
    second: number | null = null,
  ): FrameProbe => ({
    status,
    first_callback_us: first,
    second_callback_us: second,
  });
  if (
    page !== "visible" ||
    typeof window.requestAnimationFrame !== "function"
  ) {
    return Promise.resolve(probe(page === "hidden" ? "hidden" : "unavailable"));
  }
  return new Promise((resolve) => {
    let first: number | null = null;
    let frame: number | undefined;
    function finish(value: FrameProbe) {
      clearTimeout(timer);
      if (frame !== undefined) window.cancelAnimationFrame(frame);
      signal.removeEventListener("abort", abort);
      resolve(value);
    }
    function abort() {
      finish(probe("unavailable"));
    }
    const timer = setTimeout(
      () => finish(probe("timed_out", first)),
      FRAME_PROBE_TIMEOUT_MS,
    );
    signal.addEventListener("abort", abort, { once: true });
    frame = window.requestAnimationFrame((time) => {
      if (visibility() !== "visible" || ticks(time) < observed) {
        finish(probe("unavailable"));
        return;
      }
      first = ticks(time);
      frame = window.requestAnimationFrame((next) => {
        if (
          first !== null &&
          visibility() === "visible" &&
          ticks(next) > first
        ) {
          finish(probe("observed", first, ticks(next)));
        } else {
          finish(probe("timed_out", first));
        }
      });
    });
  });
}

export function useOpsStabilityObservation(
  target: OpsStabilityTarget | null | undefined,
  documentId: string,
  online: boolean,
  view: View,
  snapshot: AppSnapshot,
) {
  const [progress, setProgress] = useState<
    (Progress & { window: string }) | null
  >(null);
  const state = useRef<{
    id: string;
    sequence: number;
    last: number | null;
    request: AbortController | null;
    terminal: boolean;
  } | null>(null);
  const windowId = target?.window_id;
  const runId = target?.run_id;
  const caseId = target?.case_id;

  useEffect(() => {
    if (!windowId) return;
    state.current = {
      id: windowId,
      sequence: 0,
      last: null,
      request: null,
      terminal: false,
    };
    return () => {
      state.current?.request?.abort();
      state.current = null;
    };
  }, [windowId, documentId]);

  useEffect(() => {
    const current = state.current;
    if (
      !windowId ||
      !runId ||
      !caseId ||
      !online ||
      !current ||
      current.id !== windowId ||
      current.terminal ||
      current.request
    ) {
      return;
    }
    const observed = ticks(performance.now());
    if (current.last !== null && observed - current.last < SEND_COOLDOWN_US)
      return;
    const controller = new AbortController();
    current.request = controller;
    current.last = observed;
    const scale = visibility();
    const row = {
      window_id: windowId,
      document_id: documentId,
      sequence: ++current.sequence,
      browser_observed_us: observed,
      visibility: scale,
      view,
      retained_arrays: arrays(snapshot),
      js_heap: browserHeap(),
    };
    void (async () => {
      try {
        const frames = await framePair(observed, scale, controller.signal);
        if (controller.signal.aborted) return;
        const response = await fetch(
          `/api/procedures/runs/${encodeURIComponent(runId)}/ops-stability-observation?case_id=${encodeURIComponent(caseId)}`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...row, frame_callbacks: frames }),
            signal: controller.signal,
          },
        );
        const result: Progress = await response.json();
        if (!response.ok || typeof result.recorded !== "boolean") {
          throw new Error("Browser observation endpoint rejected the receipt.");
        }
        if (!controller.signal.aborted) {
          setProgress({ ...result, window: windowId });
          current.terminal =
            !result.recorded &&
            (result.reason === "browser_document_changed" ||
              result.reason === "no_matching_active_stability_case" ||
              result.reason === "node_ownership_changed" ||
              result.reason === "outside_stability_window" ||
              result.reason === "retention_limit_reached");
        }
      } catch {
        if (!controller.signal.aborted) {
          setProgress({
            recorded: false,
            reason: "browser_observation_delivery_failed",
            window: windowId,
          });
        }
      } finally {
        current.request = null;
      }
    })();
  }, [snapshot, windowId, runId, caseId, documentId, view, online]);

  return progress?.window === windowId ? progress : null;
}
