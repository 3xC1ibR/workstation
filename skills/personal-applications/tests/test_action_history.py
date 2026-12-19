import json
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from action_client import prepare
from action_history import Attempt, read
from application_usage import summary


def test_retries(tmp_path):
    headers = {"X-Request-Id": str(uuid.uuid4()), "X-Action-Source": "home"}

    def execute(_):
        attempt = Attempt(tmp_path, headers, {"message": "private"}, "send", "target")
        if not attempt.previous:
            attempt.finish(202, outcome="accepted")
            return 1
        return 0

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(execute, range(12))) == 1
    page = read(tmp_path, "after=0")
    assert len(page["events"]) == 1 and "private" not in json.dumps(page)
    assert not read(tmp_path, "after=1")["events"]
    assert (
        Attempt(tmp_path, headers, {}, "send", "target").previous["outcome"]
        == "conflict"
    )
    assert summary(tmp_path, 0)["activeDays"] == 1
    assert summary(tmp_path, 0)["completed"] == 0
    assert summary(tmp_path, 0)["outcomes"] == {"accepted": 1}


def test_inputs():
    spec = {"path": "items/{id}", "fields": {"id": "id", "enabled": "bool"}}
    assert prepare(spec, dict(id="item", enabled=True), None) == (
        "items/item",
        {"enabled": True},
    )
    for values in [
        dict(id="..", enabled=True),
        dict(id="item", enabled=1),
        {},
        dict(id="item", enabled=False, extra=True),
    ]:
        with pytest.raises(ValueError):
            prepare(spec, values, None)
