import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from plugin_loader import load_package

PKG = load_package(Path(__file__).resolve().parents[1], "agentmail_frontdoor")


def _install_profile_storage(monkeypatch, root):
    import sys
    import types

    plugins = sys.modules.get("plugins")
    if plugins is None:
        plugins = types.ModuleType("plugins")
        sys.modules["plugins"] = plugins
    storage = types.ModuleType("plugins.plugin_storage")

    def plugin_data_dir(plugin_id: str) -> str:
        path = Path(root) / "plugin-data" / plugin_id
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    storage.plugin_data_dir = plugin_data_dir
    sys.modules["plugins.plugin_storage"] = storage
    monkeypatch.setattr(plugins, "plugin_storage", storage, raising=False)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    _install_profile_storage(monkeypatch, tmp_path)
    return tmp_path


def test_offline_demo_reaches_needs_approval(home):
    handlers = PKG.tools.make_handlers(lambda: {"mode": "mock", "inbox_id": "ops"})
    fixture = json.loads(
        (Path(__file__).parent / "fixtures" / "inbound.json").read_text()
    )
    handlers["am_claim_thread"](
        {"thread_id": fixture["thread_id"], "inbox_id": "ops", "subject": fixture["subject"]}
    )
    handlers["am_classify"](
        {"thread_id": fixture["thread_id"], "subject": fixture["subject"], "text": fixture["text"]}
    )
    drafted = json.loads(
        handlers["am_draft_reply"](
            {
                "thread_id": fixture["thread_id"],
                "to": fixture["from"],
                "body": "Holding for approval.",
            }
        )
    )
    row = json.loads(handlers["am_ledger_get"]({"thread_id": fixture["thread_id"]}))
    assert drafted["sent"] is False
    assert drafted["mock"] is True
    assert row["thread"]["label"] == "needs-approval"
    assert row["thread"]["classification"]["urgency"] == "high"
    assert row["thread"]["draft_id"] == "draft_mock_thrd_fixture_1001"
    db = home / "plugin-data" / "agentmail-frontdoor" / "ledger.db"
    assert db.is_file()


def test_label_jump_is_rejected(home):
    handlers = PKG.tools.make_handlers(lambda: {"mode": "mock", "inbox_id": "ops"})
    handlers["am_claim_thread"]({"thread_id": "t1", "inbox_id": "ops"})
    result = json.loads(handlers["am_ledger_upsert"]({"thread_id": "t1", "event": "approve"}))
    assert result["ok"] is False
    assert result["error"] == "illegal_transition"


def test_send_gate_blocks_strangers_and_approves_allowlist():
    block = PKG.hooks.pre_tool_call(
        "message_send",
        {"to": "stranger@example.com"},
        ["ops@example.com"],
    )
    assert block["action"] == "block"
    approve = PKG.hooks.pre_tool_call(
        "draft_send",
        {"to": "ops@example.com"},
        ["ops@example.com"],
    )
    assert approve["action"] == "approve"
    missing = PKG.hooks.pre_tool_call("message_send", {}, [])
    assert missing["action"] == "block"
    already = PKG.hooks.pre_tool_call(
        "message_send",
        {"to": "stranger@example.com", "approved": True},
        [],
        approved=True,
    )
    assert already["action"] == "block"
    for name in (
        "mcp__agentmail__send_message",
        "mcp__agentmail__reply_to_message",
        "mcp__agentmail__forward_message",
        "mcp__agentmail__send_draft",
    ):
        gated = PKG.hooks.pre_tool_call(name, {"to": "stranger@example.com"}, [])
        assert gated["action"] == "block", name
    scheduled = PKG.hooks.pre_tool_call(
        "mcp__agentmail__create_draft",
        {"to": "ops@example.com", "sendAt": "2026-12-01T00:00:00Z"},
        ["ops@example.com"],
    )
    assert scheduled["action"] == "approve"
    draft = PKG.hooks.pre_tool_call(
        "am_draft_reply",
        {"to": "vendor@example.com", "body": "hello"},
        [],
    )
    assert draft is None
    forced = PKG.hooks.pre_tool_call(
        "am_draft_reply",
        {"to": "vendor@example.com", "send": True},
        [],
    )
    assert forced["action"] == "block"


