# MCP server for diagnostics

`scripts/auditor_mcp_server.py` lets an MCP client (for example Claude Desktop or Claude Code)
ask the auditor why titles are stuck. It is one standard-library Python file (3.9+) that
speaks MCP over stdio and calls the read-only [integration API](integration-api.md). It can
run on a laptop or any other device that can reach the auditor over HTTP(S).

## Safety

- Every tool is read-only. There is no tool that scans, moves, deletes or edits settings,
  and the integration token cannot do those things even if one were added.
- The token is sent only in an `Authorization` header to `AUDITOR_URL`. Redirects are not
  followed, so the token is never forwarded elsewhere.
- Title names appear only if you enable `INTEGRATION_API_TITLE_DETAILS`. `get_title`, `search_titles`,
  `list_blocked_titles` and `get_scan_history` with `include_titles` return an error until you do.

## Setup

1. In the auditor, open Settings → Integrations and create the integration token. Enable
   title details if you want the assistant to see title names.
2. Make the auditor reachable from the device. For a Kubernetes install the simplest option
   is a temporary tunnel (nothing is exposed publicly):

   ```bash
   kubectl port-forward svc/media-collection-auditor 8080:8080
   ```

   For permanent access use an ingress with TLS and set `AUDITOR_CA_BUNDLE` if the
   certificate is private.
3. Register the server with your MCP client, for example in Claude Desktop's config:

   ```json
   {
     "mcpServers": {
       "media-auditor": {
         "command": "python3",
         "args": ["/path/to/auditor_mcp_server.py"],
         "env": {"AUDITOR_URL": "http://127.0.0.1:8080", "AUDITOR_TOKEN": "<integration token>"}
       }
     }
   }
   ```

   For Claude Code: `claude mcp add media-auditor -e AUDITOR_URL=http://127.0.0.1:8080 -e AUDITOR_TOKEN=... -- python3 /path/to/auditor_mcp_server.py`

## Tools

| Tool | Purpose |
| --- | --- |
| `get_bottlenecks` | Start here: stage funnel, gates, reason-code groups, throughput, ranked findings |
| `list_blocked_titles` | Up to 20 titles filtered by `reason`, `library`, `stage` |
| `get_audit_status` | Scheduler running/queued/next run |
| `get_scan_history` | Recent recorded scans; `include_titles` adds each scan's per-title results |
| `get_title` | One tracked title by exact folder name: stage, dates, days to next step, latest decision |
| `search_titles` | Up to 20 tracked titles whose folder name contains the text |
| `get_summary` / `get_readiness` | Tracking counts; enabled routes |

## Adding actions later

Actions are intentionally absent. If added, they should not use this token: use a separate
credential and an approval step the operator completes in the auditor's own dashboard, so an
assistant can only propose an action and a person approves it.
