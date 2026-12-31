# Runbooks

One page per alert rule of the aauti non-prod clusters (media-nonprod, jitsi-nonprod, platform-nonprod) in
Grafana's folder *Alerts* (https://grafana.aauti.ai). Added 2026-12-23 (Menthra non-prod / Zorvi-Monitoring pattern).

- Generated rules (`alerting/nonprod-generated.yaml`, from `alerting-gen/generate.py` + `thresholds.yaml`) carry a
  `runbook_url` to their page here. A new generated rule needs a page with the rule's slug as file name
  (generate.py refuses to write the rules otherwise).
- The hand-written rules (`alerting/<tenant>.yaml`) are left as they are; the alert relay finds their page by
  the alert's title through `titles.json` (deploy.ps1 passes it to the relay as RUNBOOK_TITLES). A new
  hand-written non-prod rule needs a page and a line in `titles.json`.
- Links point at GitHub `main`: a new or changed page is live there once it is pushed.
