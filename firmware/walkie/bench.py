"""Provision or test the two physical C5 carriers. No radio payload is relayed by USB."""
import argparse
import array
import contextlib
import datetime
import hashlib
import json
import math
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
import wave
import zlib

import serial
from serial.tools import list_ports

NODES = {"A": "8CFD49B5B78C", "B": "441BF66F99E4"}
ROOT = Path(__file__).resolve().parent
SOURCE = ROOT.parent.parent / "local-node-lora-test-homar/input/source.wav"
LOG = None
START = time.monotonic()


def log(text):
    line = f"{time.monotonic()-START:8.3f} {text}"
    print(line, flush=True)
    if LOG:
        print(line, file=LOG, flush=True)


def require(value, message):
    if not value:
        raise RuntimeError(message)


def count(line, name):
    field = re.search(rf"(?:^| ){name}=(\d+)(?: |$)", line)
    require(field, f"Missing numeric field {name}")
    return int(field[1])


def wav(path, data):
    require(len(data) == 48000, "Unexpected PCM length")
    with wave.open(str(path), "wb") as f:
        f.setparams((1, 2, 8000, 24000, "NONE", "PCM"))
        f.writeframes(data)


def speech(path):
    with wave.open(str(path), "rb") as f:
        require(f.getparams()[:4] == (1, 2, 8000, 24000), "Need 3 s, 8 kHz PCM16 mono")
        a = array.array("h", f.readframes(24000))
    scale = 18000 / max(1, max(map(abs, a)))
    return array.array("h", (round(x*scale) for x in a)).tobytes()


def tones():
    a = array.array("h", [0]*24000)
    for n in range(19200):
        k, i = divmod(n, 3200)
        amplitude = 12000 * min(1.0, i/80, (3199-i)/80)
        a[1280+n] = round(amplitude * math.sin(2*math.pi*(750 if k%2 == 0 else 1250)*i/8000))
    return a.tobytes()


class Node:
    def __init__(self, role, ports, stack):
        self.role = role
        matches = [p for p in ports if (p.vid, p.pid) == (0x303a, 0x1001)
                   and (p.serial_number or "").replace(":", "").upper() == NODES[role]]
        require(len(matches) == 1, f"Missing or ambiguous Heltec {role}")
        self.s = serial.Serial(port=None, baudrate=115200, timeout=.25, write_timeout=2)
        self.s.dtr = self.s.rts = False
        self.s.port = matches[0].device
        self.s.open()
        stack.callback(self.s.close)
        time.sleep(.15)
        self.s.reset_input_buffer()
        log(f"{role} {self.s.port} {NODES[role]}")
        self.s.write(b"\n")
        self.status()

    def send(self, cmd):
        self.s.write(cmd.encode("ascii")+b"\n")

    def expect(self, prefix, timeout=5):
        deadline = time.monotonic()+timeout
        pending = b""
        while time.monotonic() < deadline:
            pending += self.s.readline(512)
            if not pending.endswith(b"\n"):
                require(len(pending) < 1024, "Unexpected serial output")
                continue
            line = pending.decode("ascii", errors="replace").strip()
            pending = b""
            if not line:
                continue
            log(f"{self.role} {line}")
            if line.startswith(prefix):
                return line
            require(not line.startswith(("UNAVAILABLE","INVALID","NO CLIP","SOUND ERROR",
                                         "PTT NOT READY", "Guru Meditation")) and "FAIL" not in line,
                    f"{self.role} unexpected response")
        raise TimeoutError(f"{self.role} waiting for {prefix}")

    def status(self):
        self.send("STATUS")
        info = self.expect("LINK STATUS")
        node = self.expect(f"NODE C5 role={self.role} ")
        require("ok=1" in node and "radio=1" in info, "Node failed initialization")
        return info, node

    def check_output(self, done="PLAY OK samples=24000"):
        edges = self.expect("DIN gpio=47 ")
        require(count(edges, "expected") > 0 and count(edges, "expected") == count(edges, "observed")
                and count(edges, "match") == 1 and "SD48 on=1 off=0 sd_ok=1" in edges,
                f"{self.role} speaker pin activity or shutdown control failed")
        self.expect(done)

    def replay(self):
        before, node = self.status()
        self.send("REPLAY")
        self.expect("PLAY START")
        self.check_output()
        after, played = self.status()
        require(count(played, "played") == count(node, "played") + 1 and
                count(after, "rx") == count(before, "rx"), "Replay count or RX count incorrect")
        log(f"REPLAY PASS {self.role} retained clip, digital speaker output only")

    def load(self, data):
        self.send(f"LOAD {zlib.crc32(data):08x}")
        self.expect("LOAD READY")
        for n in range(0,len(data),240):
            self.s.write(data[n:n+240])
            require(self.s.read(1) == b"+", f"Stimulus upload stopped at {n}")
        self.expect("LOAD OK")

    def get(self, key, path):
        self.send(f"GET {key}")
        header = self.expect("DATA 48000 ")
        self.s.timeout = 4
        try:
            data = bytearray()
            for _ in range(200):
                block = self.s.read(240)
                require(len(block)==240, f"Truncated USB transfer after {len(data)} bytes")
                data.extend(block)
                self.s.write(b"+")
        finally:
            self.s.timeout = .25
        require(len(data) == 48000 and zlib.crc32(data) == int(header.split()[2],16),
                f"{self.role} corrupt readback of {key}, {len(data)} bytes")
        self.expect("DATA END")
        wav(path, data)
        log(f"{self.role} {key} sha256={hashlib.sha256(data).hexdigest()}")


