"""Build report coverage tables from the engineering checkout."""
import csv
import hashlib
import json
import re
import subprocess
from pathlib import Path

out = Path(__file__).parent
manual_path = Path("docs/test_procedures.md")
guide_dir = Path("docs/physical_validation")
ledger_dir = Path("local/sync-20261209/execution-readiness/final-node-integration")
current_path = ledger_dir / "procedure-progress.json"
historical_path = ledger_dir / "procedure-progress-before-20261213.json"
early_path = ledger_dir / "procedure-progress-reviewed-19.json"
sources = [manual_path, Path("docs/status.md"), Path("docs/experiment_implementation_checklist.md"), current_path, historical_path, early_path]
read_json = lambda path: json.loads(path.read_text())
historical = {row["id"]: row for row in read_json(historical_path)}
early = {row["id"]: row for row in read_json(early_path)}
catalog_path = Path("docs/test_experiment_catalog.md")
sources.append(catalog_path)
catalog = {cells[0]: cells[1:] for line in catalog_path.read_text().splitlines() if re.match(r"^\| [A-Z]+-\d+ \|", line) for cells in [[s.strip() for s in line.strip("|").split("|")]]}
manual = manual_path.read_text()
manual_sections = list(re.finditer(r"^# ([A-Z]+) (\d\d) ([^\n]+)", manual, re.M))
normative = {}
for i, section in enumerate(manual_sections):
    end = manual_sections[i + 1].start() if i + 1 < len(manual_sections) else len(manual)
    normative[f"{section.group(1)}-{section.group(2)}"] = section, manual[section.end():end]


def paragraph(section, label):
    return re.search(rf"^\*\*{label}:\*\* ([^\n]+)", section, re.M).group(1)


def options(text):
    return re.findall(r"\bC\d+\b", text)


def save_csv(name, rows):
    with (out / name).open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)


manual_case_aliases = {
    "PKT-02": ["C1"],
    "SEC-04": ["C1"],
    "VOICE-04": ["C1", "C2", "C3"],
}

procedures = []
case_rows = []
for current in read_json(current_path):
    procedure = current["id"]
    in_scope = procedure != "TIME-02"
    section_match, section = normative[procedure]
    guide_path = guide_dir / (procedure.lower().replace("-", "_") + ".md")
    sources.append(guide_path)
    guide = guide_path.read_text()
    title = guide.splitlines()[0].split(" — ", 1)[1]
    reconciliation = re.search(r"required families: (.*?); software-complete families: (.*?);", guide)
    issue = re.search(r"\[#(\d+)\]\(([^)]+)\)", guide)
    required = options(reconciliation.group(1))
    implemented = options(reconciliation.group(2))
    assert current["required_families"] == required and current["qualification_issue"] == int(issue[1])
    assert current["software_complete_families"] == implemented
    assert not current["physically_qualified"]
    catalog_row = catalog[procedure]
    status = "open" if in_scope else "descoped"
    case_matrix = guide.split("## Case matrix and execution criteria", 1)[1].split("\n### ", 1)[0]
    guide_cases = {}
    for line in case_matrix.splitlines():
        if line.startswith("|"):
            columns = [s.strip() for s in line.strip("|").split("|")]
            if columns[0] == "C1–C3":
                for case in required:
                    guide_cases[case] = columns[1]
            elif re.fullmatch(r"C\d+", columns[0]):
                guide_cases[columns[0]] = columns[1]
            elif columns[0] == "Authored case plan":
                for case in manual_case_aliases.get(procedure, []):
                    guide_cases[case] = columns[1]
    assert set(guide_cases) == set(required), (procedure, set(required) - set(guide_cases))
    for case in required:
        case_rows.append({
            "procedure_id": procedure,
            "case_family": case,
            "scope": "in_scope" if in_scope else "descoped",
            "software_status": ("implemented" if case in implemented else "open") if in_scope else "descoped",
            "historical_pre_scope_software_status": "implemented" if case in implemented else "open",
            "physical_qualification": status,
            "case_description": guide_cases[case],
            "procedure_guide": str(guide_path),
        })
    procedures.append({
        "procedure_id": procedure,
        "title": title,
        "scope": "in_scope" if in_scope else "descoped",
        "software_status": "implemented" if in_scope else "descoped",
        "physical_qualification": status,
        "required_case_families": required,
        "software_complete_families_at_source": implemented,
        "software_complete_families_pre_dec13": historical[procedure]["software_complete_families"],
        "software_complete_families_reviewed_19_snapshot": early[procedure]["software_complete_families"],
        "qualification_issue": issue[2],
        "cdr_reference": catalog_row[0],
        "prerequisites": paragraph(section, "Prerequisites"),
        "configurations_and_repetitions": paragraph(section, "Configuration and repetitions"),
        "acceptance_criteria": paragraph(section, "Acceptance criteria"),
        "required_measurements": paragraph(section, "Measurements"),
        "procedure_manual": f"{manual_path}#L{manual.count(chr(10), 0, section_match.start()) + 1}",
        "procedure_guide": str(guide_path),
        "scope_reason": "Operator descoped December 13. Shared 3.3 V pulse wiring and a timing instrument are unavailable, and the C5 carrier lacks timing pins." if not in_scope else "",
    })

assert len(catalog) == len(procedures) == 23
assert len(case_rows) == 81
assert sum(row["scope"] == "in_scope" for row in procedures) == 22
assert sum(row["scope"] == "in_scope" for row in case_rows) == 76
assert sum(row["software_status"] == "implemented" for row in case_rows) == 76
save_csv("procedure-coverage.csv", [
    {key: ", ".join(value) if isinstance(value, list) else value for key, value in row.items()}
    for row in procedures
])
save_csv("case-family-coverage.csv", case_rows)
(out / "procedure-coverage.json").write_text(json.dumps({
    "repository_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
    "counts": {
        "catalog_procedures": len(procedures),
        "in_scope_procedures": 22,
        "software_implemented_procedures": 22,
        "in_scope_case_families": 76,
        "software_implemented_case_families": 76,
        "physically_qualified_in_scope_procedures": 0,
        "descoped_procedures": 1,
        "descoped_case_families": 5,
    },
    "source_sha256": {str(path): hashlib.sha256(path.read_bytes()).hexdigest() for path in sources},
    "procedures": procedures,
    "case_families": case_rows,
}, indent=2, ensure_ascii=False) + "\n")
