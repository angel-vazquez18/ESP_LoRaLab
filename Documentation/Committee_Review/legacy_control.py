"""Audit the archived raw PCM run, a control separate from both voice builds.
Usage: python legacy_control.py path/to/ESP_LoRaLab
Requires Python 3.9+ and local Git history. Reads WAVs, writes no recordings.
"""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from statistics import mean, median, stdev
from subprocess import check_output
import sys
import wave

repo = Path(sys.argv[1]).resolve()
rev = "584d84dfdca97dc4370d397e87e19078cb7cde5a"
base = "local-node-lora-test-homar/20-lora-encryption-comparison-tests/20261123-run01/run/"
def get(suffix):
    return check_output(["git","-C",str(repo),"show",f"{rev}:{base}{suffix}"])

def pcm(filename):
    with wave.open(BytesIO(get(filename)),"rb") as src:
        if src.getparams()[:5] != (1,2,8000,24000,"NONE"):
            raise ValueError("Unexpected WAV format " + filename)
        frames=src.readframes(24000)
        if len(frames)!=48000:
            raise ValueError("Incomplete PCM " + filename)
        return frames

source=pcm("source.wav")
trials=[]
for i in range(1,21):
    mode="PLAIN" if i<=10 else "GCM"
    tx,rx=("COM6","COM7") if i%2 else ("COM7","COM6")
    path=f"trial-{i:02d}-{mode}-{tx}-to-{rx}/"
    meta=json.loads(get(path+"summary.json"))
    if [meta["trial"],meta["mode"],meta["tx_port"],meta["rx_port"]] != [i,mode,tx,rx]:
        raise ValueError("Unexpected trial assignments " + path)
    tx_data=pcm(path+"sender-before-radio.wav")
    rx_data=pcm(path+"received.wav")
    rec=meta["tx_done"]
    trials.append(dict(trial=i,mode=mode,direction=tx+"-to-"+rx,
                       exact=source==tx_data==rx_data,
                       tx_retries=rec["retries"],attempts=rec["attempts"],
                       metadata_attempts=rec["metadata_attempts"],
                       tx_us=rec["end_us"]-rec["start_us"]))

summary={}
for mode in ("PLAIN","GCM"):
    records=[t for t in trials if t["mode"]==mode]
    t=[r["tx_us"]/1e6 for r in records]
    summary[mode]=dict(n=len(t),exact=sum(r["exact"] for r in records),
                       tx_retries=sum(r["tx_retries"] for r in records),
                       metadata_attempts=sum(r["metadata_attempts"] for r in records),
                       mean_s=mean(t),median_s=median(t),sd_s=stdev(t),min_s=min(t),max_s=max(t))
print(json.dumps(dict(revision=rev,source_pcm_sha256=sha256(source).hexdigest(),
                     trials=trials,summary=summary),indent=2))
