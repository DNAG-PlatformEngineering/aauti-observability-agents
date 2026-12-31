# Error log spike

Severity: **warning**. Rule file: the hand-written `alerting/<tenant>.yaml` (media-nonprod, jitsi-nonprod, platform-nonprod; the prod files have the same rule). Grafana: https://grafana.aauti.ai, folder *Alerts*. Dashboards: folders *Nonprod Services* / *Nonprod DevOps*, and the cluster's own folder.

Clusters (kubectl contexts; the control planes only accept the office IP, so use the office network / VPN):

| Tenant | Context |
|---|---|
| media-nonprod | `gke_aauti-media-nonprod_asia-south1-a_aauti-media-nonprod-as1-gke` |
| jitsi-nonprod | `gke_aauti-jitsi-noprod_asia-south1-a_aauti-jitsi-nonprod-gke` |
| platform-nonprod | `gke_aauti-platform-noprod_asia-south1-a_aauti-platform-nonprod-as1-gke` |

Namespaces are `<app>-<env>` (env = dev, qa, demo, sandbox); the alert's Cluster / Environment / Namespace lines tell you where to look.

## What fired

A namespace logged more than 50 error / fatal / critical lines in 5 minutes, for 10 minutes.

## First steps

1. Grafana Explore, Loki: `{cluster="<cluster>", namespace="<namespace>"} | detected_level=~"error|fatal|critical"`.
2. One message repeated (a downstream down, a bad config) or many different ones (a bad release)?
3. Some errors are normal in non-prod: the rule fires on spikes.
