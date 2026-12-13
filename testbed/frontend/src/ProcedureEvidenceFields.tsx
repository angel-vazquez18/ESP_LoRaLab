import { useId } from "react";

const nodeRoles = ["A", "B"] as const;
const linkDirections = ["A_TO_B", "B_TO_A"] as const;
const restartVariants = ["restart_active", "restart_paused"] as const;
const ordinals = [1, 2, 3] as const;

type Role = (typeof nodeRoles)[number];
type Direction = (typeof linkDirections)[number];
type RestartVariant = (typeof restartVariants)[number];
type Ordinal = (typeof ordinals)[number];

export type EvidenceSelection = {
  catalogId: string;
  group: string;
  role: Role | "both";
  direction: Direction | "both";
  quick: boolean;
};

type CaseCoordinates = { repetition: Ordinal } & (
  | { group: "C1" | "C2"; role: Role; utterance: Ordinal }
  | { direction: Direction; utterance: Ordinal }
  | { variant: RestartVariant; direction?: Direction }
  | { target_role: Role; direction: Direction }
);

const idLabels = {
  capture: "Microphone capture operation ID",
  codec: "Codec 2 round-trip operation ID",
  playback: "Local playback operation ID",
  voice_run_id: "Microphone voice run ID",
  interrupted: "Interrupted radio run ID",
  recovery: "Recovery radio run ID",
  stale_boot_procedure: "IF-01 stale-boot procedure run ID",
};
type EvidenceId = keyof typeof idLabels;

const evidenceTypes = {
  local_voice_evidence: {
    identifiers: ["capture", "playback"],
    help: "In Bench, find the full IDs of the completed microphone and playback operations on this node. Record what was heard on its speaker.",
  },
  voice_microphone_evidence: {
    identifiers: ["voice_run_id"],
    help: "In Voice, inspect the saved microphone clip for this direction. Retain both known-data comparisons and the listening observation from the receiving speaker.",
  },
  campaign_restart_evidence: {
    identifiers: ["interrupted", "recovery"],
    help: "In Campaigns, find the interrupted execution for the selected active or paused stage and its linked recovery execution. The restart and recovery require a separate attended window.",
  },
  ops_restart_evidence: {
    identifiers: ["interrupted", "recovery"],
    help: "In Campaigns, find the interrupted execution and its linked recovery execution. Match the selected direction and the active or paused stage for the attended restart.",
  },
  ops_usb_evidence: {
    identifiers: ["interrupted", "recovery"],
    help: "Find the saved radio runs for the attended USB interruption and the verified fresh transfer. Select the node that lost USB and the direction of the interrupted transfer.",
  },
  ops_reset_evidence: {
    identifiers: ["interrupted", "recovery", "stale_boot_procedure"],
    help: "Find the saved radio runs for the attended reset and the verified fresh transfer. Link the IF-01 procedure run that recorded rejection of an old boot command and the later idle readback.",
  },
} as const satisfies Record<
  string,
  { identifiers: readonly EvidenceId[]; help: string }
>;

type EvidenceField = keyof typeof evidenceTypes;
type Slot = {
  field: EvidenceField;
  coordinates: CaseCoordinates;
  label: string;
};

type Links = Partial<Record<EvidenceId, string>>;
export type EvidenceDrafts = Record<string, Links>;
type EvidenceDocument = Partial<
  Record<EvidenceField, (CaseCoordinates & Links)[]>
>;

const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const directionLabels = { A_TO_B: "A → B", B_TO_A: "B → A" } as const;
const restartLabels = {
  restart_active: "Restart while active",
  restart_paused: "Restart while paused",
} as const;

export function attendedSlots({
  catalogId,
  group,
  role,
  direction,
  quick,
}: EvidenceSelection): Slot[] {
  const repetitions = quick ? ([1] as const) : ordinals;
  const roles = role === "both" ? nodeRoles : [role];
  const directions = direction === "both" ? linkDirections : [direction];
  const slots: Slot[] = [];
  const includes = (caseGroup: string) => !group || group === caseGroup;
  const add = (
    field: EvidenceField,
    coordinates: CaseCoordinates,
    label: string,
  ) =>
    slots.push({
      field,
      coordinates,
      label: `${label} · repeat ${coordinates.repetition}`,
    });

  for (const repetition of repetitions) {
    if (catalogId === "VOICE-01") {
      for (const caseGroup of ["C1", "C2"] as const) {
        if (!includes(caseGroup)) continue;
        const stage = caseGroup === "C1" ? "Raw playback" : "Codec playback";
        for (const role of roles) {
          for (const utterance of ordinals) {
            add(
              "local_voice_evidence",
              { group: caseGroup, role, utterance, repetition },
              `${caseGroup} · ${stage} · Node ${role} · utterance ${utterance}`,
            );
          }
        }
      }
    } else if (catalogId === "VOICE-02" && includes("C2")) {
      for (const direction of directions) {
        for (const utterance of ordinals) {
          add(
            "voice_microphone_evidence",
            { direction, utterance, repetition },
            `C2 · ${directionLabels[direction]} · utterance ${utterance}`,
          );
        }
      }
    } else if (catalogId === "IF-03" && includes("C6")) {
      for (const variant of restartVariants) {
        add(
          "campaign_restart_evidence",
          { variant, repetition },
          `C6 · ${restartLabels[variant]}`,
        );
      }
    } else if (catalogId === "OPS-01") {
      for (const direction of directions) {
        for (const target_role of nodeRoles) {
          if (includes("C1")) {
            add(
              "ops_usb_evidence",
              { target_role, direction, repetition },
              `C1 · USB loss on ${target_role} · ${directionLabels[direction]}`,
            );
          }
          if (includes("C2")) {
            add(
              "ops_reset_evidence",
              { target_role, direction, repetition },
              `C2 · Reset on ${target_role} · ${directionLabels[direction]}`,
            );
          }
        }
        if (includes("C3")) {
          for (const variant of restartVariants) {
            add(
              "ops_restart_evidence",
              { variant, direction, repetition },
              `C3 · ${restartLabels[variant]} · ${directionLabels[direction]}`,
            );
          }
        }
      }
    }
  }
  return slots;
}

