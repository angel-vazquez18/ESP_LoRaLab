# Procedure results

The engineering source revision is `a641c08027e47fb6f3b80243b450342a9dc44591`. The procedure catalog has 23 visible entries. The December 13 scope decision leaves 22 procedures and 76 case families in scope. All 76 have software implementations. Full physical qualification remains open for every in-scope procedure. TIME-02 and its five case families stay visible for reference and saved evidence review.

- `procedure-coverage.csv` indexes the procedure requirements, checks, and current and historical software coverage. `case-family-coverage.csv` gives the individual family rows. `procedure-coverage.json` also records source hashes. The December 13 scope decision in the tracked status and operator guides governs the totals. The older ledger snapshots retain their original software dispositions.
- `model-01/model-01-c1-summary.json` records a new software-only execution using the engineering checkout's canonical evaluator and original vectors. All 90 vectors passed with zero residual and zero LDRO mismatches. The ZIP contains the authored inputs, evidence and verified member hashes. The CSV exposes the per-vector settings and calculated/reference results. Physical MODEL-01 C2/C3 qualification remains open.
- `historical-physical-observations.csv` and `.json` preserve selected prior development bench results and operator observations from saved metadata. `historical-sec04-timing-distributions.csv` records the 96 retained distributions from the earlier completed crypto timing study. Physical procedure qualification is separate from individual checks. RSSI and SNR are receiver readouts. The history includes failed and inconclusive results.
- The build scripts reference the local engineering metadata by relative path. Raw historical exports, speech recordings, and key material stay with their original custody. CSV cells containing no value are unavailable or inapplicable. In JSON these measurements use `null` or are omitted from an observation's metrics.

Run MODEL-01 C1 from the pinned engineering checkout using its installed testbed environment. The reproducibility script creates an isolated temporary store and opens no ports. A rerun creates fresh case timestamps and a new procedure ID. Its vectors and comparisons can be checked against the saved CSV.

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=testbed/src testbed/.venv/bin/python \
  /path/to/results/procedures/model-01/reproduce.py /path/to/empty-output-directory
```
