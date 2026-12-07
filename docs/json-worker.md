# JSON worker operations

The runtime starts `python -B -m app.main` with `AUDITOR_WORKER_MODE=json_serialized`.
Tracking is stored in
`/app/logs/auditor_state.json`; saved web settings use
`/app/logs/auditor_config.json`. Scan history defaults to
`/app/logs/audit_history.jsonl`. Appdata must remain persistent across updates.
See [installation](installation.md) for the current runtime image and mounts.

## Scheduling and action limits

Daily scans use `DAILY_RUN_TIME` and `DAILY_RUN_TIMEZONE`, falling back to `TZ`.
The default daily time is 02:00. Set an explicit time zone to avoid surprises.
Manual live scans require confirmation, share a 15-minute cooldown with scheduled
live scans, and cannot overlap. Applying settings does not start a scan.
`RUN_INTERVAL_HOURS` is a legacy setting and does not control this worker's daily
schedule.

Each live scan allows five actions per library and ten overall, with a lower total
configurable through `MAX_ACTIONS_PER_RUN`. Whole-title deletion permits at most
one title per library per scan. Season retention moves one season per show per
scan; season deletion permits at most one season per scan. All share the remaining
action budget. Large collections are scanned beyond the dashboard's display
limits, subject to bounded inventory and request limits.

A Dry Run reads state, files, and services and returns proposals. It performs no
media writes and does not persist discovery clocks. A live scan records eligible
discovery/content-clock changes before executing verified actions.

## Whole-title lifecycle

Waiting titles can move to Holding or Keep. Holding titles can move to Removal
or Keep. `keep`, `keep-forever`, `not-at-all`, and configured favorites influence
those decisions. Every action repeats current protection and Arr identity checks.
Missing or conflicting service information blocks the affected action. Missing
Arr records are skipped and can be reviewed through [existing-folder imports](arr-existing-import.md).

[Removal deletion](removal-deletion.md), [season retention/deletion](tv-season-retention.md),
and [metadata quarantine](orphan-metadata-quarantine.md) have separate policies and
opt-ins. Cross-filesystem copy fallback and the old direct season-pruning switch
remain unsupported. Whole-show actions pause while that show has staged seasons.

## State and interruptions

One nonblocking writer lock covers a live scan. Atomic JSON checkpoints preserve
unknown fields and unrelated lifecycle clocks. Missing/corrupt tracking or saved
settings pause scanning. A durable operation journal is saved before media or
remote mutations; uncertain operations remain pending and are never replayed
automatically. See [Operation recovery](arr-intent-recovery.md).

Saved settings are configured through the WebUI; old template variables remain a migration fallback. Settings apply
atomically for the next scan. Deletion consent is stored separately from the
boolean setting, so an environment flag alone cannot authorize deletion.

## Progress and results

The dashboard polls run status every five seconds. It shows the active phase,
Movies/TV during service collection, processed title checks, total inventory when
known, and elapsed time. A slow request can leave the checked count unchanged.
Progress is process-local and does not claim completion or current inventory
freshness. A restart clears live progress while preserving saved history.

History and Activity Logs distinguish proposals, skipped actions, verified
completions, and uncertain results. Activity summaries include completed season
moves/deletions when recorded. Per-title season actions are not yet represented
as full detail rows in the whole-title results browser.

**Activity Logs → Browse scan results** searches and filters retained attempts
with 25-row pages. New attempts retain whole-title decisions in bounded 100-row
chunks. Older attempts may have only the first 100 display rows and show a partial
history notice. The browser covers the most recent 100 retained attempts. Missing
counts remain unknown, and a historical result does not certify current disk state.

## Maintenance

Create a [private backup](browser-backups.md) before maintenance. It preserves
tracking and saved settings, including pending intents and unknown fields; media,
scan-history files, and any legacy template-only settings need their own backup strategy.

For image updates, retain current appdata/media mounts and review saved schedule,
mode, and deletion consent. Never initialize an existing appdata directory or run
two writers against it. [Installation and updates](installation.md) covers the
`:stable` tag and the native-filesystem requirements.

## TV retention and content dates

A verified `keep`, `keep-forever`, or enabled favorite can select a TV show for
Keep even when its files have future modification dates. The move still needs
fresh protection, an exact Sonarr source, unchanged contents, and a valid saved
clock. It does not rewrite file dates. Future content dates continue to block
aging moves toward Holding and do not approve deletion.

Scans and the Library view ignore `.nfs*` files, which an NFS client leaves behind when a file is
deleted while still open. The Library view omits `.deletedByTMM` housekeeping folders and folders verified
to contain only metadata. This does not remove files or change tracking. Unknown
or unreadable contents stay visible; Cleanup Review and tracking coverage remain
separate from the filtered Library view.

## Moving folders on NFS

Folder moves use a Linux no-replace rename (`renameat2` with `RENAME_NOREPLACE`) so a
move can never overwrite anything. NFS does not support that flag, so on an NFS mount
every move stops with "Atomic no-replace rename unsupported" and leaves a pending
intent to cancel on the recovery page.

