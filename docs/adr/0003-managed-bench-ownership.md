# ADR 0003 — One managed physical bench owner

**Accepted for software pilot, December 9, 2026.** Physical adoption requires an
approved operating policy and attended verification.

Keep the existing physical Testbed backend, procedure runners, serial lifecycle
and evidence store. Add one host-wide backend lock to the production CLI and a
separate exclusive transaction lock for coordinated operations. Keep the same
private state location across all worktrees. The managed backend verifies a live
transaction and one-use request grant for mutations. The radio path checks the
managed execution window before transmission and during the RF wait.

An interrupted owner can lose its OS lock while hardware state remains unknown.
Keep a persistent journal and require attended reconciliation if cleanup or
deployment is uncertain. Disallow normal production backend startup against an
unsettled journal. The flash interface requires explicit operator policy,
verified artifacts and a known partition layout. The initial managed RF
surface covers one named finite unacknowledged DATA transfer.

GitHub and durable task handoffs remain the project authorities. Local task
claims, bench state and the conservative RF ledger are coordination state.
The supported entry points coordinate one local account. Old processes and
external tools require operator control. See [operating instructions](../multi_agent_operations.md).
