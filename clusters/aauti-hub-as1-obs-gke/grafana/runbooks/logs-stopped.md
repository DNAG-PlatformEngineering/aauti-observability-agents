# Logs stopped arriving

Severity: **critical**. Rule file: the hand-written `alerting/<tenant>.yaml` (media-nonprod, jitsi-nonprod, platform-nonprod; the prod files have the same rule). Grafana: https://grafana.aauti.ai, folder *Alerts*. Dashboards: folders *Nonprod Services* / *Nonprod DevOps*, and the cluster's own folder.

Clusters (kubectl contexts; the control planes only accept the office IP, so use the office network / VPN):

| Tenant | Context |
|---|---|
| media-nonprod | `gke_aauti-media-nonprod_asia-south1-a_aauti-media-nonprod-as1-gke` |
| jitsi-nonprod | `gke_aauti-jitsi-noprod_asia-south1-a_aauti-jitsi-nonprod-gke` |
| platform-nonprod | `gke_aauti-platform-noprod_asia-south1-a_aauti-platform-nonprod-as1-gke` |

Namespaces are `<app>-<env>` (env = dev, qa, demo, sandbox); the alert's Cluster / Environment / Namespace lines tell you where to look.

## What fired

No log lines from the cluster have reached the hub for 10 minutes: the agent is down or can't reach the hub.

## First steps

1. Same as *Metrics stopped arriving*: the agent's pods, then `observability-agent/verify.ps1`.
2. Only logs missing (metrics fine)? Check Alloy's log for `loki.write` errors (429 = tenant limit, 400 = old lines).
