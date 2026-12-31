# HPA at max replicas

Severity: **warning**. Rule file: the hand-written `alerting/<tenant>.yaml` (media-nonprod, jitsi-nonprod, platform-nonprod; the prod files have the same rule). Grafana: https://grafana.aauti.ai, folder *Alerts*. Dashboards: folders *Nonprod Services* / *Nonprod DevOps*, and the cluster's own folder.

Clusters (kubectl contexts; the control planes only accept the office IP, so use the office network / VPN):

| Tenant | Context |
|---|---|
| media-nonprod | `gke_aauti-media-nonprod_asia-south1-a_aauti-media-nonprod-as1-gke` |
| jitsi-nonprod | `gke_aauti-jitsi-noprod_asia-south1-a_aauti-jitsi-nonprod-gke` |
| platform-nonprod | `gke_aauti-platform-noprod_asia-south1-a_aauti-platform-nonprod-as1-gke` |

Namespaces are `<app>-<env>` (env = dev, qa, demo, sandbox); the alert's Cluster / Environment / Namespace lines tell you where to look.

## What fired

An autoscaler has been at its `maxReplicas` for 15 minutes (HPAs with min = max are skipped): it can't add capacity.

## First steps

1. `kubectl -n <namespace> describe hpa <hpa>`: each metric's current value against its target, and *Conditions*.
2. Real load (traffic, CPU rising), or a target below the app's normal use (e.g. memory: a pod's idle footprint above 70% of its request keeps it at max for good)?
3. Raise `maxReplicas`, raise the request / target, or fix the usage. In non-prod a low max is often deliberate (cost).

## Notes

platform-nonprod has no such rule (19 of its 44 HPAs sit at max permanently). Example (prod, 2026-12): aauti-marketplace was at 5/5 for weeks because pods use ~450 MiB against a 512Mi request with a 70% memory target.
