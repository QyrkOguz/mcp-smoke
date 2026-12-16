# mcp-smoke

**`curl` for MCP servers.** Find out in one command whether an MCP server starts, completes the handshake, exposes valid tools and stays fast, before you add it to Claude, Cursor or VS Code and wonder why nothing shows up.

```
$ mcp-smoke -- npx -y @modelcontextprotocol/server-everything

== server: npx -y @modelcontextprotocol/server-everything
  ✔ initialize: mcp-servers/everything 1.0.0
  ✔ ping
  ✔ tools/list: 14 tool(s), ~2027 tokens of context
  ! param-description: 'get-resource-reference' parameter 'resourceType' has no description
  ✔ prompts/list: 4 prompts
  ✔ resources/list: 7 resources
  ✔ stdout-clean
  timings: initialize 4130 ms, ping 4 ms, tools/list 6 ms, prompts/list 1 ms, resources/list 1 ms

1/1 server(s) passed
```

Zero dependencies, Python 3.10+, and it speaks MCP over stdio itself without an SDK.

## What it checks

| Check | Why it matters |
|---|---|
| **initialize**, protocol version, `serverInfo` | Whether the server starts and completes the MCP handshake |
| **ping** | Whether it answers basic requests |
| **tools/list** (follows pagination) | Duplicate names, names clients reject, missing descriptions, `inputSchema` that isn't a valid `object` schema, `required` fields not in `properties`, parameters with no description |
| **context cost** | A rough token count of the tool list, which your agent pays for on every turn |
| **prompts/list**, **resources/list** | Listed when the server advertises them |
| **stdout-clean** | The #1 MCP bug: a `print()` or log line on stdout corrupts the JSON-RPC stream |
| **tools/call** (optional) | Calls a real tool and checks for `isError` and a valid `content` list |
| **crash diagnostics** | Shows the last lines of the server's stderr when the server fails |
| **timings** | Shows how long each step took |

## Install

```bash
pipx install git+https://github.com/QyrkOguz/mcp-smoke
```

## Usage

```bash
# any stdio server: put its command after --
mcp-smoke -- npx -y @modelcontextprotocol/server-filesystem /tmp
mcp-smoke -- uvx mcp-server-git
mcp-smoke -- python my_server.py

# call a tool too
mcp-smoke --call echo '{"message":"hi"}' -- python my_server.py

# test every stdio server in your existing config
mcp-smoke --config ~/.cursor/mcp.json
mcp-smoke --config .mcp.json --server github
mcp-smoke --config ~/Library/Application\ Support/Claude/claude_desktop_config.json

# details
mcp-smoke -v -- ...           # list every tool with its parameters
mcp-smoke --json -- ...       # full machine-readable report
mcp-smoke --env API_KEY=x -- ...
mcp-smoke --strict -- ...     # fail on warnings too (good for CI)
```

Exit code `0` means every server passed, and `1` means at least one check failed.

## In CI

Put it in the pipeline of the MCP server you are building:

```yaml
- run: pipx install git+https://github.com/QyrkOguz/mcp-smoke
- run: mcp-smoke --strict --call health '{}' -- node dist/index.js
```

## Limits

- It tests only the stdio transport. Servers configured by `url` (HTTP/SSE) are skipped in `--config` mode.
- Schema checks are structural. They catch real mistakes but are not a full JSON Schema validator.

## License

MIT
