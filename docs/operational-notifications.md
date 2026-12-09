# Operational notifications

Use **Settings → Notifications** to configure Discord, ntfy, or a JSON webhook.
Enable `NOTIFY_OPERATIONAL_FAILURES` to receive alerts when a scheduled or manual
scan fails or returns an uncertain result. The option defaults to false. Alerts
in Dry Run also require `NOTIFY_ON_DRY_RUN=true`.

| Event | When |
|---|---|
| `operation_review_required` | A scan left an operation pending, or one is waiting when the app starts. |
| `scan_blocked_or_uncertain` | A scan failed or was blocked without a pending operation. |
| `settings_review_required` | The schedule can no longer be read from settings that loaded earlier. |
| `backup_failed` | The opt-in weekly backup or its restore check failed. |
| `scan_summary` | Opt-in with `NOTIFY_SCAN_SUMMARY=true`: counts after a live scan that moved or deleted something. |

A completed scan re-arms all three problem alerts.

## Weekly family message

For household members who only use Jellyfin. Create a webhook in a Discord channel they can
read, save it as **Family Discord Webhook**, and turn on **Weekly Family Leaving Soon Message**.
On Fridays, after a completed live daily scan, it lists the titles in Holding with the date each
one leaves Leaving Soon and how to keep it. Nothing is sent in Dry Run or when nothing is leaving.

- It includes title names, so they are stored by Discord. It never carries alerts, paths or usernames.
- Titles on the auditor's protection list are left out. Staged TV seasons are listed only while season deletion is on, since otherwise they stay.
  A favorite on the show in the main TV library blocks deletion of its seasons; one on the
  Leaving Soon copy does not count, and the message says so.
- One attempt per Friday. A failed or skipped Friday scan means no message that week.
- **Send Family message test** posts the current list right away, marked as a test.

## Test saved delivery

Apply settings first, then use the destination's test button. Each click sends one
labelled test even if automatic alerts are disabled. A successful response means
the receiver accepted the request; confirm arrival in the channel or receiver.
Webhooks and ntfy credentials are secrets and should stay in private deployment
configuration or saved settings.

## Payload and delivery behavior

Messages carry a fixed event code/description, timestamp, preview flag, and
`media_actions_authorized=false`. They omit media titles, usernames, paths, raw
exceptions, and credentials. Discord mentions are disabled. ntfy optionally uses
a Bearer token. Custom webhooks receive versioned JSON.

Destinations use bounded timeouts, disabled environment proxies, no redirects,
and no automatic retry. One attempt is made per event/destination incident in the
current process, including failed or uncertain deliveries. A completed scan rearms
the scan incident. Restarting the worker resets this in-memory suppression.
Notification failures do not change scan results or clear pending operations.

Settings that have never loaded name no destination, so those startup failures still need\nthe container logs. Legacy audit-digest settings remain present, but the
serialized worker's automatic path does not deliver the legacy per-title leaving-soon
digest. Use the dashboard/API for those lists.

## Disposable delivery test

From a committed Linux checkout, run:

```bash
bash scripts/operational_notifications_lab.sh /path/to/existing/lab-parent
```

The lab uses new files and a new container, with loopback receivers for all three
formats. It checks suppression, failed delivery, redirect refusal, and incident
rearming. It uses no production appdata/media, service credentials, published
ports, or real notification destinations.
