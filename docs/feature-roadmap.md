# Feature roadmap

This roadmap describes the JSON release on `main`. Image updates use the
explicitly promoted `ghcr.io/nvmagma/media_collection_auditor:stable` tag.

## Released

- Persistent JSON state, preserved clocks/extensions, serialized scans, and recovery journals.
- Daily schedules, manual live scans, preview mode, 15-minute cooldown, and five actions per library.
- Fresh Jellyfin protection and exact Radarr/Sonarr path checks before media actions.
- Left navigation, table/poster views, title details, progress, persistent History,
  and searchable complete scan results.
- Tracking Review, current Arr folder coverage, explicit stale-clock archival,
  and searchable archived-clock history.
- Explicit unmonitored existing-folder Arr imports with download searches disabled.
- Private browser backups, restore-copy checks, and packaged recovery rehearsals.
- Recoverable metadata-only orphan quarantine and a dedicated Cleanup Review.
- Read-only authenticated APIs, Homarr/Homepage examples, and saved notification delivery tests.
- `one-season` TV staging, `keep-all` restoration, and separate full-show/season Holding views.
- Separate default-off consent for whole-title Removal deletion and expired staged-season deletion.
- Bottleneck diagnostics, per-title details, and an MCP server with approval-gated action
  requests, a forced-preview scan, and an auditor-local protection list.
- Opt-in folder moves on NFS, and an option to skip Jellyfin users without library access.
- Admin **Forget this record** action for titles whose folder no longer exists.
- Alerts for pending operations and settings problems, with an optional scan summary.
- Next scan page, per-title history, and Review next steps, including future-dated files
  and a Jellyfin rescan button.
- Cleanup handles Jellyfin chapter exports and shows listed with no episodes.
- Opt-in weekly backups with a restore check, run after scheduled and manual live scans.
- Prometheus `/metrics`, deleted-size record, Grafana dashboard, and alert rules.
- Faster Overview and Review pages.

## Next priorities

1. Improve visibility of season actions skipped during preflight, including mount
   mismatches, episode monitoring overrides, and incomplete service observations.
   **Partially addressed:** `apply_season_plans` now records skipped season
   actions in `skipped_season_actions` (scan history `skipped_season_actions`)
   with stable reasons (`season_plan_blocked`, `no_season_choices`,
   `season_preflight_error`) plus `error_type`/app-internal `failure_sites`
   only — no exception message or private path — and **no change to what
   moves/deletes**; journal safety and session re-verification unchanged.
   **Also addressed:** a skipped season check now records a fixed `cause` (`app/season_skip_causes.py`: Sonarr
   or Jellyfin could not confirm the show, something changed during the check, a season in both folders, staged
   seasons not matching records, an unreadable layout, an occupied destination, unsafe settings, or a failed
   pre-delete check). Only the app's own constant messages are recognised; nothing else is stored. History
   rows and the Next scan page show the plain-language cause. Per-season preview rows are on Next scan.
2. Add clearer preview and integration/API representation of individual staged
   seasons. Current title-list widgets expose whole-title Holding records.
   **Partially addressed:** read-only `GET /api/v1/staged-seasons`
   (`app/tv_season_holding.holding_seasons`) returns individual staged seasons
   per title (`title`, `season`, staged/grace timestamps, `incomplete`),
   read-only `media_actions_authorized=false`, no scans/actions, no private
   paths, unknown state blocks (503), needs title details; still on top of
   `tv_season_review` read-only per-show preview; per-season preview rows in
   scan/title lists still open. **Next scan page:** a read-only "TV seasons the next scan could move"
   section (`app/upcoming_seasons.py`) lists seasons the next live scan could stage or return, using the
   same planner as Tracking Review. It lists shows with staged seasons or a Remove/Return mark by default;
   "check all TV shows" also checks Waiting and Keep shows for the `one-season` tag (a Jellyfin lookup per
   show, time-limited). A show that cannot be verified is listed as skipped, never guessed.
3. Interruption recovery for season deletion. **Addressed:** Operation Review can cancel, move
   what remains back to Holding, or record a completed deletion. It never deletes media; leftover
   non-video files are removed by hand.
4. Continue validating backup recovery, notification delivery, and scheduled/manual
   operations across supported deployment layouts. **Tested-rollout artifacts:**
   candidate acceptance `.github/workflows/json-worker.yml` (packaged entrypoint,
   recovery rehearsals, disposable testing), backup/restore-copy checks, saved
   notification delivery tests, `tests/test_action_limits.py`; **no production
   change**; see stage-4 checklist.
5. Extend first-run and upgrade coverage for the template-only Unraid deployment.
6. Consider higher action limits only after a separate tested rollout.
   **Current verified caps (unchanged):** `MAX_ACTIONS_PER_RUN` `1..10` (default
   10; `validate_policy` rejects `0`/`11`/non-integer; `_days`; `config_store`
   `INTS`; `LIVE_CANARY_LOCKED_KEYS`; "maximum destructive actions"),
   per-library action `5`, per-library deletion `1`, total + orphan/season slots,
   `ENABLE_SEASON_PRUNING=false`, no direct filesystem delete; `tests/test_action_limits.py`.
   **No production raise here**; `AGENTS.md` "higher action limits only after a
   separate tested rollout"; safety invariants.

Also under consideration:

- Decide from the auditor instead of Jellyfin: add a title or season to Keep or Removal (and Restore/Keep
  for staged ones) from the Library, title and Leaving Soon pages. Requested by the owner 2026-12-09.
  Design constraints: admin-only with CSRF, a confirmation step, written through the auditor's own state
  or Jellyfin tags with a re-check under the worker lock, recorded in History, and approval-gated if it
  moves or deletes media. Protect (auditor-local list) already exists and is the first step.
  Owner also wants a **Remove** choice next to Keep in the Library Details dialog, including individual TV
  seasons (requested 2026-12-09). Remove moves media toward Removal, so it is approval-gated like other
  move/delete actions (request, then approve on Action requests), never a one-click direct move.
  Jellyfin metadata tags and favorites must keep working alongside this, because family members decide
  that way (Jellyfin heart = Keep). Auditor decisions add a second path; they never replace the tags or
  favorites, and a conflict between them resolves to the safer outcome (Keep).

- A Jellyfin "Leaving Soon" view for family accounts.
- Faster title rendering on Overview and Review.
- Draining a Removal backlog faster, which needs its own tested rollout.

Not yet verified in a live install: the Grafana dashboard and Prometheus rules.

Roadmap items are proposals rather than a delivery schedule. Deletion safeguards,
unknown-state handling, persistent clocks, and disposable testing remain release
requirements.
