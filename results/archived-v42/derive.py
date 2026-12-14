"""Rebuild shareable tables from retained V4.2 physical evidence in this checkout."""
import csv
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
HIL = ROOT / 'local/hil'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_table(name, rows):
    with (OUT / name).open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def checked_archive(path, expected):
    assert digest(path.read_bytes()) == expected
    with ZipFile(path) as archive:
        names = archive.namelist()
        assert len(set(names)) == len(names)
        manifest = json.loads(archive.read('sha256.json'))
        assert set(manifest) == set(names) - {'sha256.json'}
        for name, checksum in manifest.items():
            assert digest(archive.read(name)) == checksum


def protected_data():
    folder = HIL / 'v42-managed-repeat-20261211.BxS8Qp'
    report = json.loads((folder / 'independent-readback.json').read_text())
    rows = []
    for case in report['cases']:
        path = next(folder.glob(f"case-*-{case['run_id']}.zip"))
        checked_archive(path, case['sha256'])
        with ZipFile(path) as archive:
            src, rx = (archive.read(f"{case['run_id']}.{kind}.bin") for kind in ('source','recovered'))
        assert len(src) == 64 and src == rx and digest(src) == case['payload_sha256']
        rows.append({k: case[k] for k in ('run_id','direction','frame_bytes','source_recovered_equal','receiver_rssi_dbm','receiver_snr_db','command_to_done_us','sha256')})
    assert len(rows) == 4
    write_table('protected-rf.csv', rows)


def crypto():
    source = ROOT / 'local/sync-20261209/execution-readiness/final-node-integration/historical-sec04-physical-timing.csv'
    with source.open() as stream:
        rows = list(csv.DictReader(stream))
    for path, checksum in {(r['source_artifact'], r['source_sha256']) for r in rows}:
        assert digest((ROOT/path).read_bytes()) == checksum
    assert len(rows) == 96 and sum(int(r['timed_samples']) for r in rows) == 96_000
    write_table('sec04-physical-timing.csv',rows)


def voice():
    folder = HIL / 'v42-voice-attended-20261212-final/VOICE-AB'
    report = json.loads((folder / 'independent-readback.json').read_text())
    original = {item['kind']:item for item in report['payload_integrity']['final_and_partial_artifact_sets'] if item['set']=='final'}
    for name, filename in {'source':'source.pcm','encoded':'encoded.codec2','recovered':'recovered.codec2','decoded':'decoded.pcm','radio':'radio.zip'}.items():
        data=(folder / filename).read_bytes()
        assert len(data)==original[name]['bytes'] and digest(data)==original[name]['sha256']
    checked_archive(folder/'radio.zip',original['radio']['sha256'])
    assert (folder/'encoded.codec2').read_bytes()==(folder/'recovered.codec2').read_bytes()
    outcome=report['execution_outcome']
    row={k:outcome[k] for k in ('direction','sample_count','verified_delivered_bytes','data_originals','data_attempts','data_retries','host_radio_transaction_ns','sender_first_tx_to_last_done_us','modeled_airtime_us','protected_delivery_verified','playback_completed','intelligible','cross_node_one_way_latency_valid')}
    row['radio_export_sha256']=original['radio']['sha256']
    write_table('voice-transfer.csv',[row])


if __name__ == '__main__':
    protected_data()
    crypto()
    voice()
