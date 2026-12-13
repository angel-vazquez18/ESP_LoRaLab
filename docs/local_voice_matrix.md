# One-node audio matrix

## Microphone capture and playback

VOICE-01 C1 reviews a three-second microphone recording and its raw
playback. C2 adds a Codec 2 encode/decode round trip and reviews playback
of the decoded file. The review can run from saved records after
disconnecting the node.

1. Enroll the approved node on **Bench**, then select **VOICE-01** under
   **Experiments**. Choose C1 or C2, node, utterance and repeat in the
   local microphone panel.
2. Capture 24,000 samples while speaking the selected utterance. Check
   the verified WAV. For C1, play the captured PCM on the same node.
   For C2, run Codec 2 on that recording and play the decoded PCM.
   Record what you heard at the physical speaker on the playback job.
3. Choose **Use saved operations in the procedure case**. For existing
   operations, use the case's capture, codec and playback ID fields.
   Each utterance and repetition needs its own capture and playback
   records. Preview the intended roles and cases before running the
   assessment. Save the original WAV and the C2 encoded and decoded
   artifacts from the result.

The existing CLI accepts the operation links as `local_voice_evidence`
on the `integration-matrix` request.
Expect 48,000 PCM bytes and, for C2, 150 verified mode-3200 frames
totaling 1,200 encoded bytes. An audible playback with a verified
non-silent capture passes its case. A recorded inaudible result fails
the listening check. Near silence or missing listening evidence leaves
the case inconclusive. Complete digital evidence is retained in either
case. After saving the evidence, delete the test artifacts through the
node's file controls.

Inspect each saved case to see its phase measurements, time basis and
artifact inventory. Use **Load saved audio phases and trace receipts**
to select the phase for the external sample-rate measurement. Enter the
measured rate, acquisition interval, instrument and approval references,
and attach the original trace under its approved retention scope. The
host associates the trace with that saved phase and verifies its hash.
The ordinary case ZIP contains the receipt. **Export case ZIP with
private traces** includes the verified raw trace and requires the
separate export selection. Retain recordings and instrument files
privately as specified in the bench approval.

## Fixed reference

VOICE-01 C3 runs a saved three-second PCM reference on one selected node.
The runner verifies its staged upload, Codec 2 encode/decode, readback and
playback command completion. The expected sizes are 48,000 PCM bytes and
1,200 encoded bytes. The saved case links the codec and playback records.
It reports physical listening separately.

Choose VOICE-01 C3 and select a node and reference under **Experiments**.
A quick check needs one compatible node and one saved 24,000-sample clip.
Expect a source, encoded and decoded manifest, a playback command result
and confirmed cleanup. In the saved case, record the physical listening
observation against that playback. The node's existing saved files are
preserved.

## Negative controls and recovery

In **Experiments**, select **VOICE-01**, **C4** and one connected role.
The node needs one free file slot and room for a 48,000-byte capture.
Each case sends the advertised capture limit plus one, a committed
non-PCM file, uncommitted/failed PCM, an incorrect chunk CRC and offset,
and an incorrect final SHA-256. Expect explicit rejection before
playback and an unchanged upload cursor after the rejected chunks.

The runner then cancels a capture after the node acknowledges it. The
result keeps the original cancellation, terminal reply, cleanup time,
verified 160-sample recovery WAV and following playback. Only the test
artifacts are retired. Compare the initial and final inventories and
the node's idle state. The fixture exercises all controls on one node.
Bench qualification still requires the full repetitions, measured
sample rate, and human listening observations.
