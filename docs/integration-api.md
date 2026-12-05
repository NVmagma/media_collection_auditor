# Integration API

Use `Authorization: Bearer TOKEN` with the token saved under Settings → Integrations
(`INTEGRATION_API_TOKEN`). All integration options below are application settings;
container variables are only an existing-installation migration fallback. Browser sessions
are not API credentials, and API tokens cannot invoke browser administration or
scan actions. Credentials belong in headers, never URL query strings. Responses
have `Cache-Control: no-store` and describe observations, not action authority.

| Route | Purpose |
| --- | --- |
| `/api/v1/readiness` | Selected tracking/API readiness and supported routes |
| `/api/v1/summary` | Saved tracking counts and unresolved-operation indication |
| `/api/v1/audit-status` | Running/queued state, recorded result, next schedule and limits |
| `/api/v1/titles/oldest-waiting` | Up to ten oldest saved Waiting records |
| `/api/v1/titles/leaving-soon` | Up to ten saved Holding records |
| `/api/v1/coverage` | Opt-in aggregate folder/date coverage |
| `/api/v1/scan-history` | Filtered, paginated recent recorded scans |
| `/api/v1/proposals` | Latest recorded proposal counts, separate from active work |
| `/api/v1/backup-status` | Integrity of an explicitly selected JSON backup packet |
| `/api/v1/bottlenecks` | Where saved lifecycle records are stuck, with gates, reason codes and throughput |
| `/api/v1/titles/lookup` | One tracked title by exact folder name: stage, saved dates, time to next step, latest recorded decision |
| `/api/v1/titles/search` | Up to twenty tracked titles whose folder name contains the text |
| `/api/v1/protected-titles` | Titles on the auditor's own protection list (needs title details; no query parameters) |
| `/api/v1/staged-seasons` | **Individual staged TV seasons** (Leaving Soon / season Holding), per season: `title`, `season`, `staged_display`, `grace_ended`, `grace_ends_display`; `incomplete`; read-only, never scans/acts, no private paths; needs title details; no query parameters; unknown state → 503 |

Title lists contain whole-title lifecycle records. Individual staged TV seasons
are currently available in the auditor dashboard rather than these lists.

Title routes require `INTEGRATION_API_TITLE_DETAILS=true` and accept
`library=Movies` or `library=TV`. Optional media enrichment requires
`INTEGRATION_API_MEDIA=true`. Do not infer current disk presence or deletion
eligibility from a saved date or title link. API calls never trigger scans.

Coverage requires `INTEGRATION_API_COVERAGE=true`; inaccessible directories remain
unknown, and a source change during observation rejects the response.
Scan history accepts `page` (at least one), `page_size` (one through twenty), and
`outcome` (`all`, `completed`, `review`, `unknown`). Missing historical details
remain unknown. Persistent history survives restarts.

Backup status requires all of `INTEGRATION_API_BACKUP_DIRECTORY`,
`INTEGRATION_API_BACKUP_IDENTITY` (`device:inode`) and
`INTEGRATION_API_BACKUP_FINGERPRINT`. No request parameter can choose a file.
The reader validates the receipt and both tracking/settings payload hashes. It
returns no packet contents, private paths, credentials or restore permission.

Bottlenecks combines saved tracking dates, the latest completed scan's recorded reason
codes, and non-secret safety gates (dry run, deletion consent, action limits, unresolved
operations). `funnel` counts records per library and stage and how many are past their
waiting period; `findings` ranks plain-language causes. It reads saved data only and never
contacts Jellyfin, Radarr, Sonarr or the media folders. Title names are omitted unless the
request adds `titles=true` and `INTEGRATION_API_TITLE_DETAILS=true`; then `reason`, `library`
and `stage` filter at most twenty titles. See [MCP server](mcp-server.md) to use these routes
from an AI assistant. A title lookup (`titles=true`) returns only the matching rows and the scan
they came from. Groups of kind `integration` mean a whole library's Jellyfin or Arr data could
not be trusted, which holds back every title in it. Scans recorded before this reason list was
extended still show `policy_review` until the next scan. `library_checks` lists, per library,
whether the last scan's inventory, Jellyfin and Radarr/Sonarr checks completed, with a short fixed
description of any failure (an error type plus a known message, never service output). When the local folder inventory is
incomplete, `inventory_issues` names the stage and a fixed reason (`unsupported_stage_entry`,
`ambiguous_title_stage`, `inventory_limit_exceeded` or `stage_unavailable_or_changed`); Jellyfin
and Radarr/Sonarr are then not checked for that library. With `INTEGRATION_API_TITLE_DETAILS=true`
the issue also lists up to eight offending entry names (the files, links or hidden folders found);
otherwise the names are left out.

