from __future__ import annotations

import argparse
import json
import os
import shlex
import sys

from . import __version__
from .core import run_smoke

ICON = {"pass": "✔", "warn": "!", "fail": "✘"}
COLOR = {"pass": "\033[32m", "warn": "\033[33m", "fail": "\033[31m"}


def load_config(path: str, server: str | None) -> dict[str, dict]:
    """Read servers from a Claude Desktop / Claude Code / Cursor style JSON config."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    servers = data.get("mcpServers") or data.get("servers") or {}
    servers = {k: v for k, v in servers.items() if isinstance(v, dict) and v.get("command")}
    if server:
        if server not in servers:
            raise SystemExit(f"mcp-smoke: no stdio server '{server}' in {path} (have: {', '.join(servers) or 'none'})")
        servers = {server: servers[server]}
    return servers


def print_report(label: str, rep, verbose: bool) -> None:
    tty = sys.stdout.isatty()
    print(f"\n== {label}: {' '.join(rep.command)}")
    for c in rep.checks:
        icon = ICON[c.status]
        if tty:
            icon = COLOR[c.status] + icon + "\033[0m"
        print(f"  {icon} {c.name}" + (f": {c.detail}" if c.detail else ""))
    if rep.timings_ms:
        print("  timings: " + ", ".join(f"{k} {v} ms" for k, v in rep.timings_ms.items()))
    if verbose and rep.tools:
        print("  tools:")
        for t in rep.tools:
            props = list(((t.get("inputSchema") or {}).get("properties") or {}).keys())
            print(f"    - {t.get('name')}({', '.join(props)}): {(t.get('description') or '').splitlines()[0][:90] if t.get('description') else ''}")
    if rep.call_result is not None:
        print("  call result:")
        print("    " + json.dumps(rep.call_result, ensure_ascii=False)[:2000])
    if not rep.ok and rep.stderr_tail.strip():
        print("  server stderr (last lines):")
        for line in rep.stderr_tail.rstrip().splitlines():
            print("    | " + line)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="mcp-smoke",
        description="Smoke-test MCP servers over stdio: handshake, tool schemas, timings and a sample call.",
        epilog="examples:\n  mcp-smoke -- npx -y @modelcontextprotocol/server-everything\n"
               "  mcp-smoke --config ~/.cursor/mcp.json\n"
               "  mcp-smoke --call echo '{\"message\":\"hi\"}' -- python server.py",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("command", nargs=argparse.REMAINDER, help="server command (put it after --)")
    ap.add_argument("--config", help="MCP config JSON with an mcpServers map (Claude, Cursor, VS Code)")
    ap.add_argument("--server", help="only test this server from --config")
    ap.add_argument("--call", nargs=2, metavar=("TOOL", "JSON_ARGS"), help="also call one tool with these arguments")
    ap.add_argument("--timeout", type=float, default=30.0, help="seconds per request (default 30; first npx run can be slow)")
    ap.add_argument("--env", action="append", default=[], metavar="KEY=VALUE", help="extra environment variable")
    ap.add_argument("--json", action="store_true", help="print a JSON report")
    ap.add_argument("--strict", action="store_true", help="exit non-zero on warnings too")
    ap.add_argument("-v", "--verbose", action="store_true", help="list every tool")
    ap.add_argument("--version", action="version", version=f"mcp-smoke {__version__}")
    a = ap.parse_args(argv)

    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    extra_env = dict(e.split("=", 1) for e in a.env if "=" in e)
    call = None
    if a.call:
        try:
            call = (a.call[0], json.loads(a.call[1]))
        except json.JSONDecodeError as e:
            ap.error(f"--call arguments are not valid JSON: {e}")

    targets: dict[str, dict] = {}
    if a.config:
        for name, s in load_config(os.path.expanduser(a.config), a.server).items():
            targets[name] = {"command": [s["command"], *s.get("args", [])], "env": {**(s.get("env") or {}), **extra_env}, "cwd": s.get("cwd")}
    if cmd:
        if len(cmd) == 1 and " " in cmd[0]:
            cmd = shlex.split(cmd[0])
        targets["server"] = {"command": cmd, "env": extra_env, "cwd": None}
    if not targets:
        ap.error("give a server command after --, or --config")

    reports = {}
    for label, t in targets.items():
        reports[label] = run_smoke(t["command"], timeout=a.timeout, env=t["env"], cwd=t["cwd"], call=call)

    if a.json:
        print(json.dumps({k: r.to_dict() for k, r in reports.items()}, indent=2, ensure_ascii=False))
    else:
        for label, r in reports.items():
            print_report(label, r, a.verbose)
        bad = [k for k, r in reports.items() if not r.ok]
        print(f"\n{len(reports) - len(bad)}/{len(reports)} server(s) passed" + (f"; failed: {', '.join(bad)}" if bad else ""))

    failed = any(not r.ok for r in reports.values())
    warned = any(c.status == "warn" for r in reports.values() for c in r.checks)
    return 1 if failed or (a.strict and warned) else 0


if __name__ == "__main__":
    sys.exit(main())
