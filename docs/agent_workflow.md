# Agent workflow and document ownership

Root `AGENTS.md` is the entry point. Scoped files exist only for firmware, host,
frontend and shared-contract rules; descendants inherit them. Do not add another
instruction file for a status update, a short task or a duplicate vendor profile.
Current user instructions take precedence over saved guidance.

## Context maintenance

When useful durable context is missing, update its authoritative document unless
the user requires read-only work. This does not authorize unrelated implementation.
Keep the smallest useful change, with dates/provenance where needed. Separate user
decisions, proposals, source behavior and observed evidence; resolve stale guidance
without fabricating measurements. Exclude secrets and bulky/transient tool output.

| Information | Authoritative home |
| --- | --- |
| Durable agent behavior and task routing | Root or applicable scoped `AGENTS.md` |
| Requirements and user decisions | `project_brief.md` |
| Domain terms | Repository-root `CONTEXT.md` |
| Implemented layout and module responsibilities | `architecture.md` |
| Capability roadmap | `node_development_plan.md` |
| Current capabilities, limitations and checks | `status.md` |
| Detailed imported host history | `implementation_status.md` |
| In-scope implementation and physical qualification | `experiment_implementation_checklist.md` |
| Procedures and acceptance obligations | `test_procedures.md`, `test_experiment_catalog.md` |
| Wire rules and shared fixtures | `testbed_contract_v2.md`, repository-root `contracts/v2/` |
| Hardware decisions, pins and wiring evidence | Repository-root `hardware/README.md` and board profile |
| Significant design trade-offs | Short `adr/` record |
| GitHub issues, milestones, board and acceptance workflow | `github_workflow.md` |
| Work spanning sessions | `task_template.md` and a concrete `tasks/` handoff |
| Historical context | `history/`; never current agent instructions |

## Handoff discipline

Use `development.md` for check commands. Keep command examples repository-root
relative or state another working directory explicitly. After moving files,
update generators, build definitions, test consumers and documentation links.
Hardware assignment changes also update the board JSON, wiring table and diagram.
Record only checks actually performed and distinguish software fixtures from
physical qualification. Mention material context updates in the handoff.


## Parallel task claims

See [multi-agent operations](multi_agent_operations.md) for role configuration,
worker launch, verification, and the managed physical bench.

The lead assigns one task and a set of repository-relative paths to each worker.
Start the worker in its own clean, detached Git worktree at the approved
integration commit. Use the same full commit SHA and local claims directory for
all workers in a sprint. GitHub remains authoritative for issues, reviews and
project status. The claim file records temporary local ownership only.

Run these commands from a repository worktree. Set `worktree` to the path of the
worker's linked worktree and `base` to the approved full commit SHA.

```sh
python3 scripts/task_claims.py claim docs-example --owner docs-worker \
  --worktree "$worktree" --base "$base" --scope docs/agent_workflow.md
python3 scripts/task_claims.py list
python3 scripts/task_claims.py resume docs-example --owner docs-worker
python3 scripts/task_claims.py release docs-example --owner docs-worker
```

Use one `--scope` per file or directory. A directory claim covers its
descendants. Claims reserve a task ID, an owner, a worktree and its scoped paths
across all worktrees. The shared claims limit reads the lead checkout's native
worker limit, initially four. The state defaults
to `~/.local/state/esp-loralab/`. Use the same `--state-dir` override before the
subcommand for every participant in an isolated pilot or test. Claims coordinate
workers who follow the workflow.

Claims expire after 60 minutes by default. Set `--minutes` at claim or resume
time for the intended work period. A stale claim still reserves its slot and
paths. Before resuming or releasing it, confirm the previous worker has stopped
and inspect the worktree for retained edits. The recorded owner can renew with
`resume` after verifying the same detached baseline or relinquish the claim
with `release`. Release keeps the worktree and its edits intact. If the worktree
has moved, record and inspect the changes before the owner releases it. Keep
shared state under the command's control while workers are active.

Before reporting back, the worker records completed paths, exact verification
commands, evidence and remaining work in the task handoff. Give the lead any
changes that need a shared interface, central status, physical operation or
GitHub update so the lead can coordinate approval and integration. Software
task ownership grants edit scope. Hardware access follows its own controls.