def pair(a, b, mismatch=False):
    # New session and two independent volatile keys for every pairing.
    session = secrets.token_bytes(8)
    first, second = secrets.token_bytes(16), secrets.token_bytes(16)
    for node, tx_a in ((b, secrets.token_bytes(16) if mismatch else first), (a, first)):
        node.send("PAIR " + (session + tx_a + second).hex())
        node.expect("PAIR OK")
    time.sleep(.12)


def unattended(args, path):
    """Close both host ports after triggering the sender, before encoding finishes."""
    stimulus = speech(args.source)
    with contextlib.ExitStack() as stack:
        ports = list_ports.comports()
        a, b = [Node(role, ports, stack) for role in ("A", "B")]
        pair(a, b)
    for source, destination in (("A","B"),("B","A")):
        if args.direction not in (source, "both"):
            continue
        directory = path/(source+"-to-"+destination)
        directory.mkdir()
        wav(directory/"reference.wav", stimulus)
        with contextlib.ExitStack() as stack:
            ports = list_ports.comports()
            tx, rx = [Node(role, ports, stack) for role in (source, destination)]
            sent, _ = tx.status()
            received, plays = rx.status()
            rx.s.close()
            tx.load(stimulus)
            tx.send("REFERENCE")
            tx.expect("PTT TEST gpio=39 idle=1 edges=1 OK")
            tx.expect("SOURCE USB REFERENCE")
        require(not tx.s.is_open and not rx.s.is_open, "Ports still open")
        log(f"{source} -> {destination} both ports closed during encoding, radio and playback")
        time.sleep(10)
        with contextlib.ExitStack() as stack:
            ports = list_ports.comports()
            tx, rx = [Node(role, ports, stack) for role in (source, destination)]
            new_sent, _ = tx.status()
            new_received, new_plays = rx.status()
            require(count(new_sent, "tx") == count(sent,"tx")+1 and
                    count(new_received, "rx") == count(received,"rx")+1 and
                    count(new_plays, "played") == count(plays,"played")+1,
                    "Expected exactly one radio transaction and digital playback")
            rx.get("DECODED", directory/"decoded.wav")
            from analyze import compare, features, read_clip
            ref = read_clip(directory/"reference.wav")[0]
            data = read_clip(directory/"decoded.wav")[0]
            score = compare(features(ref), features(data), -20, 20)
            require(score["score"] >= .55 and score["band_r"] >= .45 and
                    not score["search_boundary"], "Decoded speech does not track the source")
            log(f"UNATTENDED PASS {source} -> {destination} decoded tracking {score['score']}"
                " USB powered, reference audio, acoustic output unverified")


def analyze_capture(directory):
    from analyze import analyze, read_clip
    tracks = {key: read_clip(directory / f"{key}.wav") for key in ("reference", "capture")}
    result = analyze({key: item[0] for key, item in tracks.items()})
    result["pcm_sha256"] = {key: item[1] for key, item in tracks.items()}
    (directory/"analysis.json").write_text(json.dumps(result, indent=2, allow_nan=False)+"\n")
    pair = result["pairs"]["reference_to_capture"]
    passed = pair["assessment"] == "strong tracking" and not pair["search_boundary"]
    if "tone_pattern" in result:
        hits = result["tone_pattern"]["capture"]["dominant_by_3db"]
        log(f"MIC TONES {hits}/6")
        passed = passed and hits == 6
    log(f"MIC {'TRACKING' if passed else 'UNVERIFIED'} {pair['assessment']} "
        f"peak={result['levels']['capture']['peak']} score={pair['score']}")
    return passed


def self_test(node, directory):
    directory.mkdir()
    wav(directory/"reference.wav", tones())
    node.send("SELF")
    node.expect("MIC START")
    node.check_output("MONITOR OK")
    node.get("MONITOR", directory/"capture.wav")
    return analyze_capture(directory)


