const roles = ["A", "B"] as const;
const counters = {
  internal_free_bytes: "Internal free heap",
  internal_largest_free_bytes: "Largest internal free block",
  psram_free_bytes: "PSRAM free",
} as const;

type Role = (typeof roles)[number];
type Counter = keyof typeof counters;
type NodeReadings<T> = Partial<Record<Role, Partial<Record<Counter, T>>>>;

export type Sec04RunRecovery = {
  assessment?: string;
  hardware_qualified?: boolean;
  seal?: {
    sha256?: string;
    envelope?: NodeReadings<[number, number]>;
  };
  final_idle_within_envelope?: boolean;
  final_idle_extended?: boolean;
  cleanup?: { confirmed?: boolean; error?: string };
};

export type Sec04CaseRecovery = {
  assessment?: string;
  immediate_delta?: NodeReadings<number>;
  sixty_second_delta?: NodeReadings<number>;
  outside_sealed_envelope?: Partial<Record<Role, string[]>>;
};

function assessment(value?: string) {
  return value?.replaceAll("_", " ") || "unavailable";
}

function envelopeOutcome(within?: boolean) {
  if (within === undefined) return "unavailable";
  return within ? "within sealed envelope" : "outside sealed envelope";
}

function bytes(value?: number, signed = false) {
  if (value === undefined) return "Unavailable";
  return `${signed && value > 0 ? "+" : ""}${value.toLocaleString()} B`;
}

const counterNames = Object.keys(counters) as Counter[];

export function ProcedureSec04RunRecovery({
  report,
  timingAssessment,
  recordedAssessment,
  hardwareValidated,
}: {
  report?: Sec04RunRecovery;
  timingAssessment?: string;
  recordedAssessment?: string;
  hardwareValidated: boolean;
}) {
  return (
    <section aria-label="SEC-04 matched memory recovery">
      <p>
        {timingAssessment || report
          ? `Timing assessment · ${assessment(timingAssessment)}`
          : `Recorded run assessment · ${assessment(recordedAssessment)}`}
      </p>
      <p>
        Matched memory recovery ·{" "}
        {report ? assessment(report.assessment) : "no report saved"}
      </p>
      {report && (
        <>
          <p>
            Final idle series ·{" "}
            {envelopeOutcome(report.final_idle_within_envelope)}
            {report.final_idle_extended === true
              ? " · extended observation"
              : ""}
          </p>
          <p>
            Final cleanup ·{" "}
            {report.cleanup?.confirmed === true
              ? "confirmed"
              : report.cleanup?.confirmed === false
                ? "unconfirmed"
                : "unavailable"}
            {report.cleanup?.error ? ` · ${report.cleanup.error}` : ""}
          </p>
          {report.seal ? (
            <details>
              <summary>Sealed idle envelope</summary>
              {report.seal.sha256 && <p>SHA-256 · {report.seal.sha256}</p>}
              <div className="table-scroll">
                <table aria-label="Sealed idle envelope">
                  <thead>
                    <tr>
                      <th scope="col">Counter</th>
                      {roles.map((role) => (
                        <th scope="col" key={role}>
                          Node {role}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {counterNames.map((counter) => (
                      <tr key={counter}>
                        <th scope="row">{counters[counter]}</th>
                        {roles.map((role) => {
                          const range =
                            report.seal?.envelope?.[role]?.[counter];
                          return (
                            <td key={role}>
                              {range
                                ? `${bytes(range[0])} to ${bytes(range[1])}`
                                : "Unavailable"}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          ) : (
            <p>Sealed idle envelope · unavailable</p>
          )}
        </>
      )}
      <p>
        Overall physical qualification ·{" "}
        {(report?.hardware_qualified ?? hardwareValidated)
          ? "recorded"
          : "pending"}
      </p>
    </section>
  );
}

export function ProcedureSec04CaseRecovery({
  report,
  timingAssessment,
}: {
  report?: Sec04CaseRecovery;
  timingAssessment?: string;
}) {
  return (
    <>
      <p>Timing assessment · {assessment(timingAssessment)}</p>
      <p>Matched memory recovery · {assessment(report?.assessment)}</p>
      {report && (
        <details>
          <summary>Case heap recovery</summary>
          <div className="table-scroll">
            <table aria-label="Case heap recovery">
              <thead>
                <tr>
                  <th scope="col">Counter</th>
                  <th scope="col">Immediate change</th>
                  <th scope="col">Change at 60 s</th>
                  <th scope="col">Sealed envelope at 60 s</th>
                </tr>
              </thead>
              <tbody>
                {roles.flatMap((role) => {
                  const outside = report.outside_sealed_envelope?.[role];
                  return counterNames.map((counter) => (
                    <tr key={`${role}-${counter}`}>
                      <th scope="row">
                        Node {role} · {counters[counter]}
                      </th>
                      <td>
                        {bytes(report.immediate_delta?.[role]?.[counter], true)}
                      </td>
                      <td>
                        {bytes(
                          report.sixty_second_delta?.[role]?.[counter],
                          true,
                        )}
                      </td>
                      <td>
                        {envelopeOutcome(outside && !outside.includes(counter))}
                      </td>
                    </tr>
                  ));
                })}
              </tbody>
            </table>
          </div>
        </details>
      )}
    </>
  );
}
