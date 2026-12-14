from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from live.photon import Photon, morning_report


@pytest.mark.parametrize(("answer", "parent", "when", "decision"), [
    ("YES 12AB", None, "12:01", True), ("NO 12AB", None, "12:01", False),
    ("YES", "prompt", "12:01", True), ("YES", "other", "12:01", None),
    ("YES 12AB", None, "11:59", None), ("YES other", "prompt", "12:01", None),
])
def test_reply_belongs_to_current_request(answer, parent, when, decision):
    client = Photon.__new__(Photon)
    sent = {"id": "prompt", "createdAt": "2026-01-01T12:00:00Z"}
    client.incoming = lambda: [{"content": {"type": "text", "text": answer}, "parentMessageId": parent,
                                "createdAt": f"2026-01-01T{when}:00Z"}]
    assert client.decision("12ab", sent) is decision


def test_photon_filters_sender_and_direct_space(monkeypatch):
    client = Photon.__new__(Photon)
    client.url, client.headers = "https://example.invalid", {}
    client.phone, client.space, client.sender = "+15555550101", "s", "agent"
    valid = {"space": {"id": "s", "kind": "direct", "platform": "sms", "participantIds": ["agent", "peer"]},
             "sentBy": {"id": "peer", "handle": client.phone}}
    response = Mock()
    response.json.return_value = {"items": [valid, {**valid, "space": {**valid["space"], "kind": "group"}},
                                           {**valid, "sentBy": {"id": "other", "handle": "+15555550102"}}]}
    monkeypatch.setattr("live.photon.requests.get", lambda *a, **kw: response)
    assert list(client.incoming()) == [valid]


def test_morning_report_counts_ungraded_and_repeated_variants():
    variant = SimpleNamespace(id="a")
    runs = [SimpleNamespace(variant=variant, result=r) for r in [SimpleNamespace(passed=True), None]]
    text = morning_report(runs, [SimpleNamespace(lesson=SimpleNamespace(id="rule1"), kept=True)])
    assert "1 variants, 2 attempts, 1/1 graded runs passed" in text
    assert "Kept: rule1" in text