Turn on **Allow Folder Moves on NFS** in Settings (Safety), or set
`ALLOW_NFS_DIRECTORY_RENAME=true` in the container environment, to allow a narrow
fallback. The saved setting is kept with your other settings, so it survives image updates. It is off by default and applies only to directories. The destination must be
absent immediately before a plain rename, and a directory rename cannot replace a folder
with contents or a file. The remaining gap is an empty folder created at the destination
in the instant between the check and the rename. Files and symlinks are never moved this
way. 
## Jellyfin users without library access

Before a title can move or be deleted, every Jellyfin user must be able to see it. The
auditor reads each user's favorite, watched and tag state, and any one of them can
protect a title. A title that some user cannot see is held back (`jellyfin_unavailable`).
This matters for libraries such as Movies Removal when only some users are allowed to
open them.

Turn on **Ignore Jellyfin Users Without Library Access** in Settings (Safety) to skip
only users whom Jellyfin's own settings deny access to the library holding the title.
That means "Enable access to all libraries" is off and the library is not in their list, or
the library is in their blocked folders. Everything else still blocks: a user who has
access but cannot see the title (for example because of a blocked tag), an unreadable
policy, or a library that cannot be identified from its folder paths.

The trade-off: a skipped user's earlier favorite or watched mark for that title is not
considered, because the auditor cannot read it. Users who can see the title are always
counted. The option is off by default and applies to scans and to the final check before a
move or deletion.

## Forgetting a tracking record with no folder

The Review screen's Collection health list shows "tracking record has no matching folder" for titles whose folder was deleted or renamed outside the auditor. Administrators get a **Forget this record** button on those rows. It removes only that stage's saved record. It never touches media, Radarr, Sonarr or Jellyfin, and it refuses (changing nothing) when Dry Run is on, an operation is pending, a lifecycle directory cannot be read, the record is gone, or a folder with that name (case-insensitive) exists in any stage directory. `.mk3d` files now count as video, so folders holding them are no longer reported as having no video.

## Deletion with leftover metadata

After Arr confirms a title is gone, a Removal folder that still holds only metadata (for example Jellyfin's `.chapters` images, `.nfo`, subtitles or posters, with no video) counts as a finished deletion. The auditor never deletes those leftovers itself; orphan cleanup handles them later. Any other leftover file keeps the deletion pending for review. When a recovery review fails, the page now states the reason for a fixed set of known causes, such as "Arr no longer has the title, but its folder still holds files other than metadata".

Recovery of an interrupted deletion compares stage directories by inode only. NFS device numbers change when a pod restarts, which previously made the review fail with "A lifecycle directory was replaced" after every rollout.

## Dashboard load time

The dashboard (`/`) and Review (`/review`) pages send a `Server-Timing` header and write a `Dashboard timing:` log line with the time spent in each part (`state`, `inventory`, `health`, `clocks`, `metadata_check`, `jellyfin_signals`, `decisions`, `history`, `render`). In browser dev tools, open the Network tab and the request's Timing panel to read it.

Jellyfin tags and favorites on these pages are refreshed in a background thread, so a page never waits for Jellyfin once a value exists. A value under 60 seconds old is used directly, one under 15 minutes old is shown while a refresh runs, and anything older (or a failed refresh) shows as unknown. The refresh asks Jellyfin for one library-wide list per media type plus each user's favorites, instead of the whole library for every user. These values are display only; scans and deletion use their own Jellyfin checks. The check that hides metadata-only folders is reused for 10 minutes while a folder is unchanged.

## Sign-in checks against Jellyfin

A signed-in Jellyfin user is verified against Jellyfin's `/Users/Me`. A good answer is reused for 30 seconds (a refusal for 5), so a page and its background polls make one Jellyfin request, not one each. A user who is disabled or loses administrator rights in Jellyfin loses access within about 30 seconds. Signing out clears the saved check. Local administrator sign-in does not call Jellyfin.

## Review screen fixes

Each Collection health item shows a next step. Titles the last scan held because Jellyfin
could not confirm protection are listed, and an administrator can ask Jellyfin to rescan its
libraries (once a minute, not while an auditor scan runs). A rescan never moves or deletes
media here; Jellyfin applies its own library rules.

## Title history page

`/title?library=&title=` (any signed-in user) shows a title's saved dates, time to the next
step, protection-list status and its last ten scan decisions. It reads saved files only.

## Next scan page

`/next-scan` lists titles whose timers will have run out by the next scheduled scan, those the
last scan held, and (for the first 20 deletion candidates) approximate folder size. It is an
estimate from saved dates. Administrators can add a title to the auditor protection list there.

## Review cleanups

Review lists the files whose future dates made the last scan skip a show, so their dates can be
corrected on the storage host; the auditor never changes them. Cleanup Review shows a next step
beside each folder without video.
