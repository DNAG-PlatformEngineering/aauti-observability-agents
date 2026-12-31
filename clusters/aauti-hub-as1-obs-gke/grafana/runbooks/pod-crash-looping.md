# Pod crash looping

Severity: **warning**. Rule file: the hand-written `alerting/<tenant>.yaml` (media-nonprod, jitsi-nonprod, platform-nonprod; the prod files have the same rule). Grafana: https://grafana.aauti.ai, folder *Alerts*. Dashboards: folders *Nonprod Services* / *Nonprod DevOps*, and the cluster's own folder.

Clusters (kubectl contexts; the control planes only accept the office IP, so use the office network / VPN):

| Tenant | Context |
|---|---|
| media-nonprod | `gke_aauti-media-nonprod_asia-south1-a_aauti-media-nonprod-as1-gke` |
| jitsi-nonprod | `gke_aauti-jitsi-noprod_asia-south1-a_aauti-jitsi-nonprod-gke` |
| platform-nonprod | `gke_aauti-platform-noprod_asia-south1-a_aauti-platform-nonprod-as1-gke` |

Namespaces are `<app>-<env>` (env = dev, qa, demo, sandbox); the alert's Cluster / Environment / Namespace lines tell you where to look.

## What fired

A container has been in `CrashLoopBackOff` for 5 minutes: it starts, exits, and Kubernetes waits longer before each retry. It is not serving.

## First steps

1. `kubectl -n <namespace> logs <pod> -c <container> --previous`: the log of the run that crashed.
2. `kubectl -n <namespace> describe pod <pod>`: *Last State* (exit code, reason: `Error`, `OOMKilled`), probe failures in *Events*.
3. A new image just rolled out (ArgoCD)? Roll back there if the new version is broken; a missing ConfigMap / Secret key also crashes at start.
