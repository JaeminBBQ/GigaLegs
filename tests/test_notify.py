"""tools/notify.py: both agents can send, and nothing ever hits the network in tests."""

import importlib.util
import json
from pathlib import Path

import pytest

NOTIFY = Path(__file__).resolve().parents[1] / "tools" / "notify.py"


@pytest.fixture
def notify(monkeypatch):
    spec = importlib.util.spec_from_file_location("notify", NOTIFY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sent = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_urlopen(req, timeout):
        sent.append(json.loads(req.data))
        return _Resp()

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod, "webhook_url", lambda: "https://example.invalid/hook")
    mod.sent = sent
    return mod


@pytest.mark.parametrize("agent,name", [("claude", "Claude"), ("codex", "Codex")])
def test_cli_sends_for_each_agent(notify, monkeypatch, agent, name):
    monkeypatch.setattr("sys.argv", ["notify.py", "--from", agent, "--kind", "input", "hi"])
    notify.main()
    (payload,) = notify.sent
    assert payload["embeds"][0]["title"] == f"Your input is needed: {name}"
    assert payload["embeds"][0]["description"] == "hi"
    assert payload["allowed_mentions"] == {"parse": []}


def test_unknown_agent_rejected(notify, monkeypatch):
    monkeypatch.setattr("sys.argv", ["notify.py", "--from", "someone", "hi"])
    with pytest.raises(SystemExit):
        notify.main()
    assert notify.sent == []


def test_missing_webhook_skips_quietly(notify, monkeypatch, capsys):
    monkeypatch.setattr(notify, "webhook_url", lambda: None)
    notify.send("codex", "done", "x")
    assert notify.sent == []
    assert "not set" in capsys.readouterr().err
