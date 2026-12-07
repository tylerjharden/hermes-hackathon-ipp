import asyncio
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
from plugin_loader import load_package

PKG = load_package(Path(__file__).resolve().parents[1], "odoo_prod_guard")
PLUGIN = Path(__file__).resolve().parents[1]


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


def test_prod_gate_and_mock_read(home):
    config = {"env": "prod", "routine_allowlist": ["account.move:action_post"]}
    log = PKG.log.GateLog()
    version = json.loads(PKG.tools.make_handlers(lambda: config)["odoo_version"]({}))
    assert version["mock"] is True
    assert version["server_version"] == "19.0-mock"
    assert PKG.tools.gate_call("odoo_search_read", {"model": "sale.order", "method": "search_read"}, config, log) is None
    assert PKG.tools.gate_call("odoo_call", {"model": "sale.order", "method": "search_read"}, config, log) is None
    assert PKG.tools.gate_call("odoo_call", {"model": "account.move", "method": "action_post"}, config, log) is None
    gated = PKG.tools.gate_call("odoo_call", {"model": "res.partner", "method": "unlink"}, config, log)
    assert gated["action"] == "approve"
    dev = PKG.tools.gate_call(
        "odoo_call",
        {"model": "res.partner", "method": "unlink"},
        {"env": "dev", "routine_allowlist": []},
        log,
    )
    assert dev is None
    summary = log.read_summary()
    decisions = [event["decision"] for event in summary["events"]]
    assert "approve" in decisions
    assert "allowed" in decisions
    assert "warn" in decisions


def test_unknown_env_fails_closed(home):
    directive = PKG.tools.gate_call(
        "odoo_call",
        {"model": "res.partner", "method": "write"},
        {"env": "staging", "routine_allowlist": []},
        PKG.log.GateLog(),
    )
    assert directive["action"] == "approve"


def test_live_call_posts_json2():
    seen = {}

    def transport(method, url, headers, body):
        seen["method"] = method
        seen["url"] = url
        seen["db"] = headers.get("X-Odoo-Database")
        seen["auth"] = headers.get("Authorization")
        seen["body"] = body
        return {"result": True}

    client = PKG.client.OdooClient(
        "https://odoo.example.com",
        "prod",
        "bot",
        "real-key",
        transport=transport,
    )
    client.call("res.partner", "write", [], {"ids": [1], "values": {"name": "Ada"}})
    assert seen["method"] == "POST"
    assert seen["url"] == "https://odoo.example.com/json/2/res.partner/write"
    assert seen["db"] == "prod"
    assert seen["auth"] == "bearer real-key"
    assert seen["body"]["ids"] == [1]


def test_mock_key_skips_transport():
    def transport(method, url, headers, body):
        raise AssertionError("mock opened the network")

    client = PKG.client.OdooClient("mock", "mock", "mock", "mock", transport=transport)
    assert client.version()["mock"] is True


def test_register_and_hook_kwargs(home):
    class Ctx:
        def __init__(self):
            self.tools = {}
            self.hooks = {}

        def register_tool(self, **kwargs):
            self.tools[kwargs["name"]] = kwargs

        def register_hook(self, name, callback):
            self.hooks.setdefault(name, []).append(callback)

        def get_config(self, key, default=None):
            values = {"env": "prod", "routine_allowlist": ["account.move:action_post"]}
            return values.get(key, default)

    ctx = Ctx()
    PKG.register(ctx)
    manifest = (PLUGIN / "plugin.yaml").read_text()
    for name in ("odoo_call", "odoo_search_read", "odoo_version"):
        assert name in ctx.tools
        assert f"- {name}" in manifest
    directive = ctx.hooks["pre_tool_call"][0](
        "odoo_call",
        {"model": "res.partner", "method": "create"},
        task_id="t",
        unexpected=True,
    )
    assert directive["action"] == "approve"


