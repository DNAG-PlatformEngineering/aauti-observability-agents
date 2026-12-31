# Metrics stopped arriving

Severity: **critical**. Rule file: the hand-written `alerting/<tenant>.yaml` (media-nonprod, jitsi-nonprod, platform-nonprod; the prod files have the same rule). Grafana: https://grafana.aauti.ai, folder *Alerts*. Dashboards: folders *Nonprod Services* / *Nonprod DevOps*, and the cluster's own folder.

Clusters (kubectl contexts; the control planes only accept the office IP, so use the office network / VPN):

| Tenant | Context |
|---|---|
| media-nonprod | `gke_aauti-media-nonprod_asia-south1-a_aauti-media-nonprod-as1-gke` |
| jitsi-nonprod | `gke_aauti-jitsi-noprod_asia-south1-a_aauti-jitsi-nonprod-gke` |
| platform-nonprod | `gke_aauti-platform-noprod_asia-south1-a_aauti-platform-nonprod-as1-gke` |

Namespaces are `<app>-<env>` (env = dev, qa, demo, sandbox); the alert's Cluster / Environment / Namespace lines tell you where to look.

## What fired

No kubelet metrics from the cluster have reached the hub for 10 minutes: the agent is down or can't reach the hub. Every metric rule for that cluster is blind.

## First steps

1. `kubectl -n observability-agent-<tenant without dash> get pods` (e.g. `observability-agent-medianonprod`): Alloy running?
2. Run the cluster's `observability-agent/verify.ps1`: private path, TLS, password, data in Grafana.
3. Hub side: `kubectl -n observability get pods` on aauti-hub-as1-obs-gke (gateway, Mimir distributor).
