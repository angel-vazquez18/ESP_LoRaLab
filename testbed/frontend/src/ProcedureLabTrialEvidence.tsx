import { useState } from "react";
import { TrialDetails, type LabTrial } from "./LabTrials";

export default function ProcedureLabTrialEvidence({
  runId,
  trialIds,
  request,
  online,
  pending,
}: {
  runId: string;
  trialIds: string[];
  request: (path: string, options?: RequestInit) => Promise<unknown>;
  online: boolean;
  pending: boolean;
}) {
  const [selected, setSelected] = useState(trialIds[0]);
  const [trial, setTrial] = useState<LabTrial | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState("");

  async function load() {
    if (!online || pending || working || !trialIds.includes(selected)) return;
    setWorking(true);
    setTrial(null);
    setError("");
    try {
      const result = (await request(
        `/api/lab/trials/${encodeURIComponent(selected)}`,
      )) as LabTrial | null;
      if (
        !result ||
        result.id !== selected ||
        result.enclosing_procedure_id !== runId ||
        !result.finished_at
      ) {
        setError(
          "The finished trial evidence for this procedure is unavailable.",
        );
        return;
      }
      setTrial(result);
    } catch {
      setError(
        "The finished trial evidence for this procedure is unavailable.",
      );
    } finally {
      setWorking(false);
    }
  }

  return (
    <details className="radio-settings">
      <summary>Original matched trials</summary>
      {trialIds.length > 1 && (
        <label>
          Retained trial
          <select
            value={selected}
            disabled={working}
            onChange={(event) => {
              setSelected(event.target.value);
              setTrial(null);
              setError("");
            }}
          >
            {trialIds.map((id) => (
              <option key={id}>{id}</option>
            ))}
          </select>
        </label>
      )}
      <button
        type="button"
        className="button secondary"
        disabled={!online || pending || working}
        onClick={() => void load()}
      >
        {working ? "Loading original trial…" : "Load original trial"}
      </button>
      {error && <p role="alert">{error}</p>}
      {trial && <TrialDetails trial={trial} />}
    </details>
  );
}