def test(tx, rx, args, directory):
    directory.mkdir()
    generated = args.mode == "radio-tone"
    stimulus = tones() if args.tone or generated else speech(args.source)
    wav(directory/"reference.wav", stimulus)
    retry = args.mode == "retry"
    reference = generated or args.mode in ("reference", "retry")
    local = args.mode == "local"
    if generated:
        log("On-board generated transmitter tone. No USB stimulus or microphone source.")
        tx.send("SEND TONE")
        tx.expect("SOURCE GENERATED TONE")
    elif reference:
        log("USB reference on sender only. No live microphone capture in this test.")
        tx.load(stimulus)
        if retry:
            prior, node_before = rx.status()
            rx.send("DROP FINAL ACK")
            rx.expect("DROP OK")
        tx.send("REFERENCE")
        tx.expect("PTT TEST gpio=39 idle=1 edges=1 OK")
        tx.expect("SOURCE USB REFERENCE")
    else:
        if not args.tone:
            rx.load(stimulus)
        tx.send("MONITOR" if local else "PTT")
        if not local:
            tx.expect("PTT TEST gpio=39 idle=1 edges=1 OK main_loop=1")
        tx.expect("MIC START")
        rx.send("TONE" if args.tone else "STIMULUS")
    if not reference:
        rx.check_output("STIMULUS OK")
    if local:
        tx.expect("MONITOR OK")
        tx.get("MONITOR", directory/"capture.wav")
        return analyze_capture(directory)
    result = tx.expect(("CODEC ENCODE OK","INPUT CONSTANT"), 10)
    if result.startswith("INPUT CONSTANT"):
        tx.get("CAPTURE", directory/"capture.wav")
        analyze_capture(directory)
        log(f"LIVE FAIL {tx.role} constant input, no transmission")
        return False
    outgoing = tx.expect("LINK TX OK", 16)
    if retry:
        dropped = rx.expect("LINK TEST FINAL ACK SKIPPED ")
        require(count(dropped, "msg") == count(outgoing, "msg"), "Unexpected dropped ACK")
    incoming = rx.expect("LINK RX OK", 5)
    rx.expect("CODEC DECODE OK")
    rx.expect("PLAY START")
    # Avoid starting the return recording a full decode interval before playback.
    tx.send("MONITOR")
    tx.expect("MIC START")
    require(count(outgoing, "msg") == count(incoming, "msg") and
            count(outgoing, "acks") == count(incoming, "authenticated") == 8 and
            count(outgoing, "bytes") == count(incoming, "bytes") == 1200,
            "Inconsistent message ID, ACKs, authentication or length")
    require(outgoing.split("sha256=")[1] == incoming.split("sha256=")[1] and
            re.search(r"sha256=[a-f0-9]{64}$", incoming), "Encoded bytes differ")
    tx.expect("MONITOR OK")
    rx.check_output()
    if retry:
        current, node_after = rx.status()
        require(count(outgoing, "attempts") == 9 and
                count(current, "duplicates") == count(prior, "duplicates") + 1 and
                count(current, "rx") == count(prior, "rx") + 1 and
                count(node_after, "played") == count(node_before, "played") + 1,
                "Expected one exact retry, one delivery and one playback")
        log("RETRY PASS skipped final ACK, one duplicate, one delivery, one playback")
    if not reference:
        tx.get("CAPTURE", directory/"capture.wav")
    rx.get("DECODED", directory/"decoded.wav")
    tx.get("MONITOR", directory/"return.wav")
    log("RF PASS authenticated eight fragments and matched encoded SHA-256")
    analysis = subprocess.check_output([sys.executable, str(ROOT/"analyze.py"), str(directory)], text=True)
    log(analysis)
    result = json.loads((directory/"analysis.json").read_text(encoding="utf-8"))
    if generated:
        require(result["tone_pattern"]["decoded"]["dominant_by_3db"] == 6 and
                result["pairs"]["reference_to_decoded"]["assessment"] == "strong tracking",
                "Receiver did not reproduce the expected tone sequence")
        log(f"GENERATED TONE PASS {tx.role} -> {rx.role} 6/6 coded bursts")
    acoustic = result["pairs"]["decoded_to_return"]
    if acoustic["assessment"] != "strong tracking" or acoustic["search_boundary"]:
        log("ACOUSTIC OUTPUT UNVERIFIED - return microphone did not establish playback")
        return reference  # Reference/retry check the RF and digital playback paths only.
    if not reference and any(pair["assessment"] != "strong tracking" or pair["search_boundary"]
                             for pair in result["pairs"].values()):
        log("LIVE UNVERIFIED - incomplete acoustic or codec tracking")
        return False
    log("ACOUSTIC TRACKING observed. Speech intelligibility still requires listening.")
    return True