Title lookup and search read saved tracking and the latest recorded scan only. Both need
`INTEGRATION_API_TITLE_DETAILS=true` and return 404 otherwise. `lookup` takes `title` (exact
folder name, required) and `search` takes `q` (case-insensitive substring, at most 100
characters, required); both accept `library` and `stage` (`Waiting`, `Holding`, `Keep`,
`Removal`). A title saved in several stages is reported at its furthest stage (Removal, then
Holding, Keep, Waiting) with every saved clock under `tracked_in`, because the Waiting date is
not cleared when a title moves on. `next_step` gives the configured wait for that stage, the days
remaining and whether it is past due; it never authorizes a transition and ignores protection
and the other safety checks. `latest_decision` is the title's row from the newest completed
scan, with its reason code, and `protection_signal` is set when that reason is a Jellyfin
protection. A title missing from the newest scan's recorded rows has no `latest_decision`. `protected_locally` is true when the
title is on the auditor's own protection list (see [MCP server](mcp-server.md#protected-titles)), false when it is not, and
`null` when that list could not be read.

`/api/v1/scan-history` returns each scan's per-title results as `title_details` when the request
adds `include_titles=true`, title details are enabled, and `page_size` is at most five (each scan
can carry up to one hundred rows). Without the option `title_details` stays `null`.
`/api/v1/proposals` never lists titles.

## Action requests

A second, separate credential, `ACTION_API_TOKEN` (Settings → Integrations), lets an assistant create
requests. It must differ from the read-only token; if they are equal the action routes stay disabled.
The action token cannot read any `/api/v1` route above, and the read-only token cannot create requests.
These routes are not available in `READ_ONLY_API_SERVICE` mode, and neither token can approve a request.

| Route | Purpose |
| --- | --- |
| `POST /api/v1/actions/scan` | Body `{"note"?, "preview"?}`. In Dry Run the preview starts at once; while live it creates a pending request (202). `preview: true` requests a forced-preview scan: starts at once (no approval), **never moves or deletes**, does not change saved Dry Run, proposes only; does not require matching saved `DRY_RUN`. |
| `POST /api/v1/actions/protect-title` | Body `{"library","title","note"?}`. Adds a title with a saved tracking record to the local protection list and runs at once, even in Dry Run (`title_protected` or `already_protected`). Refused with 409 if no such record is saved or the list is unreadable. |
| `POST /api/v1/actions/forget-record` | Body `{"library","title","stage","note"?}`. Always pending (202). Refused with 409 in Dry Run or when no such record is saved. |
| `GET /api/v1/actions/requests[?status=]` | Up to twenty recent requests. |
| `GET /api/v1/actions/requests/<id>` | One request's status and result code. |

Bodies are JSON objects of at most 4 KiB with no unknown keys. A request is stored before anything runs.
Statuses are `pending`, `executing`, `executed`, `refused`, `denied`, `expired` and `unknown` (an execution
that never recorded its outcome; review the dashboard before retrying). An identical pending request is
returned instead of duplicated. Refusals carry a stable `code` (for example `dry_run`, `record_not_found`,
`invalid_params`, `rate_limited`, `too_many_pending`). Administrators decide pending requests under
**Action requests** in the dashboard with their normal session; approval re-runs the same guards as the
dashboard buttons. `note` is shown to the approver as unverified plain text and is not kept in the audit log.

For a disposable HTTP check, see [integration fixture labs](integration-widget-lab.md).
