import { useEffect, useState } from "react";
import { Link2, Link2Off, RadioTower } from "lucide-react";
import type { Request } from "./NodeArtifacts";
import "./walkie.css";

type Last = {
  direction: "tx" | "rx";
  message_id: number;
  sender_id: string;
  samples: number;
  encoded_bytes: number;
  frames: number;
  span_us: number;
  radio_busy_us: number | null;
  rssi_dbm: number | null;
  snr_db: number | null;
  completed_us: number;
};
type Report = {
  state: string;
  pair_id: string | null;
  tx_messages: number;
  rx_messages: number;
  rx_rejected: number;
  rx_incomplete: number;
  last: Last | null;
  device_id: string;
};
type WalkieNode = {
  available: boolean;
  blocked: string | null;
  marker: { state: string; pair_id: string | null } | null;
  report: Report | null;
};
type LogRow = Last & {
  observed_at: string;
  role: string;
  device_id: string;
  pair_id: string | null;
};
type WalkieState = {
  refreshed: boolean | null;
  paired_together: boolean;
  policy: {
    radio: {
      frequency_hz: number;
      bandwidth_hz: number;
      spreading_factor: number;
      coding_rate_denominator: number;
      tx_power_dbm: number;
    };
    max_samples: number;
  };
  nodes: Record<string, WalkieNode>;
  log: LogRow[];
};

const post = (body: unknown = {}): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});
const seconds = (samples: number) => `${(samples / 8000).toFixed(2)} s`;
const ms = (us: number | null) =>
  us == null ? "—" : `${(us / 1000).toFixed(0)} ms`;
const signal = (value: number | null, unit: string) =>
  value == null ? "—" : `${value} ${unit}`;

export default function WalkiePanel({
  benchBusy,
  online,
  request,
  pending,
}: {
  benchBusy: boolean;
  online: boolean;
  request: Request;
  pending: boolean;
}) {
  const [walkie, setWalkie] = useState<WalkieState | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!online) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const load = () => {
      void fetch("/api/walkie", { signal: controller.signal })
        .then((response) => response.json())
        .then((value) => {
          if (controller.signal.aborted) return;
          setWalkie(value);
          setError("");
          timer = setTimeout(load, 2000);
        })
        .catch((cause) => {
          if (controller.signal.aborted) return;
          setError(String(cause.message || cause));
          timer = setTimeout(load, 5000);
        });
    };
    load();
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [online]);

  const nodes = walkie ? Object.entries(walkie.nodes) : [];
  const bothAvailable =
    nodes.length === 2 && nodes.every(([, n]) => n.available);
  const anyPaired = nodes.some(([, n]) => n.marker?.pair_id);
  const radio = walkie?.policy.radio;

  async function act(path: string, body: unknown = {}) {
    const result = await request(path, post(body));
    if (result) {
      const response = await fetch("/api/walkie");
      if (response.ok) setWalkie(await response.json());
    }
  }

  return (
    <section className="panel walkie-panel">
      <div className="radio-heading">
        <div>
          <h2>
            <RadioTower size={18} /> Walkie-talkie mode
          </h2>
          <p>
            Hold the push-to-talk button and speak (up to{" "}
            {walkie ? seconds(walkie.policy.max_samples) : "3 s"}); release to
            send. The other node plays the message when it has all of it. This
            works with or without the testbed connected, and pauses while the
            testbed runs work on that node.
          </p>
        </div>
        <span
          className={`radio-mode ${walkie?.paired_together ? "walkie-ok" : ""}`}
        >
          {walkie?.paired_together ? "A and B paired" : "Not paired together"}
        </span>
      </div>
      {radio && (
        <p className="walkie-settings">
          {(radio.frequency_hz / 1e6).toFixed(1)} MHz · SF
          {radio.spreading_factor} · {radio.bandwidth_hz / 1000} kHz · CR 4/
          {radio.coding_rate_denominator} · {radio.tx_power_dbm} dBm ·
          AES-128-GCM · Codec 2 3200
        </p>
      )}
      <div className="radio-actions">
        <button
          className="button primary"
          disabled={!online || pending || benchBusy || !bothAvailable}
          onClick={() => void act("/api/walkie/pair")}
        >
          <Link2 size={15} />
          {anyPaired ? "Re-pair A and B (new key)" : "Pair A and B"}
        </button>
        <button
          className="button secondary"
          disabled={!online || pending || benchBusy || !anyPaired}
          onClick={() => void act("/api/walkie/clear", { roles: "AB" })}
        >
          <Link2Off size={15} />
          Unpair both
        </button>
      </div>
      {error && (
        <p role="alert" className="hw-error">
          {error}
        </p>
      )}
      <div className="walkie-nodes">
        {nodes.map(([role, node]) => (
          <article key={role}>
            <strong>Node {role}</strong>
            {!node.available ? (
              <p>{node.blocked ?? "Walkie mode is unavailable."}</p>
            ) : (
              <>
                <span className="radio-mode">
                  {node.report?.state ?? node.marker?.state}
                </span>
                <p>
                  Pair {node.marker?.pair_id ?? "none"} ·{" "}
                  {node.report?.device_id ?? ""}
                </p>
                {node.report && (
                  <p>
                    Sent {node.report.tx_messages} · Heard{" "}
                    {node.report.rx_messages} · Rejected{" "}
                    {node.report.rx_rejected} · Incomplete{" "}
                    {node.report.rx_incomplete}
                  </p>
                )}
                {node.report?.last && (
                  <p>
                    Last{" "}
                    {node.report.last.direction === "tx" ? "sent" : "heard"}:{" "}
                    {seconds(node.report.last.samples)} ·{" "}
                    {node.report.last.frames} frames ·{" "}
                    {node.report.last.direction === "tx"
                      ? `radio busy ${ms(node.report.last.radio_busy_us)}`
                      : `${signal(node.report.last.rssi_dbm, "dBm")} · SNR ${signal(node.report.last.snr_db, "dB")}`}
                  </p>
                )}
              </>
            )}
          </article>
        ))}
      </div>
      <h3>Walkie traffic seen by the testbed</h3>
      {walkie?.refreshed === false && (
        <p>Counters pause while the bench runs other work.</p>
      )}
      {walkie?.log.length ? (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Observed</th>
                <th>Node</th>
                <th>Direction</th>
                <th>Length</th>
                <th>Frames</th>
                <th>Bytes</th>
                <th>Span</th>
                <th>Radio busy</th>
                <th>RSSI</th>
                <th>SNR</th>
              </tr>
            </thead>
            <tbody>
              {walkie.log.map((row, i) => (
                <tr key={`${row.observed_at}-${i}`}>
                  <td>{new Date(row.observed_at).toLocaleTimeString()}</td>
                  <td>{row.role}</td>
                  <td>{row.direction === "tx" ? "Sent" : "Heard"}</td>
                  <td>{seconds(row.samples)}</td>
                  <td>{row.frames}</td>
                  <td>{row.encoded_bytes}</td>
                  <td>{ms(row.span_us)}</td>
                  <td>{ms(row.radio_busy_us)}</td>
                  <td>{signal(row.rssi_dbm, "dBm")}</td>
                  <td>{signal(row.snr_db, "dB")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p>
          No walkie messages logged yet. Messages are logged while a node is
          connected; traffic sent with USB unplugged shows in the counters after
          reconnecting.
        </p>
      )}
    </section>
  );
}