export function slotKey(slot: Slot) {
  return JSON.stringify([slot.field, slot.coordinates]);
}

function identifiers(slot: Slot): readonly EvidenceId[] {
  if (slot.field === "local_voice_evidence" && "group" in slot.coordinates) {
    return slot.coordinates.group === "C2"
      ? ["capture", "codec", "playback"]
      : ["capture", "playback"];
  }
  return evidenceTypes[slot.field].identifiers;
}

function inspectLinks(slot: Slot, drafts: EvidenceDrafts) {
  const links = drafts[slotKey(slot)];
  const ids = identifiers(slot);
  const values = ids.map((id) => (links?.[id] ?? "").trim().toLowerCase());
  if (values.every((value) => !value)) return { status: "empty" } as const;
  if (values.some((value) => !value)) return { status: "incomplete" } as const;
  if (values.some((value) => !uuid.test(value)))
    return { status: "invalid" } as const;
  return {
    status: "entered",
    links: Object.fromEntries(ids.map((id, index) => [id, values[index]])),
  } as const;
}

export function prepareEvidence(slots: Slot[], drafts: EvidenceDrafts) {
  const document: EvidenceDocument = {};
  for (const slot of slots) {
    const result = inspectLinks(slot, drafts);
    if (result.status === "empty") continue;
    if (result.status !== "entered")
      return { issue: slot, status: result.status } as const;
    (document[slot.field] ??= []).push({
      ...slot.coordinates,
      ...result.links,
    });
  }
  return { document, status: "ready" } as const;
}

export default function ProcedureEvidenceFields({
  slots,
  drafts,
  selectedKey,
  hasPreviewError,
  onSelect,
  onChange,
  pending,
}: {
  slots: Slot[];
  drafts: EvidenceDrafts;
  selectedKey: string;
  hasPreviewError: boolean;
  onSelect: (key: string) => void;
  onChange: (drafts: EvidenceDrafts) => void;
  pending: boolean;
}) {
  const selectId = useId();
  const slot =
    slots.find((candidate) => slotKey(candidate) === selectedKey) ?? slots[0];
  if (!slot) return null;
  const key = slotKey(slot);
  const states = slots.map((candidate) => ({
    key: slotKey(candidate),
    slot: candidate,
    status: inspectLinks(candidate, drafts).status,
  }));
  const entered = states.filter(({ status }) => status === "entered").length;
  const incomplete = states.filter(
    ({ status }) => status === "incomplete" || status === "invalid",
  ).length;
  const active = states.find(({ key: candidate }) => candidate === key);
  const isCampaign =
    slot.field === "campaign_restart_evidence" ||
    slot.field === "ops_restart_evidence";

  return (
    <fieldset className="matrix-references" disabled={pending}>
      <legend>Saved attended evidence</legend>
      <p role="status">
        IDs entered for {entered} of {slots.length} selected cases.
        {incomplete > 0 &&
          ` Incomplete or invalid IDs in ${incomplete} cases.`}{" "}
        Preview checks record availability and shows which cases are ready.
      </p>
      <label htmlFor={selectId}>Evidence case</label>
      <select
        id={selectId}
        value={key}
        onChange={(event) => onSelect(event.target.value)}
      >
        {states.map(({ key, slot, status }) => (
          <option key={key} value={key}>
            {slot.label}
            {status === "entered" && " · IDs entered"}
            {status === "incomplete" && " · Incomplete"}
            {status === "invalid" && " · Invalid ID"}
          </option>
        ))}
      </select>
      <p>{evidenceTypes[slot.field].help}</p>
      {slot.field === "local_voice_evidence" &&
        "group" in slot.coordinates &&
        slot.coordinates.group === "C2" && (
          <p>
            Link the codec run and the playback that used its decoded audio.
          </p>
        )}
      {identifiers(slot).map((id) => {
        const value = drafts[key]?.[id] ?? "";
        const invalid =
          value.trim() !== "" && !uuid.test(value.trim().toLowerCase());
        const label =
          isCampaign && id === "interrupted"
            ? "Interrupted campaign execution ID"
            : isCampaign && id === "recovery"
              ? "Recovery campaign execution ID"
              : idLabels[id];
        const inputId = `${selectId}-${id}`;
        return (
          <div key={id}>
            <label htmlFor={inputId}>{label}</label>
            <input
              id={inputId}
              value={value}
              spellCheck={false}
              autoComplete="off"
              autoCapitalize="none"
              aria-invalid={invalid || (hasPreviewError && !value.trim())}
              onChange={(event) =>
                onChange({
                  ...drafts,
                  [key]: { ...drafts[key], [id]: event.target.value },
                })
              }
            />
          </div>
        );
      })}
      {active && active.status !== "empty" && (
        <button
          className="button secondary"
          type="button"
          onClick={() => {
            const remaining = { ...drafts };
            delete remaining[key];
            onChange(remaining);
          }}
        >
          Clear selected links
        </button>
      )}
    </fieldset>
  );
}
