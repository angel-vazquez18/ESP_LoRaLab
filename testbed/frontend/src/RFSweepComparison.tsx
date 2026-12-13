import { useState } from "react";

type Range = { count: number; min: number; median: number; max: number };
type Repetition = {
  case_id: string;
  repetition: number;
  values: Record<string, number | null>;
  rtt_requested?: number;
  rtt_verified?: number;
  rtt_timeouts?: number;
};
type Change = {
  before: number | null;
  after: number | null;
  delta: number | null;
};

export type SweepComparison = {
  factor: string;
  security: string;
  metrics: Record<string, string>;
  rtt_metrics?: string[];
  settings: {
    direction: string;
    value: number;
    cohort_id?: string;
    applied_value?: number | null;
    applied_security?: string | null;
    cohort_status?: string;
    cohort_reason?: string | null;
    repetitions: Repetition[];
    ranges: Record<string, Range | null>;
  }[];
  baselines: {
    direction: string;
    repetition: number;
    settings_matched: boolean;
    settings_match_status?: string;
    settings_match_reason?: string | null;
    changes: Record<string, Change>;
  }[];
};

const formatValue = (value: number | null | undefined) =>
  value == null
    ? "—"
    : value.toLocaleString(undefined, { maximumFractionDigits: 2 });

function settingLabel(factor: string, value: number) {
  if (factor === "spreading_factor") return `SF${value}`;
  if (factor === "bandwidth_hz") return `${value / 1000} kHz`;
  if (factor === "coding_rate_denominator") return `4/${value}`;
  return `${value} dBm`;
}

export default function RFSweepComparison({
  data,
  timing = false,
}: {
  data: SweepComparison;
  timing?: boolean;
}) {
  const timingMetrics = data.rtt_metrics ?? [];
  const metrics = Object.entries(data.metrics).filter(
    ([key]) => timingMetrics.includes(key) === timing,
  );
  const [metric, setMetric] = useState(metrics[0]?.[0] ?? "");
  const title = timing ? "Matched round-trip delay" : "RF comparison";
  const measurements = data.settings.flatMap((row) => {
    const range = row.ranges[metric];
    return range ? [range.min, range.max] : [];
  });
  const minimum =
    metric === "delivery_percent"
      ? 0
      : Math.floor(Math.min(...measurements, Infinity));
  const maximum =
    metric === "delivery_percent"
      ? 100
      : Math.ceil(Math.max(...measurements, -Infinity));
  const position = (value: number) =>
    maximum > minimum ? ((value - minimum) * 100) / (maximum - minimum) : 50;
  const scopes = new Map(
    data.settings.map((row) => [
      `${row.direction}/${row.applied_security ?? "unavailable"}`,
      { direction: row.direction, security: row.applied_security ?? null },
    ]),
  );

  return (
    <section className="rf-sweep-comparison" aria-label={title}>
      <div className="rf-sweep-controls">
        <h4>{title}</h4>
        <label>
          Metric
          <select
            value={metric}
            onChange={(event) => setMetric(event.target.value)}
          >
            {metrics.map(([key, label]) => (
              <option key={key} value={key}>
                {label}
              </option>
            ))}
          </select>
        </label>
      </div>
      {[...scopes].map(([key, { direction, security }]) => (
        <figure key={key} className="rf-sweep-plot">
          <figcaption>
            {direction.replace("_TO_", " → ")} ·{" "}
            {security === "aes128_gcm"
              ? "Applied AES-128-GCM"
              : security === "none"
                ? "Applied unprotected"
                : "Applied security unavailable"}
          </figcaption>
          {measurements.length > 0 && (
            <div className="rf-sweep-axis" aria-hidden="true">
              <span />
              <span>
                <span>{formatValue(minimum)}</span>
                <span>{formatValue(maximum)}</span>
              </span>
            </div>
          )}
          <ol>
            {data.settings
              .filter(
                (row) =>
                  row.direction === direction &&
                  (row.applied_security ?? null) === security,
              )
              .map((row) => {
                const range = row.ranges[metric];
                const replies = row.repetitions.reduce(
                  (count, trial) => count + (trial.rtt_verified ?? 0),
                  0,
                );
                const attempts = row.repetitions.reduce(
                  (count, trial) => count + (trial.rtt_requested ?? 0),
                  0,
                );
                const timeouts = row.repetitions.reduce(
                  (count, trial) => count + (trial.rtt_timeouts ?? 0),
                  0,
                );
                return (
                  <li
                    key={`${row.value}/${row.cohort_id ?? "historic"}`}
                    className="rf-sweep-row"
                  >
                    <strong>
                      {row.applied_value == null
                        ? `Requested ${settingLabel(data.factor, row.value)}`
                        : settingLabel(data.factor, row.applied_value)}
                      {row.applied_value != null &&
                        row.applied_value !== row.value &&
                        ` · Requested ${settingLabel(data.factor, row.value)}`}
                    </strong>
                    <div className="rf-sweep-track" aria-hidden="true">
                      {range && (
                        <>
                          <span
                            className="rf-sweep-range"
                            style={{
                              left: `${position(range.min)}%`,
                              width: `${position(range.max) - position(range.min)}%`,
                            }}
                          />
                          {row.repetitions.map((trial) => {
                            const value = trial.values[metric];
                            return value == null ? null : (
                              <span
                                key={trial.case_id}
                                className="rf-sweep-point"
                                style={{ left: `${position(value)}%` }}
                                title={`Repetition ${trial.repetition} · ${formatValue(value)}`}
                              />
                            );
                          })}
                        </>
                      )}
                    </div>
                    <span>
                      {range
                        ? `Median ${formatValue(range.median)} · ${formatValue(range.min)}–${formatValue(range.max)} · ${range.count}/${row.repetitions.length} repeats`
                        : `0/${row.repetitions.length} repeats with this measurement`}
                      {timing &&
                        ` · ${replies}/${attempts} verified replies · ${timeouts} timeouts`}
                      {row.cohort_id &&
                        row.cohort_status === "observed" &&
                        ` · Applied cohort ${row.cohort_id.slice(0, 8)}`}
                      {row.cohort_status !== "observed" &&
                        ` · ${row.cohort_reason ?? "Applied readback unavailable"}`}
                    </span>
                  </li>
                );
              })}
          </ol>
        </figure>
      ))}
      {data.baselines.length > 0 && (
        <details>
          <summary>Before and after baselines</summary>
          <table>
            <thead>
              <tr>
                <th>Direction</th>
                <th>Repeat</th>
                <th>Before</th>
                <th>After</th>
                <th>Change</th>
              </tr>
            </thead>
            <tbody>
              {data.baselines.map((pair) => {
                const change = pair.changes[metric];
                return (
                  <tr key={`${pair.direction}-${pair.repetition}`}>
                    <td>{pair.direction.replace("_TO_", " → ")}</td>
                    <td>{pair.repetition}</td>
                    <td>{formatValue(change?.before)}</td>
                    <td>{formatValue(change?.after)}</td>
                    <td>
                      {pair.settings_matched &&
                      pair.settings_match_status === "matched"
                        ? formatValue(change?.delta)
                        : (pair.settings_match_reason ??
                          "Applied readback unavailable")}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </details>
      )}
    </section>
  );
}
