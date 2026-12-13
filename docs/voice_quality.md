# Saved voice timing and intelligibility review

The VOICE-04 review accepts saved voice run IDs. It checks encoded
transport integrity and both PCM artifacts before creating playback
entries. A seeded order gives each clip a stable code. The report
retains the corresponding source/decoded role, SHA-256, WAV endpoint
and waveform. It keeps each named stage in its original node clock
domain and preserves unavailable one-way timing.

If a saved run or linked artifact cannot be inspected, the review records
that run and its error under exclusions. Other verified runs remain
available for review. Ratings still require a current clip and matching
artifact hash.

In the Voice workspace, open **Saved listening review**, select one or
more verified voice runs, and prepare the coded playback order. Use the
clip selector to listen and inspect the waveform, then record the listener
ID, score and notes. Download the review JSON to retain the submitted
scores, clip order, code mapping and artifact hashes. Use a coded listener
ID for shared evidence.

**Stage duration distributions** retains individual samples and minimum,
median, nearest-rank p95 and maximum by stage, direction, source and
radio/link configuration. Each duration uses its original node clock.
The report includes the sample device, boot, and run identities.

For CLI review, start with a JSON document such as
`{"run_ids":["a-saved-voice-run-uuid"],"seed":743}` and run:

```sh
uv run --project testbed lora-testbed voice-review review.json > review-plan.json
```

Use the returned order when presenting clips. Add a `ratings` list to
the same request to evaluate listener observations. Each rating
includes `listener_id`, `clip_code`, `audio_sha256`, `score` from 1
through 5 and optional `notes`. The same backend also exposes
`POST /api/voice/review`. Re-running the request with its ratings
produces a report with individual scores, counts, and the listeners
who rated both the source and decoded clip.

The saved artifact hash must match the rated clip. The report keeps
operator listening separate from playback command completion. Attended
speech, physical listening, timing calibration and the complete
direction/repetition bench study remain open.

## Saved reference study coverage

Use the optional `reference_coverage` object in the same review request to
retain the three-reference VOICE-04 case ledger for one declared
configuration. Supply these fields.

| Field | Saved study input |
| --- | --- |
| `study_id`, `configuration_id` | Labels for the study and its fixed configuration |
| `radio`, `link` | Radio and link parameters, using the same object shapes as a saved voice run request |
| `references` | Exactly three entries with `reference_id`, archived `wav_sha256`, verified raw `pcm_sha256`, and exact `sample_count` |
| `cases` | A list of saved run mappings with `reference_id`, `direction` (`A_TO_B` or `B_TO_A`), `repetition` (1 through 3), and `run_id` |

Reference IDs, WAV hashes and PCM hashes must each be distinct. The WAV hash
comes from the archived reference metadata. The verified PCM hash comes
from the source artifact inspection. A saved run may occupy one slot.
Omit unavailable mappings to retain explicit missing rows. The review
includes mapped runs automatically. Optional `run_ids` can add other
saved clips within the shared limit of 36 distinct runs.

The report lists 18 slots and separates bound runs from reviewed cases.
Binding checks the archived reference and source hashes, direction and
roles, linked protected radio record, codec format, and both nodes'
applied radio and link settings. A reviewed slot requires intact encoded
transport and source and decoded PCM, a linked completed receiver
playback, a recorded positive receiver hearing observation and at least
one listener who scored both clips. Coverage retains reports of inaudible
playback and every eligible rating score. Missing data, mismatched
evidence and stale ratings remain visible alongside other clips and ratings.

The acquisition study verifies the radio child against the original
connection on each role, checks its retained wire trace, and compares the
archived encoded source and recovered bytes. The case shows the observed
sender DATA interval and the host's RF-child transaction separately. The
full 36-slot reference and microphone matrix exercised this path in native
fixtures. Actual listener scores and calibrated one-way timing require the
attended observations.

The configuration label identifies the requested study. Coverage checks
the settings actually available in the saved records. Microphone-source
coverage, fixed physical gain and reproduction conditions, acoustic
measurements, and TIME-02 calibration remain separate requirements.
`calibrated_one_way_available` describes the archived timing status
per mapped case. A filled reference ledger provides saved evidence for
review. Physical qualification requires the attended observations and
complete procedure acceptance.
