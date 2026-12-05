# MCP server for diagnostics

`scripts/auditor_mcp_server.py` lets an MCP client (for example Claude Desktop or Claude Code)
ask the auditor why titles are stuck, and optionally ask it to act. It is one standard-library
Python file (3.9+) that speaks MCP over stdio and calls the [integration API](integration-api.md).
It can run on a laptop or any other device that can reach the auditor over HTTP(S).

## Safety

- By default every tool is read-only. There is no tool that scans, moves, deletes or edits settings,
  and the integration token cannot do those things.
- Request tools exist only if you also set `AUDITOR_ACTION_TOKEN` (see [Action requests](#action-requests)).
  They can only ask: a live scan or a record removal waits for an administrator to approve it in the
  auditor's dashboard, and no tool can edit settings, change protection, or delete media.
  `request_scan` with `preview: true` is a forced-preview scan: it runs at once, **never moves or
  deletes**, and does not change the saved Dry Run setting.
- The read-only token and the action token are different credentials. Each is sent only to its own
  routes, and the auditor rejects each token on the other's routes.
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
| `get_scan_history` | Recent recorded scans; `include_titles` adds each scan's per-title results; live scans also record `skipped_season_actions` (season preflight skips: `season_plan_blocked`, `no_season_choices`, `season_preflight_error`, `error_type`, app-internal `failure_sites`; no message/private path; visibility only, no change to what moves/deletes) |
| `get_title` | One tracked title by exact folder name: stage, dates, days to next step, latest decision |
| `search_titles` | Up to 20 tracked titles whose folder name contains the text |
| `get_summary` / `get_readiness` | Tracking counts; enabled routes |
| `list_protected_titles` | Titles on the auditor's protection list (needs title details) |

The request tools in the next section appear only when an action token is configured.

## Action requests

Optional, and off until you create an action token. An assistant can then create requests; it cannot
approve them.

1. In Settings → Integrations, generate an **Action API token** (it must differ from the read-only
   token) and apply the settings.
2. Add `AUDITOR_ACTION_TOKEN` to the MCP server's environment next to `AUDITOR_TOKEN`.
   For Claude Code add `-e AUDITOR_ACTION_TOKEN=...` to the `claude mcp add` command.
3. Approve or deny requests under **Action requests** in the dashboard (administrators only).

| Tool | What it does |
| --- | --- |
| `request_scan` | While Dry Run is on, starts a preview at once. While live, only creates a request for an administrator to approve; approving queues a live scan with the usual 15-minute cooldown and action limits. **`preview: true` requests a forced-preview scan:** it runs at once with no approval, **never moves or deletes anything**, does not change the saved Dry Run setting, and proposes only (same `rehearse_scan` preview used in Dry Run); it does not require matching saved `DRY_RUN`. |
| `protect_title` | Adds one tracked title to the auditor's own protection list. Runs at once, with no approval, because it only prevents removal (see [Protected titles](#protected-titles)). |
| `request_forget_record` | Asks to forget one saved lifecycle record whose title folder no longer exists anywhere (the Forget record action). Always waits for approval. Refused up front in Dry Run or if no such record is saved. |
| `get_action_request` / `list_action_requests` | Show whether a request is pending, executed, refused, denied or expired. |

## Protected titles

The auditor keeps its own protection list in `protected_titles.json` in the Auditor Logs mount. A listed title
is treated exactly like one carrying the Jellyfin keep-forever tag:

- **Waiting or Holding:** it is selected for Keep at the next live scan (the usual guarded move, including the
  fresh protection re-check and Arr verification).
- **Removal:** deletion is blocked. The title stays in Removal until you move it yourself, exactly as with the
  keep-forever tag today; protecting it does not rescue it.
- **TV:** season retention never prunes its seasons.
- **No video file:** a protected folder that has no video is preserved, not quarantined as orphan metadata.

Nothing is written to Jellyfin, Radarr or Sonarr, and the Jellyfin tag settings are unchanged. Because protecting
only makes the lifecycle more cautious, `protect_title` runs immediately. Removing protection is the opposite
direction, so it is not available to any token: an administrator does it under **Action requests → Protected
titles** (admin session, CSRF, same-origin check), and the removal is written to the audit log.

If the list exists but cannot be read or parsed, the auditor fails closed: live scans are refused with
"review required", a scan that is already running stops, and `protect_title` refuses rather than overwrite the
file. A missing file simply means nothing is protected. Only titles with a saved tracking record can be added
(any stage, any library), and the list holds at most 2000.

Approving a request runs the same guarded code as the dashboard button, so its checks still apply: a
live scan is refused if Dry Run was changed after the request, and Forget record is refused if the folder
reappeared or an operation is pending. Pending requests expire after 12 hours, at most ten can wait at
once and at most 30 can be made per hour. Every request and decision is appended to
`action_audit.jsonl` in the Auditor Logs mount (kind, parameters, who acted and a result code; never
tokens or notes). To revoke an assistant's access, clear the Action API token or tick **Disable API**; protections it added remain until an administrator removes them.

## Confirming which build is running

`get_readiness` (and `GET /api/v1/readiness`) include `build.revision`, `build.short` and `build.candidate_tag`. The revision is the git commit the image was built from, so it matches the `json-candidate-<revision>` tag published by candidate acceptance. Images built before this field existed report `null`.
