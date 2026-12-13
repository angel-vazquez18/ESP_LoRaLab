"""Inspect archived PCM and bench logs without touching devices or writing audio.
Usage: python voice_evidence.py path/to/ESP_LoRaLab
Requires Python 3.9+ and git with the two named source revisions available.
"""
import hashlib
import io
import json
import math
import pathlib
import re
import struct
import subprocess
import sys
import wave

REPO = pathlib.Path(sys.argv[1]).resolve()
def git(*args):
    return subprocess.check_output(["git", "-C", str(REPO), *args])
H = "584d84dfdca97dc4370d397e87e19078cb7cde5a"
W = "a600077d87979234acb5bb8a134a098b1373bf21"
def get(rev, path):
    return git("show", rev + ":" + path)
def sha(data):
    return hashlib.sha256(data).hexdigest()

def inspect(rev, path):
    raw = get(rev, path)
    with wave.open(io.BytesIO(raw)) as src:
        if src.getparams()[:5] != (1, 2, 8000, 24000, "NONE"):
            raise ValueError("Unexpected WAV format at " + path)
        data = src.readframes(24000)
    x = struct.unpack("<24000h",data)
    mean = sum(x)/len(x)
    ac = math.sqrt(sum((v-mean)**2 for v in x) / len(x))
    db = 20*math.log10(ac/32768) if ac else None
    return {"path":path, "wav_sha256":sha(raw), "pcm_sha256":sha(data), "count":len(x),
            "mean":mean, "ac_rms":ac, "ac_dbfs":db,"minimum":min(x),"maximum":max(x),
            "distinct_levels":len(set(x)),"rail_count":sum(v in {-32768,32767} for v in x)}

out = {"testbed_sources":H, "standalone_sources":W}
archives = {}
for key, run in [("quiet", "052240-295463-quiet"), ("whisper", "052303-423897-whisper"),
                 ("normal", "052326-687370-normal")]:
    base = "local-node-homar/captures/20261102-"+run+"/recording"
    item = inspect(H,base+".wav")
    meta = json.loads(get(H,base+".json"))
    if abs(meta["ac_rms"]-item["ac_rms"]) > 0.001:
        raise ValueError("Mismatch to archived RMS at " + base)
    archives[key] = item
out["prototype_captures"] = archives
out["normal_minus_quiet_db"] = archives["normal"]["ac_dbfs"]-archives["quiet"]["ac_dbfs"]
out["standalone_unscaled_input"] = inspect(W,"local-node-lora-test-homar/input/source.wav")

bench = get(W,"firmware/walkie/BENCH_RESULTS.md").decode()
out["standalone_bench_record_sha256"] = sha(bench.encode())
out["generated_tone_checks"] = []
for tx,rx in [("A","B"),("B","A")]:
    sent = re.search(r"^"+tx+r" LINK TX OK msg=1 fragments=8 acks=8 attempts=8 bytes=1200 sha256=([0-9a-f]{64})$", bench,re.M)
    got = re.search(r"^"+rx+r" LINK RX OK msg=1 fragments=8 authenticated=8 bytes=1200 sha256=([0-9a-f]{64})$",bench,re.M)
    edges = re.search(r"^"+rx+r" DIN gpio=47 expected=(\d+) observed=(\d+)",bench,re.M)
    if not (sent and got and sent[1]==got[1] and edges and edges[1]==edges[2]):
        raise ValueError("Unexpected tone record")
    out["generated_tone_checks"].append({"tx":tx,"rx":rx,"reported_codec_sha256":sent[1],
                                        "reported_din_rises":int(edges[2])})
print(json.dumps(out,indent=2))
