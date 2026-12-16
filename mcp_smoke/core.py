"""A minimal MCP (Model Context Protocol) stdio client used to smoke-test servers.

Transport: newline-delimited JSON-RPC 2.0 over the server's stdin/stdout.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass, field

PROTOCOL_VERSION = "2025-06-18"
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_\-.]{1,128}$")
JSON_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}


class McpError(Exception):
    pass


@dataclass
class Check:
    status: str  # "pass" | "warn" | "fail"
    name: str
    detail: str = ""


@dataclass
class Report:
    command: list[str]
    server_info: dict = field(default_factory=dict)
    protocol_version: str = ""
    capabilities: dict = field(default_factory=dict)
    tools: list[dict] = field(default_factory=list)
    prompts: list[dict] = field(default_factory=list)
    resources: list[dict] = field(default_factory=list)
    timings_ms: dict = field(default_factory=dict)
    checks: list[Check] = field(default_factory=list)
    stderr_tail: str = ""
    call_result: dict | None = None

    def add(self, status: str, name: str, detail: str = "") -> None:
        self.checks.append(Check(status, name, detail))

    @property
    def ok(self) -> bool:
        return not any(c.status == "fail" for c in self.checks)

    def to_dict(self) -> dict:
        return {
            "command": self.command, "ok": self.ok, "server_info": self.server_info,
            "protocol_version": self.protocol_version, "capabilities": self.capabilities,
            "tools": self.tools, "prompts": self.prompts, "resources": self.resources,
            "timings_ms": self.timings_ms, "call_result": self.call_result,
            "checks": [c.__dict__ for c in self.checks], "stderr_tail": self.stderr_tail,
        }


class StdioClient:
    def __init__(self, command: list[str], env: dict | None = None, cwd: str | None = None):
        self.command = command
        self.proc = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**os.environ, **(env or {})}, cwd=cwd, bufsize=0,
        )
        self._next_id = 0
        self._msgs: queue.Queue = queue.Queue()
        self._stderr: list[str] = []
        self.non_json_lines: list[str] = []
        self.notifications: list[dict] = []
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def _read_stdout(self):
        assert self.proc.stdout
        for raw in iter(self.proc.stdout.readline, b""):
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                self._msgs.put(json.loads(line))
            except json.JSONDecodeError:
                self.non_json_lines.append(line)
        self._msgs.put(None)

    def _read_stderr(self):
        assert self.proc.stderr
        for raw in iter(self.proc.stderr.readline, b""):
            self._stderr.append(raw.decode("utf-8", "replace"))
            del self._stderr[:-200]

    @property
    def stderr_tail(self) -> str:
        return "".join(self._stderr[-20:])

    def _send(self, msg: dict) -> None:
        assert self.proc.stdin
        try:
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as e:
            raise McpError(f"server closed stdin ({e})") from None

    def notify(self, method: str, params: dict | None = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)

    def request(self, method: str, params: dict | None = None, timeout: float = 10.0) -> dict:
        self._next_id += 1
        rid = self._next_id
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise McpError(f"timed out after {timeout:g}s waiting for '{method}'")
            try:
                m = self._msgs.get(timeout=left)
            except queue.Empty:
                continue
            if m is None:
                code = self.proc.poll()
                raise McpError(f"server exited (code {code}) before answering '{method}'")
            if not isinstance(m, dict):
                continue
            if "id" in m and "method" in m:  # server -> client request (e.g. ping, roots/list)
                self._answer_server_request(m)
                continue
            if "id" not in m:
                self.notifications.append(m)
                continue
            if m.get("id") != rid:
                continue
            if "error" in m:
                err = m["error"] or {}
                raise McpError(f"'{method}' returned error {err.get('code')}: {err.get('message')}")
            return m.get("result") or {}

    def _answer_server_request(self, m: dict) -> None:
        if m["method"] == "ping":
            self._send({"jsonrpc": "2.0", "id": m["id"], "result": {}})
        elif m["method"] == "roots/list":
            self._send({"jsonrpc": "2.0", "id": m["id"], "result": {"roots": []}})
        else:
            self._send({"jsonrpc": "2.0", "id": m["id"], "error": {"code": -32601, "message": "method not found"}})

    def list_all(self, method: str, key: str, timeout: float) -> list[dict]:
        items, cursor, pages = [], None, 0
        while True:
            res = self.request(method, {"cursor": cursor} if cursor else {}, timeout)
            items.extend(res.get(key) or [])
            cursor = res.get("nextCursor")
            pages += 1
            if not cursor or pages > 100:
                return items

    def close(self) -> None:
        try:
            if self.proc.stdin:
                self.proc.stdin.close()
            self.proc.wait(timeout=2)
        except Exception:
            self.proc.kill()
            try:
                self.proc.wait(timeout=2)
            except Exception:
                pass
        for pipe in (self.proc.stdout, self.proc.stderr):
            try:
                if pipe:
                    pipe.close()
            except Exception:
                pass


def schema_problems(schema, path: str = "inputSchema") -> list[str]:
    """Light structural validation of a JSON Schema (no external deps)."""
    out: list[str] = []
    if not isinstance(schema, dict):
        return [f"{path} is not an object"]
    t = schema.get("type")
    types = t if isinstance(t, list) else [t] if t is not None else []
    for ty in types:
        if ty not in JSON_TYPES:
            out.append(f"{path}.type has invalid value {ty!r}")
    props = schema.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            out.append(f"{path}.properties is not an object")
        else:
            for k, v in props.items():
                out.extend(schema_problems(v, f"{path}.properties.{k}"))
    req = schema.get("required")
    if req is not None:
        if not isinstance(req, list) or not all(isinstance(r, str) for r in req):
            out.append(f"{path}.required must be a list of strings")
        elif isinstance(props, dict):
            for r in req:
                if r not in props:
                    out.append(f"{path}.required lists '{r}' which is not in properties")
    if "items" in schema and isinstance(schema["items"], dict):
        out.extend(schema_problems(schema["items"], f"{path}.items"))
    return out


def estimate_tokens(obj) -> int:
    """Rough token estimate (~4 chars/token) of what the tool list costs in context."""
    return len(json.dumps(obj, separators=(",", ":"))) // 4


def run_smoke(command: list[str] | str, *, timeout: float = 15.0, env: dict | None = None,
              cwd: str | None = None, call: tuple[str, dict] | None = None) -> Report:
    if isinstance(command, str):
        command = shlex.split(command)
    rep = Report(command=command)
    try:
        t0 = time.monotonic()
        client = StdioClient(command, env=env, cwd=cwd)
    except (OSError, ValueError) as e:
        rep.add("fail", "start", f"could not start server: {e}")
        return rep
    try:
        try:
            init = client.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"roots": {"listChanged": False}},
                "clientInfo": {"name": "mcp-smoke", "version": "0.1.0"},
            }, timeout)
        except McpError as e:
            rep.add("fail", "initialize", str(e))
            return rep
        rep.timings_ms["initialize"] = round((time.monotonic() - t0) * 1000)
        rep.server_info = init.get("serverInfo") or {}
        rep.protocol_version = init.get("protocolVersion", "")
        rep.capabilities = init.get("capabilities") or {}
        rep.add("pass", "initialize", f"{rep.server_info.get('name', '?')} {rep.server_info.get('version', '')}".strip())
        if not rep.server_info.get("name"):
            rep.add("warn", "server-info", "initialize result has no serverInfo.name")
        if not rep.protocol_version:
            rep.add("fail", "protocol-version", "initialize result has no protocolVersion")
        elif rep.protocol_version != PROTOCOL_VERSION:
            rep.add("warn", "protocol-version", f"server answered {rep.protocol_version} (client asked for {PROTOCOL_VERSION})")
        client.notify("notifications/initialized")

        t = time.monotonic()
        try:
            client.request("ping", {}, timeout)
            rep.timings_ms["ping"] = round((time.monotonic() - t) * 1000)
            rep.add("pass", "ping")
        except McpError as e:
            rep.add("warn", "ping", str(e))

        caps = rep.capabilities
        if "tools" in caps:
            t = time.monotonic()
            try:
                rep.tools = client.list_all("tools/list", "tools", timeout)
                rep.timings_ms["tools/list"] = round((time.monotonic() - t) * 1000)
                rep.add("pass", "tools/list", f"{len(rep.tools)} tool(s), ~{estimate_tokens(rep.tools)} tokens of context")
                _check_tools(rep)
            except McpError as e:
                rep.add("fail", "tools/list", str(e))
        for cap, method, key in (("prompts", "prompts/list", "prompts"), ("resources", "resources/list", "resources")):
            if cap in caps:
                t = time.monotonic()
                try:
                    items = client.list_all(method, key, timeout)
                    setattr(rep, key, items)
                    rep.timings_ms[method] = round((time.monotonic() - t) * 1000)
                    rep.add("pass", method, f"{len(items)} {key}")
                except McpError as e:
                    rep.add("fail", method, str(e))
        if not any(c in caps for c in ("tools", "prompts", "resources")):
            rep.add("warn", "capabilities", "server advertises no tools, prompts or resources")

        if call:
            name, args = call
            t = time.monotonic()
            try:
                res = client.request("tools/call", {"name": name, "arguments": args}, timeout)
                rep.timings_ms["tools/call"] = round((time.monotonic() - t) * 1000)
                rep.call_result = res
                if res.get("isError"):
                    rep.add("fail", "tools/call", f"{name} returned isError=true")
                elif not isinstance(res.get("content"), list):
                    rep.add("fail", "tools/call", f"{name} result has no content list")
                else:
                    rep.add("pass", "tools/call", f"{name} returned {len(res['content'])} content block(s)")
            except McpError as e:
                rep.add("fail", "tools/call", str(e))

        if client.non_json_lines:
            rep.add("fail", "stdout-clean",
                    f"{len(client.non_json_lines)} non-JSON line(s) on stdout (log to stderr instead): {client.non_json_lines[0][:80]!r}")
        else:
            rep.add("pass", "stdout-clean")
    finally:
        client.close()
        rep.stderr_tail = client.stderr_tail
    return rep


def _check_tools(rep: Report) -> None:
    seen = set()
    for i, tool in enumerate(rep.tools):
        name = tool.get("name")
        label = name or f"#{i}"
        if not name:
            rep.add("fail", "tool-name", f"tool {label} has no name")
            continue
        if name in seen:
            rep.add("fail", "tool-name", f"duplicate tool name '{name}'")
        seen.add(name)
        if not TOOL_NAME_RE.match(name):
            rep.add("warn", "tool-name", f"'{name}' has characters some clients reject (use A-Z a-z 0-9 _ - .)")
        desc = tool.get("description") or ""
        if not desc.strip():
            rep.add("warn", "tool-description", f"'{name}' has no description; models will not know when to call it")
        elif len(desc) > 2000:
            rep.add("warn", "tool-description", f"'{name}' description is {len(desc)} chars; it costs context on every turn")
        schema = tool.get("inputSchema")
        if schema is None:
            rep.add("fail", "tool-schema", f"'{name}' has no inputSchema")
            continue
        if isinstance(schema, dict) and schema.get("type") != "object":
            rep.add("fail", "tool-schema", f"'{name}' inputSchema.type must be 'object'")
        for p in schema_problems(schema):
            rep.add("fail", "tool-schema", f"'{name}': {p}")
        if isinstance(schema, dict):
            for pname, p in (schema.get("properties") or {}).items():
                if isinstance(p, dict) and not p.get("description") and len(schema.get("properties") or {}) > 1:
                    rep.add("warn", "param-description", f"'{name}' parameter '{pname}' has no description")
