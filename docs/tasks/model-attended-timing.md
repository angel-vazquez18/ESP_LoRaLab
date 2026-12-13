# MODEL-01 C3 attended timing evidence

Use this workflow to review finished C3 cases from an attended acquisition or
a retained host archive. The [procedure](../test_procedures.md#model-01-airtime-and-delivery-model-validation)
defines the workload and acceptance criteria. Physical qualification still
requires the bench evidence in that procedure.

## Original timing custody

For an authorized attended acquisition, follow the
[trusted MODEL-01 host timing setup](../development.md#trusted-model-01-host-timing).
The independent prediction and uncertainty origins must cover the selected
plan, case, repetition, member ordinal, direction, exact compiled child,
host runtime and current node connections. Their original documents and
tolerances must be committed before the parent acquisition starts.

The trusted host provider is the producer of the committed member selection
and the terminal capture receipt. Preserve the original authority revision and
origin documents, private timing store, procedure ledger and original radio
store together. The signed authority mode retains the selected revision for
later verification even when the live selector advances. The host keeps
private authority bytes outside case exports. Historical records without
committed preselection remain without verified signed timing.

## Review a finished case

1. Use the originating host's trusted custody configuration. Select the exact
   MODEL-01 C3 run and case. The dashboard reads
   `GET /api/procedures/runs/{run_id}/model-timing-evidence?case_id={case_id}`.
   The selected-case ZIP includes the same view as
   `host-timing-comparison.json`.

   Each verified signed timing member includes a `payload_receipt` with the
   length and SHA-256 of the original source and recovered files. Both are
   read from the selected child's archive and compared with the known bytes
   derived from the authored workload. Missing, altered or mismatched files
   exclude that member from the current timing result. In ordinary C3 cases
   the report gives the current verified-member count alongside the recorded
   terminal assessment. Investigate a reduced count using the original
   archive and its paired timing store.
2. For a controlled retry case, read `controlled_retry_assessment`. Each
   member identifies its exact saved child and separately reports whether
   signed timing verified. For a verified retry observation,
   `control_custody` reports `verified`, `missing` or `invalid`.
   When the original delivery cannot be verified, control custody is
   `unassessed`. The view retains the original wire digest and sender budget
   evidence. The original bytes remain in the radio store.
3. Confirm the case has one original matched control pair and one verified
   timing receipt for every retry member. Each pair must come from the
   original enclosing trial and its case ledger entry, with the exact
   before, retry and after children and original wire hashes. The review
   verifies chronology, clean terminal state, fresh sessions and key sets,
   exact known payloads and the same connections and settings. Separately
   keep any signed timing discrepancy and the terminal assessment.

The host's nested lab-trial workflow produces the enclosing trial and ledger
entry used for control verification. The stock MODEL-01 C3 runner currently
retains only its member radio children. It does not call that producer.
The original enclosing control pairs are therefore absent from its controlled
retry archives. A stand-alone control or a later matched run cannot establish
that original custody. Keep such a case inconclusive and retain the evidence
it did verify.
