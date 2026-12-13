"""Render the C5 wiring references from the selected electrical JSON profile."""

import argparse
import hashlib
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "hardware/boards/heltec_wifi_lora32_v43_homar_c5.json"
DESTINATION = ROOT / "hardware/reference"


def outputs():
    board = json.loads(PROFILE.read_bytes())
    mic, amp = board["microphone"], board["amplifier"]
    mp, ap = mic["gpio"], amp["gpio"]
    nodes = {
        "ESP": "Heltec V4.3 R2 / Homar C5 carrier; assembly unverified",
        "USB": "Native USB host / VBUS; USB-only playback; no battery",
        "MIC": f"INMP441: 3V3/GND; LR=GND; SCK={mp['sck']} WS={mp['ws']} SD={mp['sd']}",
        "AMP": (
            f"MAX98357A: VUSB/GND; GAIN=GND ({amp['hardware_gain_db']} dB); "
            f"BCLK={ap['bclk']} LRC={ap['lrc']} DIN={ap['din']}; "
            f"SD={ap['sd_mode']} active high / external {amp['sd_mode_pulldown_ohms']} ohm pulldown"
        ),
        "SPK": "8-ohm speaker: OUT+ / OUT-; neither terminal connects to ground",
        "PTT": f"PTT: GPIO{board['ptt']['gpio']} to GND; active LOW / pull-up; opt-in",
        "RADIO": "SX1262 / KCT8103L: SPI 8/9/10/11, RST12 BUSY13 DIO1=14; RF 7/2/5 reserved",
        "OLED": "Onboard OLED: SDA17 SCL18 RST21; Vext GPIO36 LOW enables; opt-in",
        "SYNC": "Pulse/capture/marker pins UNASSIGNED: require Homar review and instrumentation",
    }
    links = [("USB", "ESP"), ("ESP", "MIC"), ("MIC", "ESP"), ("ESP", "AMP"),
             ("AMP", "SPK"), ("PTT", "ESP"), ("ESP", "RADIO"), ("ESP", "OLED")]
    mermaid = "flowchart TB\n"
    mermaid += "".join(f'    {key}["{value}"]\n' for key, value in nodes.items())
    mermaid += "".join(f"    {left} --> {right}\n" for left, right in links)
    fingerprint = hashlib.sha256(PROFILE.read_bytes()).hexdigest()
    rows = []
    for ordinal, (key, value) in enumerate(nodes.items()):
        y = 148 + ordinal * 80
        fill = "#f2f5f9" if ordinal % 2 == 0 else "white"
        rows.append(f'<rect x="32" y="{y}" width="1536" height="80" fill="{fill}"/>')
        rows.append(f'<text x="50" y="{y + 35}" class="key">{key}</text>')
        # Break text at semicolon boundaries rather than silently clipping a net.
        parts = value.split("; ")
        lines, line = [], ""
        for part in parts:
            if line and len(line) + len(part) > 100:
                lines.append(line)
                line = ""
            line += ("; " if line else "") + part
        lines.append(line)
        for index, line in enumerate(lines):
            rows.append(f'<text x="170" y="{y + 30 + 24 * index}">{html.escape(line)}</text>')
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1600" height="1000" viewBox="0 0 1600 1000">'
        '<style>text{font:20px Helvetica,Arial,sans-serif;fill:#192331}'
        '.key{font-weight:bold}.title{font-size:32px;font-weight:bold}.hash{font-size:16px}</style>'
        '<rect width="1600" height="1000" fill="white"/>'
        '<text x="32" y="50" class="title">Homar C5 electrical wiring reference</text>'
        '<text x="32" y="88">CAD reference only. Preserve the separate V4.2 wiring and firmware profile.</text>'
        '<text x="32" y="118">Never drive SD high with amplifier VBUS unpowered; USB sensing is not a rail measurement.</text>'
        + "".join(rows)
        + f'<text x="32" y="926" class="hash">Profile SHA-256: {fingerprint}</text>'
        '<text x="32" y="960">Source: hardware/boards/heltec_wifi_lora32_v43_homar_c5.json; GNSS disconnected.</text>'
        '</svg>\n'
    )
    return {DESTINATION / "homar-c5-wiring.mmd": mermaid,
            DESTINATION / "homar-c5-wiring.svg": svg}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    for path, content in outputs().items():
        if args.check:
            if not path.exists() or path.read_text() != content:
                raise SystemExit(f"Stale wiring reference: {path.relative_to(ROOT)}")
        else:
            path.write_text(content)


if __name__ == "__main__":
    main()