def test_plugin_js_has_no_forbidden_surface():
    text = (PLUGIN / "desktop" / "plugin.js").read_text()
    for banned in ("eval(", "new Function", "import(", "data-slot", "window.hermesDesktop"):
        assert banned not in text
    proc = subprocess.run(
        [
            "node",
            "--import",
            str(ROOT / "scripts" / "register-desktop-loader.mjs"),
            str(ROOT / "scripts" / "check-desktop.mjs"),
            str(PLUGIN / "desktop" / "plugin.js"),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert '"area":"panes"' in proc.stdout


def _track_sqlite_connections(monkeypatch):
    opened = []
    real_connect = sqlite3.connect

    def tracked_connect(*args, **kwargs):
        conn = real_connect(*args, **kwargs)
        opened.append(conn)
        return conn

    monkeypatch.setattr(sqlite3, "connect", tracked_connect)
    return opened


def _assert_all_closed(conns):
    assert conns, "expected at least one sqlite3 connection to be opened"
    leaked = []
    for conn in conns:
        try:
            conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            continue
        leaked.append(conn)
    assert not leaked, f"{len(leaked)} sqlite3 connection(s) left open"


def _load_dashboard_api(monkeypatch):
    class _Router:
        def get(self, path):
            def decorator(fn):
                return fn

            return decorator

    fastapi = types.ModuleType("fastapi")
    fastapi.APIRouter = _Router
    monkeypatch.setitem(sys.modules, "fastapi", fastapi)
    monkeypatch.delitem(sys.modules, "odoo_prod_guard_pkg", raising=False)

    api_path = PLUGIN / "dashboard" / "plugin_api.py"
    spec = importlib.util.spec_from_file_location("odoo_prod_guard_dashboard_api", api_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_dashboard_summary_executes_and_closes_sqlite(home, monkeypatch):
    log = PKG.log.GateLog()
    PKG.tools.gate_call(
        "odoo_call",
        {"model": "res.partner", "method": "unlink"},
        {"env": "prod", "routine_allowlist": ["account.move:action_post"]},
        log,
    )
    if hasattr(log, "close"):
        log.close()
    mod = _load_dashboard_api(monkeypatch)
    opened = _track_sqlite_connections(monkeypatch)
    payload = asyncio.run(mod.summary())
    assert payload["env"] == "prod"
    assert payload["routine_allowlist"] == ["account.move:action_post"]
    assert payload["events"][0]["decision"] == "approve"
    _assert_all_closed(opened)


def test_pre_tool_call_hook_closes_sqlite(home, monkeypatch):
    class Ctx:
        def __init__(self):
            self.hooks = {}

        def register_tool(self, **kwargs):
            return None

        def register_hook(self, name, callback):
            self.hooks.setdefault(name, []).append(callback)

        def get_config(self, key, default=None):
            return default

    ctx = Ctx()
    PKG.register(ctx)
    opened = _track_sqlite_connections(monkeypatch)
    directive = ctx.hooks["pre_tool_call"][0](
        "odoo_call",
        {"model": "res.partner", "method": "unlink"},
    )
    assert directive["action"] == "approve"
    _assert_all_closed(opened)


def test_demo_script(home):
    env = os.environ.copy()
    env["HERMES_HOME"] = str(home)
    proc = subprocess.run(
        [sys.executable, str(PLUGIN / "demo.py")],
        cwd=str(home),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "gated=approve" in proc.stdout
    assert "mock=true" in proc.stdout


def test_source_avoids_secret_files():
    for path in PLUGIN.rglob("*.py"):
        if "tests" in path.parts:
            continue
        text = path.read_text()
        assert "auth.json" not in text
        assert "setattr(" not in text
        for line in text.splitlines():
            if "environ" in line:
                assert "ODOO_" not in line
                assert "HERMES_HOME" in line


def test_model_injection_is_blocked(home):
    config = {"env": "prod", "routine_allowlist": []}
    log = PKG.log.GateLog()
    for model in ("res.partner/unlink?", "res.partner#unlink", "res.partner/unlink", "res..partner", ".."):
        directive = PKG.tools.gate_call(
            "odoo_call",
            {"model": model, "method": "read"},
            config,
            log,
        )
        assert directive["action"] == "block", model
    client = PKG.client.OdooClient("https://odoo.example.com", "db", "bot", "key")
    for model in ("res.partner/unlink?", "a#b", "res.partner/unlink", ".."):
        try:
            client.call(model, "read", [], {})
        except ValueError:
            continue
        raise AssertionError(model)
    try:
        client.search_read("res.partner/unlink?", [], [], 1)
    except ValueError:
        pass
    else:
        raise AssertionError("search_read accepted a bad model")


def test_missing_env_fails_closed(home):
    directive = PKG.tools.gate_call(
        "odoo_call",
        {"model": "res.partner", "method": "unlink"},
        {"routine_allowlist": []},
        PKG.log.GateLog(),
    )
    assert directive["action"] == "approve"


def test_register_without_env_fails_closed(home):
    class Ctx:
        def __init__(self):
            self.hooks = {}

        def register_tool(self, **kwargs):
            return None

        def register_hook(self, name, callback):
            self.hooks.setdefault(name, []).append(callback)

        def get_config(self, key, default=None):
            return default

    ctx = Ctx()
    PKG.register(ctx)
    directive = ctx.hooks["pre_tool_call"][0](
        "odoo_call",
        {"model": "res.partner", "method": "unlink"},
    )
    assert directive["action"] == "approve"


def test_data_dir_does_not_fall_back_to_hermes_home(home, monkeypatch):
    import sys

    def plugin_data_dir(plugin_id):
        raise RuntimeError("profile deleted")

    sys.modules["plugins.plugin_storage"].plugin_data_dir = plugin_data_dir
    try:
        PKG.paths.data_dir("odoo-prod-guard")
    except RuntimeError as exc:
        assert "profile deleted" in str(exc)
    else:
        raise AssertionError("fallback swallowed the profile error")
    assert not (home / "plugin-data" / "odoo-prod-guard").exists()


def test_redirect_off_host_is_refused():
    handler = PKG.client._HostPinnedRedirect("odoo.example.com")
    req = PKG.client.urllib.request.Request("https://odoo.example.com/json/2/res.partner/read")
    try:
        handler.redirect_request(req, None, 302, "Found", {}, "https://evil.example/steal")
    except RuntimeError as exc:
        assert "evil.example" in str(exc)
    else:
        raise AssertionError("redirect left the Odoo host")
