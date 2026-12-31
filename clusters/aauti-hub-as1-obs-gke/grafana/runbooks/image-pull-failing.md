# Image pull failing

Severity: **warning**. Rule file: the hand-written `alerting/<tenant>.yaml` (media-nonprod, jitsi-nonprod, platform-nonprod; the prod files have the same rule). Grafana: https://grafana.aauti.ai, folder *Alerts*. Dashboards: folders *Nonprod Services* / *Nonprod DevOps*, and the cluster's own folder.

Clusters (kubectl contexts; the control planes only accept the office IP, so use the office network / VPN):

| Tenant | Context |
|---|---|
| media-nonprod | `gke_aauti-media-nonprod_asia-south1-a_aauti-media-nonprod-as1-gke` |
| jitsi-nonprod | `gke_aauti-jitsi-noprod_asia-south1-a_aauti-jitsi-nonprod-gke` |
| platform-nonprod | `gke_aauti-platform-noprod_asia-south1-a_aauti-platform-nonprod-as1-gke` |

Namespaces are `<app>-<env>` (env = dev, qa, demo, sandbox); the alert's Cluster / Environment / Namespace lines tell you where to look.

## What fired

A container can't start because its image can't be pulled (`ImagePullBackOff`, `ErrImagePull`, `InvalidImageName`).

## First steps

1. `kubectl -n <namespace> describe pod <pod>`: the *Events* say why (not found, unauthorized, timeout).
2. Wrong tag: compare the image in the Deployment with what the pipeline pushed to Artifact Registry (`asia-south1-docker.pkg.dev/...`).
3. Unauthorized: the node service account needs `roles/artifactregistry.reader` on the registry's project.