def run_checks(args, path):
    """Keep an independent log per stage and continue after a failed live test."""
    stages = [
        ("button", "PTT electrical input and debounce"),
        ("diag", "I2S diagnostic capture"),
        ("bias", "microphone bias diagnostic capture"),
        ("demo", "LIVE microphone capture, RF and acoustic return"),
        ("reject", "wrong-key rejection"),
        ("retry", "USB reference RF retry and digital output"),
        ("replay", "retained clip digital replay"),
    ]
    failed = []
    for mode, label in stages:
        direction = args.direction
        if mode == "replay":
            # The preceding retry leaves its retained clip on the receiver.
            direction = {"A": "B", "B": "A", "both": "both"}[direction]
        cmd = [sys.executable, "-u", str(Path(__file__).resolve()), mode,
               "--output", str(path), "--direction", direction, "--source", str(args.source)]
        if args.tone:
            cmd.append("--tone")
        log(f"START {label}")
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace")
        log(result.stdout.rstrip())
        if result.returncode:
            failed.append(mode)
            log(f"FAILED {label} (exit {result.returncode})")
        else:
            log(f"COMPLETED {label}")
    log("FAILED STAGES " + (", ".join(failed) if failed else "none"))
    if failed:
        raise SystemExit(1)


def main():
    global LOG
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["status", "pads", "probe", "self", "radio-tone",
                                         "button", "pair", "local", "demo", "reference",
                                         "retry", "replay", "reject", "diag", "bias", "check", "unattended"])
    parser.add_argument("--direction", choices=["A", "B", "both"], default="both",
                        help="Sending node, or the playback node for replay")
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--tone", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT / "measurements")
    args = parser.parse_args()
    path = args.output / (datetime.datetime.now().strftime("%Y%m%d-%H%M%S")+"-"+args.mode)
    path.mkdir(parents=True)
    print(path.resolve(), flush=True)
    with contextlib.ExitStack() as stack:
        LOG = stack.enter_context((path/"events.log").open("w", encoding="utf-8"))
        if args.mode == "check":
            return run_checks(args, path)
        if args.mode == "unattended":
            return unattended(args, path)
        ports = list_ports.comports()
        if args.mode in ("pads", "self", "probe"):
            passed = True
            for role in ("A", "B"):
                if args.direction in (role, "both"):
                    node = Node(role, ports, stack)
                    if args.mode == "self":
                        if not self_test(node, path/role):
                            passed = False
                    elif args.mode == "probe":
                        log(f"Probe {role} microphone SD against board GND using DC volts. "
                            "The weak input bias changes every 5 s. Do not use ohms mode.")
                        node.send("PROBE SD")
                        for phase in ("DOWN", "UP", "DOWN"):
                            node.expect("PROBE SD weak="+phase, 8)
                        node.expect("PROBE END", 8)
                    else:
                        node.send("PADS")
                        node.expect("PADS END")
            if not passed:
                raise SystemExit(1)
            return
        if args.mode == "replay":
            # A new PAIR deliberately clears saved clips. Reuse the current session.
            for role in ("A", "B"):
                if args.direction in (role, "both"):
                    Node(role, ports, stack).replay()
            return
        a, b = [Node(role, ports, stack) for role in ("A","B")]
        if args.mode == "status":
            return
        if args.mode == "bias":
            for node in (a, b):
                node.send("BIAS")
            for node in (a, b):
                node.expect("BIAS END", 8)
            return
        if args.mode == "diag":
            for node in (a,b):
                node.send("DIAG")
            for node in (a,b):
                node.expect("DIAG END", 20)
            return
        if args.mode == "button":
            for node in (a,b):
                node.send("BUTTON")
                node.expect("PTT TEST gpio=39 idle=1 edges=1 OK")
            return
        if args.mode == "reject":
            prev, before = b.status()
            try:
                pair(a,b,True)
                a.load(speech(args.source))
                a.send("REFERENCE")
                a.expect("PTT TEST gpio=39 idle=1 edges=1 OK")
                require("acks=0 " in a.expect("LINK TX FAIL", 15), "Unexpected ACK")
                after, node_after = b.status()
                require(count(after,"bad_tags") > count(prev,"bad_tags") and
                        count(node_after,"played") == count(before,"played") and
                        count(after,"rx") == count(prev,"rx"), "No authenticated rejection evidence")
                log("REJECT PASS wrong key, no delivery or playback")
            finally:
                pair(a,b)
        elif args.mode in ("pair","demo","reference","retry","radio-tone"):
            pair(a,b)
        passed = True
        if args.mode in ("local","demo","reference","retry","radio-tone"):
            for tx, rx in ((a,b),(b,a)):
                if args.direction in (tx.role,"both"):
                    if test(tx, rx, args, path/(tx.role+"-to-"+rx.role)) is False:
                        passed = False
        for node in (a,b):
            node.status()
        if not passed:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