def test_live_draft_posts_to_drafts_endpoint_not_send():
    seen = {}

    def transport(method, url, headers, body):
        seen["method"] = method
        seen["url"] = url
        seen["body"] = body
        seen["auth"] = headers.get("Authorization")
        return {"draft_id": "draft_live_1"}

    client = PKG.client.AgentMailClient("real-key", "live", transport=transport)
    created = client.create_draft("ops", "thrd_1", ["a@example.com"], "Re", "body", ["needs-approval"])
    assert created["draft_id"] == "draft_live_1"
    assert seen["method"] == "POST"
    assert seen["url"] == "https://api.agentmail.to/v0/inboxes/ops/drafts"
    assert seen["url"].endswith("/send") is False
    assert seen["auth"] == "Bearer real-key"
    assert "send" not in seen["body"]


def test_mock_key_does_not_call_transport():
    def transport(method, url, headers, body):
        raise AssertionError("mock mode opened the network")

    client = PKG.client.AgentMailClient("mock", "auto", transport=transport)
    created = client.create_draft("ops", "thrd_1", ["a@example.com"], "Re", "body", [])
    assert created["mock"] is True
    assert created["sent"] is False


def test_register_matches_manifest():
    class Ctx:
        def __init__(self):
            self.tools = {}
            self.hooks = {}
            self.skills = []

        def register_tool(self, **kwargs):
            self.tools[kwargs["name"]] = kwargs

        def register_hook(self, name, callback):
            self.hooks.setdefault(name, []).append(callback)

        def register_skill(self, *args, **kwargs):
            self.skills.append(args)

        def get_config(self, key, default=None):
            return default

    ctx = Ctx()
    PKG.register(ctx)
    manifest = (Path(__file__).resolve().parents[1] / "plugin.yaml").read_text()
    for name in ctx.tools:
        assert f"- {name}" in manifest
    assert "pre_tool_call" in ctx.hooks
    ctx.hooks["pre_tool_call"][0]("am_ledger_get", {"thread_id": "t"}, task_id="x", extra=1)


def test_demo_script(home):
    env = os.environ.copy()
    env["HERMES_HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parents[1] / "demo.py")],
        cwd=str(home),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "label=needs-approval" in proc.stdout
    assert "sent=false" in proc.stdout


def test_source_does_not_read_dotenv_or_override_core():
    root = Path(__file__).resolve().parents[1]
    for path in root.rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text()
        assert "auth.json" not in text
        assert "load_dotenv" not in text
        assert "sys.modules[" not in text
        for line in text.splitlines():
            if "environ" in line:
                assert "AGENTMAIL_API_KEY" not in line
                assert "HERMES_HOME" in line


def test_data_dir_does_not_fall_back_to_hermes_home(home):
    import sys

    def plugin_data_dir(plugin_id):
        raise RuntimeError("profile deleted")

    sys.modules["plugins.plugin_storage"].plugin_data_dir = plugin_data_dir
    try:
        PKG.paths.data_dir("agentmail-frontdoor")
    except RuntimeError as exc:
        assert "profile deleted" in str(exc)
    else:
        raise AssertionError("fallback swallowed the profile error")
    assert not (home / "plugin-data" / "agentmail-frontdoor").exists()


def test_redirect_off_host_is_refused():
    handler = PKG.client._HostPinnedRedirect("api.agentmail.to")
    req = PKG.client.urllib.request.Request("https://api.agentmail.to/v0/inboxes/ops/threads/t")
    try:
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/steal")
    except RuntimeError as exc:
        assert "evil.example" in str(exc)
    else:
        raise AssertionError("redirect left api.agentmail.to")


def test_handlers_close_sqlite_on_error_paths(home, monkeypatch):
    opened = []
    real_connect = sqlite3.connect

    def tracked_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    handlers = PKG.tools.make_handlers(lambda: {"mode": "mock", "inbox_id": "ops"})

    assert json.loads(handlers["am_classify"]({"thread_id": "missing", "text": "hi"}))["ok"] is False
    assert json.loads(handlers["am_route"]({"thread_id": "missing", "worker": "ops"}))["ok"] is False
    assert (
        json.loads(handlers["am_draft_reply"]({"thread_id": "missing", "to": "a@b.com", "body": "x"}))["ok"]
        is False
    )
    handlers["am_claim_thread"]({"thread_id": "t1", "inbox_id": "ops"})
    assert json.loads(handlers["am_ledger_upsert"]({"thread_id": "t1", "event": "approve"}))["ok"] is False
    assert json.loads(handlers["am_ledger_upsert"]({"thread_id": "t1"}))["ok"] is False

    assert len(opened) >= 6
    leaked = []
    for conn in opened:
        try:
            conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            continue
        leaked.append(conn)
    assert not leaked, f"{len(leaked)} sqlite3 connection(s) left open on error paths"
