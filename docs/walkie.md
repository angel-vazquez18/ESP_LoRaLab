# Standalone walkie-talkie mode (`walkie_v1`)

Paired nodes can talk to each other directly, with or without the testbed.
While the testbed has work on a node, walkie steps back. It is an optional image
feature (`CONFIG_LORALAB_WALKIE`, which needs PTT, capture, playback and Codec 2).
It is not a CDR procedure and carries no qualification.

## Using it

1. Connect both nodes in the dashboard. Open **Voice workspace → Walkie-talkie
   mode** and choose **Pair A and B**, or run `lora-testbed walkie-pair`.
   The host gives both nodes one fresh random 128-bit key and a random pair ID.
2. Hold the push-to-talk button and speak, for up to 3 s, then release. Recording
   starts after the microphone's 0.6 s warm-up, so start speaking just after
   pressing. The other node plays the message once it has every fragment.
3. For operation away from the computer, power down before changing the USB supply. Power the node and amplifier from USB-C and keep the battery disconnected.
   Playback off the computer needs a `CONFIG_LORALAB_C5_USB_POWER_ONLY` image.
   The default C5 image refuses playback without a USB host, because the host link
   stands in for amplifier VBUS. That option is valid only while the battery stays
   disconnected, since GPIO48 high without VBUS backfeeds the amplifier.
   The OLED shows the walkie state, sent and heard counts, and the last RSSI and SNR.

Pressing while the node is playing cuts playback and starts recording. Talk is
half-duplex. A node that is recording or sending does not receive.
`lora-testbed walkie-clear` (or **Unpair both**) erases the key from NVS.

## Coexistence with the testbed

Walkie owns the radio and audio only when the node is otherwise idle. It pauses
when any of the following is true:

- an operation is active, such as capture, playback, codec or diagnostic work;
- an RF run is active, or session keys are loaded;
- a clock capture or memory observation is active;
- a host command other than hello, claim, keepalive, release, status reads or
  walkie commands arrived in the last 10 s.

Pausing is synchronous. Walkie stops its audio and radio work, restores the
radio settings the host last applied (or marks the radio unconfigured), and
frees its 50 KB of clip buffers before the host command is validated. So
measurements see the same radio and memory state as before. Polling health or
`walkie.status` does not pause walkie. A button press while paused does nothing.

## Radio and frame format

The channel is fixed at 917.0 MHz, SF7, 250 kHz, CR 4/5, 14 dBm, preamble 8, CRC
on. This is separate from the 915 MHz experiment default. A 3 s clip is 1,200
Codec 2 bytes in eight frames (seven 216-byte, one 136-byte). That is about 1.3 s of calculated airtime, or about 1.7 s with the 50 ms guards.

Each frame has a 40-byte header, a 1–160-byte Codec 2 body and a 16-byte GCM tag:

| Bytes | Field |
| --- | --- |
| 0–3 | `LWK1` |
| 4–7 | type 1, fragment index, fragment count, zero |
| 8–19 | nonce: sender ID (last 8 hex digits of the device ID), NVS boot count, frame counter |
| 20–29 | message ID, encoded bytes, sample count, body bytes |
| 30–37 | pair ID |

The whole header is GCM additional data. The boot count is committed to NVS
before startup, and the counter never wraps, so the nonce never repeats for a key.
Receivers ignore other pair IDs. They reject malformed or unauthenticated frames,
and frames whose (boot, counter) is not newer than the last accepted one from that
sender. The replay state is RAM-only, so a receiver reset re-admits old frames once.
Incomplete messages are dropped after 5 s.

## Keys

The key is stored as a plain blob in the separate NVS namespace `walkie`. Flash
encryption is off on these boards, so anyone with physical access can read it.
This is a pairing secret for a demo radio link, distinct from the RAM-only
experiment session keys. The host generates it with `secrets`, sends it once over
the trusted USB control link, and wipes its mutable copy. The `walkie_key_hex`
field is a secret field: recorders see `null`, exports reject it, and the API
never returns it. Re-pairing replaces the key on both nodes.

## Host interfaces

- `GET /api/walkie` refreshes each node's `walkie.status` unless the bench is
  busy. It logs each new sent or heard message (direction, length, frames, bytes,
  span, transmit busy time, RSSI and SNR) to `walkie_log_v1`, and returns the
  last 50 entries.
- `POST /api/walkie/pair` and `POST /api/walkie/clear` take `{"roles":"AB"|"A"|"B"}`.
- CLI: `walkie-status`, `walkie-pair` and `walkie-clear --roles AB`.

Health carries a compact marker:
`resource_limits.walkie = {profile, schema_sha256, state, pair_id}`. The
`walkie.status` read returns the counters and last message, which keeps health
within its record limit. Messages sent while USB is unplugged appear in the
counters and as the last message, not as separate log rows.

## Checks

```sh
uv run --project testbed pytest testbed/tests/test_walkie_native.py testbed/tests/test_walkie_host.py -q
```

Native checks run the real control core, radio driver, Codec 2 and GCM between
two nodes. They cover:

- a press, send and play exchange with USB unlinked;
- frame layout, and the key never appearing on air;
- replay, tampering and foreign-key rejection;
- pausing for host work, radio restore and the hold timer;
- the key persisting across restart and erasure on clear;
- the missing-capability path.

Host checks cover pairing two nodes, scanning every saved file for the key,
re-pairing, clearing, firmware without walkie, and CLI routing. The fixtures do
not measure range, audio quality or button wiring.
