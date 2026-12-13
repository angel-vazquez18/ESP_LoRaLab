"""Pair the two nodes for standalone walkie mode and log the walkie traffic they report."""

import json
import secrets

from . import walkie_contract_v2
from .session_keys import require_public_metadata
from .storage import utc_now

LOG_LIMIT = 50


class WalkieService:
    def __init__(self, store, nodes, busy):
        self.store, self.nodes, self.busy = store, nodes, busy
        self.reports = {}
        self.pairing = None
        store.db.execute(
            "CREATE TABLE IF NOT EXISTS walkie_log_v1 (id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "observed_at TEXT NOT NULL, document TEXT NOT NULL)"
        )
        store.db.commit()

    def _require_idle(self):
        if self.busy():
            raise RuntimeError("Finish the active bench work before changing walkie pairing")

    def _walkie_nodes(self, roles):
        selected = {}
        for role in roles:
            node = self.nodes[role]
            support = node.walkie_availability()
            if not support["commands"]:
                raise ValueError(f"Node {role}: {support['blocked'][walkie_contract_v2.PAIR]}")
            selected[role] = node
        return selected

    async def pair(self):
        """Give both nodes one fresh random key; the host keeps no copy."""
        self._require_idle()
        selected = self._walkie_nodes("AB")
        if selected["A"].identity.device_id == selected["B"].identity.device_id:
            raise ValueError("Walkie pairing needs two distinct nodes")
        key = bytearray(secrets.token_bytes(16))
        pair_id = secrets.token_hex(8)
        results = {}
        try:
            for role, node in selected.items():
                reply = await node.request(
                    walkie_contract_v2.PAIR, {"walkie_key_hex": key.hex(), "pair_id": pair_id}
                )
                results[role] = walkie_contract_v2.Paired.model_validate(reply).model_dump()
                await node.request("status.get")
        finally:
            for i in range(len(key)):
                key[i] = 0
        self.pairing = {
            "pair_id": pair_id,
            "paired_at": utc_now(),
            "devices": {role: node.identity.device_id for role, node in selected.items()},
            "nodes": results,
        }
        require_public_metadata(self.pairing)
        return self.pairing

    async def clear(self, roles="AB"):
        self._require_idle()
        results = {}
        for role, node in self._walkie_nodes(roles).items():
            reply = await node.request(walkie_contract_v2.CLEAR)
            results[role] = walkie_contract_v2.Paired.model_validate(reply).model_dump()
            await node.request("status.get")
        return {"nodes": results}

    def _record(self, role, node, report):
        last = report.last
        if last is None:
            return
        previous = (self.reports.get(role) or {}).get("last")
        if previous == last.model_dump():
            return
        row = {
            "role": role,
            "device_id": node.identity.device_id,
            "boot_id": node.identity.boot_id,
            "pair_id": report.pair_id,
            **last.model_dump(),
            "hardware_qualified": False,
        }
        require_public_metadata(row)
        self.store.db.execute(
            "INSERT INTO walkie_log_v1 (observed_at, document) VALUES (?, ?)",
            (utc_now(), json.dumps(row)),
        )
        self.store.db.commit()

    async def refresh(self):
        """Read each paired-capable node's counters; skipped while bench work runs."""
        if self.busy():
            return False
        for role, node in self.nodes.items():
            if not node.walkie_availability()["commands"]:
                self.reports.pop(role, None)
                continue
            try:
                reply = await node.request(walkie_contract_v2.STATUS)
            except ValueError:
                continue
            report = walkie_contract_v2.Report.model_validate(reply)
            self._record(role, node, report)
            self.reports[role] = {
                **report.model_dump(),
                "device_id": node.identity.device_id,
                "boot_id": node.identity.boot_id,
                "observed_at": utc_now(),
            }
        return True

    def log(self, limit=LOG_LIMIT):
        rows = self.store.db.execute(
            "SELECT observed_at, document FROM walkie_log_v1 ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [{"observed_at": at, **json.loads(document)} for at, document in rows]

    def snapshot(self, refreshed=None):
        nodes = {}
        for role, node in self.nodes.items():
            support = node.walkie_availability()
            nodes[role] = {
                "available": bool(support["commands"]),
                "blocked": support["blocked"].get(walkie_contract_v2.PAIR),
                "marker": support["marker"],
                "report": self.reports.get(role) if support["commands"] else None,
            }
        pair_ids = {
            (value["marker"] or {}).get("pair_id") for value in nodes.values() if value["available"]
        }
        return {
            "profile": walkie_contract_v2.PROFILE,
            "policy": walkie_contract_v2.POLICY,
            "refreshed": refreshed,
            "paired_together": len(pair_ids) == 1 and None not in pair_ids
            and all(value["available"] for value in nodes.values()),
            "nodes": nodes,
            "last_pairing": self.pairing,
            "log": self.log(),
            "hardware_qualified": False,
        }
