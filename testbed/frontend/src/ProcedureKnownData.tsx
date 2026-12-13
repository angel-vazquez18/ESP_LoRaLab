import { useId } from "react";

const groups = new Map([
  [
    "C1",
    {
      label: "C1 · 64-byte baseline",
      description:
        "Send unprotected numbered messages and verify exact recovered bytes.",
    },
  ],
  [
    "C2",
    {
      label: "C2 · Payload size boundaries",
      description:
        "Check independent payload readback at 1, 159 and 160 bytes.",
    },
  ],
  [
    "C3",
    {
      label: "C3 · Wrong-setting refusal and recovery",
      description:
        "The host refuses to arm nodes with mismatched settings, then attempts a fresh transfer with matching settings.",
    },
  ],
  [
    "receive-timeout",
    {
      label: "Supplemental · Receive timeout and recovery",
      description:
        "Arms only the receiver for a bounded timeout. A fresh matched transmission follows only after verified timeout and cleanup.",
    },
  ],
]);

export default function ProcedureKnownData({
  groups: availableGroups,
  group,
  disabled,
  onGroupChange,
}: {
  groups: readonly string[];
  group: string;
  disabled: boolean;
  onGroupChange: (group: string) => void;
}) {
  const descriptionId = useId();
  const description = group
    ? groups.get(group)?.description
    : availableGroups.includes("receive-timeout")
      ? "The default plan covers C1–C3. Select the supplemental timeout separately."
      : "The default plan covers C1–C3.";

  return (
    <label>
      Case group
      <select
        value={group}
        disabled={disabled}
        aria-describedby={description ? descriptionId : undefined}
        onChange={(event) => onGroupChange(event.target.value)}
      >
        <option value="">Default groups</option>
        {availableGroups.map((value) => (
          <option key={value} value={value}>
            {groups.get(value)?.label ?? value}
          </option>
        ))}
      </select>
      {description && <small id={descriptionId}>{description}</small>}
    </label>
  );
}
