"""Register Odoo tools and the production write gate."""

from __future__ import annotations

from .log import GateLog
from .tools import SCHEMAS, as_list, gate_call, make_handlers


def register(ctx) -> None:
    def config() -> dict:
        return {
            "base_url": ctx.get_config("base_url", default=""),
            "database": ctx.get_config("database", default=""),
            "env": ctx.get_config("env", default="prod"),
            "routine_allowlist": [
                str(item)
                for item in as_list(
                    ctx.get_config("routine_allowlist", default=[]),
                    error_message="routine_allowlist must be a list",
                )
            ],
        }

    handlers = make_handlers(config)
    for name, schema in SCHEMAS.items():
        ctx.register_tool(
            name=name,
            toolset="odoo-prod-guard",
            schema=schema,
            handler=handlers[name],
        )

    def gate(tool_name, args, **kwargs):
        try:
            log = GateLog()
        except Exception:
            return gate_call(tool_name, args, config(), None)
        with log:
            return gate_call(tool_name, args, config(), log)

    ctx.register_hook("pre_tool_call", gate)
