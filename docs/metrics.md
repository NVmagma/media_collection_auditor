# Metrics and probes

`GET /metrics` returns Prometheus text. It needs the read-only integration token
(`INTEGRATION_API_TOKEN`) as a Bearer token and is off when no token is set. It reads saved
files only and contains library names and counts, never titles or paths.

```yaml
scrape_configs:
  - job_name: media-auditor
    authorization:
      credentials_file: /etc/prometheus/secrets/auditor-token
    static_configs:
      - targets: ['media-auditor:8080']
```

Use `GET /health` (no sign-in) for Kubernetes liveness and readiness probes. Do not probe
`/metrics`: a blocked or unreadable auditor should be reported, not restarted.

Useful alerts: `auditor_execution_blocked == 1`, `auditor_last_scan_success == 0`, and
`time() - auditor_last_scan_timestamp_seconds > 129600`.
