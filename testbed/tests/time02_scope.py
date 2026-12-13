"""TIME-02 is descoped; its dormant code stays verified with the scope gate lifted."""

import pytest

from lora_testbed import catalog


@pytest.fixture(autouse=True)
def restore_time02_scope(monkeypatch):
    monkeypatch.setattr(catalog, "DESCOPED", {})
