"""Folder "Nonprod Services" (Menthra non-prod's "Menthra Services" folder, ported 2026-12-23).

  services()         Services (non-prod)          uid nonprod-services   the relay's Dashboard link opens it
  alerts_overview()  Alerts overview (non-prod)   uid nonprod-alerts-overview
  errors()           Errors explorer (non-prod)   uid nonprod-errors

aauti vs Menthra: the apps export no HTTP metrics (Menthra: OpenTelemetry), so HTTP panels read Traefik
(platform-nonprod only: copilot sandbox, vault, livekit). Log level is Loki's detected_level (Menthra: per-app
level / severity labels). The relay's log is in the hub tenant: its row reads "Loki" / "Mimir" (all tenants).
"""
from common import (B, CE, CL, HUB, LOKI, LOKI_ALL, MIMIR, MIMIR_ALL, NONPROD_ALERTS, RUNBOOKS, S, L, P, alertlist,
                    bars, board, col, env_var, grid, logs, ns_var, cluster_var, rollouts, scope_vars, stat, textbox,
                    timeline)

ERR = 'detected_level=~"error|fatal|critical"'
WARN = 'detected_level=~"warn|warning"'
APP_LOGS = f'{{{S}, log_type!="k8s-event"}}'
RELAY_LOG = f'{{cluster="{HUB}", namespace="grafana", container="relay", pod=~"grafana-relay-[a-z0-9]+-[a-z0-9]+"}}'


def services():
    b = B()
    b.note("**Every workload of the selected clusters / environments.** Pick a **Namespace** for its pods below. "
           "The alert e-mails' and Teams cards' **Dashboard** button opens this board with cluster / environment / "
           "namespace set. More: [Alerts overview](/d/nonprod-alerts-overview) · [Errors explorer](/d/nonprod-errors) · "
           "[Workloads & rollouts](/d/nonprod-workloads) · [What changed](/d/nonprod-devops-events).")
    b.row("Health")
    for t, e, th, base, d in [
        ("Deployments down", f'count((sum by (cluster, namespace, deployment) (kube_deployment_status_replicas_available{{{S}}}) == 0) '
                             f'and on (cluster, namespace, deployment) (sum by (cluster, namespace, deployment) (kube_deployment_spec_replicas{{{S}}}) > 0))',
         [(1, "red")], "green", "Deployments with no available pod while not scaled to 0."),
        ("Pods not ready", f'count((sum by (cluster, namespace, pod) (kube_pod_status_ready{{{S}, condition="false"}}) > 0) '
                           f'and on (cluster, namespace, pod) (sum by (cluster, namespace, pod) (kube_pod_status_phase{{{S}, phase="Running"}}) > 0))',
         [(1, "orange")], "green", "Running pods failing their readiness probe."),
        ("Pods Pending", f'count(sum by (cluster, namespace, pod) (kube_pod_status_phase{{{S}, phase="Pending"}}) > 0)',
         [(1, "orange")], "green", "Pods that can't be scheduled or can't pull their image."),
        ("Restarts (1h)", f'sum(increase(kube_pod_container_status_restarts_total{{{S}}}[1h]))', [(1, "orange"), (10, "red")],
         "green", "Container restarts in the last hour."),
        ("HPAs at maximum", f'count(sum by (cluster, namespace, horizontalpodautoscaler) (kube_horizontalpodautoscaler_status_current_replicas{{{S}}}) '
                            f'>= on (cluster, namespace, horizontalpodautoscaler) sum by (cluster, namespace, horizontalpodautoscaler) '
                            f'(kube_horizontalpodautoscaler_spec_max_replicas{{{S}}}))',
         [(1, "orange")], "green", "Autoscalers at their maximum (platform-nonprod has many by design: max 2, or min = max)."),
        ("Error log lines (1h)", f'sum(count_over_time({APP_LOGS} | {ERR} [1h]))', [(100, "orange"), (1000, "red")], "green",
         "Lines Loki detected as error / fatal / critical."),
        ("Pods running", f'count(sum by (cluster, namespace, pod) (kube_pod_status_phase{{{S}, phase="Running"}}) > 0)', (), "blue", ""),
        ("Firing alerts", 'ALERTS', (), "blue", ""),
    ]:
        if t == "Firing alerts":
            b.put(alertlist("Firing alerts", NONPROD_ALERTS, ("firing",), view="stat"), 3, 4)
            continue
        b.kpi(t, e, th=th, base=base, desc=d, decimals=0, ds=LOKI if "log" in t else MIMIR)

    by = "sum by (cluster, namespace)"
    q = [P(f'{by} (kube_deployment_spec_replicas{{{S}}})'), P(f'{by} (kube_deployment_status_replicas_available{{{S}}})'),
         P(f'{by} (increase(kube_pod_container_status_restarts_total{{{S}}}[1h]))'),
         P(f'{by} (rate(container_cpu_usage_seconds_total{{{S}, container!=""}}[5m]))'),
         P(f'max by (cluster, namespace) (max by (cluster, namespace, pod, container) (container_memory_working_set_bytes{{{S}, container!=""}}) '
           f'/ on (cluster, namespace, pod, container) group_left () max by (cluster, namespace, pod, container) '
           f'(kube_pod_container_resource_limits{{{S}, resource="memory"}}))'),
         P(f'{by} (kube_horizontalpodautoscaler_status_current_replicas{{{S}}})'),
         P(f'{by} (kube_horizontalpodautoscaler_spec_max_replicas{{{S}}})')]
    b.put(grid("Namespaces", q, ["cluster", "namespace"], h=11, sort="Restarts (1h)",
               rename={"Value #A": "Desired", "Value #B": "Available", "Value #C": "Restarts (1h)", "Value #D": "CPU (cores)",
                       "Value #E": "Memory (max % of limit)", "Value #F": "HPA replicas", "Value #G": "HPA max"},
               cols=[col("Restarts (1h)", cell="color-background", th=[(1, "orange"), (5, "red")], decimals=0),
                     col("Memory (max % of limit)", "percentunit", "color-background", th=[(0.8, "orange"), (0.9, "red")]),
                     col("CPU (cores)", decimals=3)],
               desc="One row per namespace. Red: restarts, memory near its limit. Pick it as Namespace above for its pods."), 24, 11)
    b.put(alertlist("Firing / pending alerts", NONPROD_ALERTS, ("firing", "pending", "error")), 12, 9)
    tr = 'cluster=~"${cluster}"'
    b.graph("HTTP requests/s by Traefik service (platform-nonprod)",
            [P(f'sum by (service) (rate(traefik_service_requests_total{{{tr}}}[5m]))', "{{service}}")], w=12, h=9, unit="reqps",
            desc="Only what Traefik serves (copilot sandbox, vault, livekit). Apps behind the GKE Gateway export no HTTP metrics.")

    b.row("Namespace: ${namespace}")
    b.graph("CPU per pod (cores) vs request / limit", [
        P(f'sum by (pod) (rate(container_cpu_usage_seconds_total{{{S}, container!=""}}[5m]))', "{{pod}}"),
        P(f'max(sum by (pod) (kube_pod_container_resource_requests{{{S}, resource="cpu"}}))', "requested"),
        P(f'max(sum by (pod) (kube_pod_container_resource_limits{{{S}, resource="cpu"}}))', "limit")],
        w=8, lines=["requested", "limit"], desc="Requested / limit: the largest pod's.")
    b.graph("Memory per pod vs limit", [
        P(f'sum by (pod) (container_memory_working_set_bytes{{{S}, container!=""}})', "{{pod}}"),
        P(f'max(sum by (pod) (kube_pod_container_resource_requests{{{S}, resource="memory"}}))', "requested"),
        P(f'max(sum by (pod) (kube_pod_container_resource_limits{{{S}, resource="memory"}}))', "limit")],
        w=8, unit="bytes", lines=["requested", "limit"], desc="Alert Container memory near limit: above 90% of the limit.")
    b.graph("Replicas", [
        P(f'sum by (deployment) (kube_deployment_spec_replicas{{{S}}})', "{{deployment}} desired"),
        P(f'sum by (deployment) (kube_deployment_status_replicas_available{{{S}}})', "{{deployment}} available"),
        P(f'sum by (horizontalpodautoscaler) (kube_horizontalpodautoscaler_spec_max_replicas{{{S}}})', "{{horizontalpodautoscaler}} HPA max")],
        w=8)
    b.put(bars("Container restarts (per 10 minutes)",
               [P(f'sum by (pod) (increase(kube_pod_container_status_restarts_total{{{S}}}[10m])) > 0', "{{pod}}")], interval="10m"), 12, 7)
    b.graph("Network received / sent", [
        P(f'sum(rate(container_network_receive_bytes_total{{{S}}}[5m]))', "received"),
        P(f'sum(rate(container_network_transmit_bytes_total{{{S}}}[5m]))', "sent")], w=12, h=7, unit="Bps")

    b.row("Logs")
    b.put(bars("Error log lines per namespace", [L(f'sum by (namespace) (count_over_time({APP_LOGS} | {ERR} [$__auto]))', "{{namespace}}")],
               desc="Alert Error log spike (per namespace, app namespaces): above 50 per 5 minutes for 10 minutes."), 24, 7)
    b.put(logs("Errors and warnings", [L(f'{APP_LOGS} | detected_level=~"error|fatal|critical|warn|warning"')]), 24, 14)
    return board("nonprod-services", "Services (non-prod)", b, scope_vars(), "services.py", ["services"],
                 annos=[rollouts()])


def alerts_overview():
    f = '{tenant=~".+-nonprod", cluster=~"${cluster}", severity=~"${severity}"}'
    needs = ("firing", "pending", "noData", "error", "recovering")
    rpods = f'cluster="{HUB}", namespace="grafana", pod=~"grafana-relay-[a-z0-9]+-[a-z0-9]+"'
    cnt = lambda msg: f'sum(count_over_time({RELAY_LOG} |= `"msg": "{msg}` [$__range])) or vector(0)'
    b = B()
    b.note("Live state of every **non-prod** alert rule (the hand-written groups and the generated ones, folder *Alerts*). "
           "Non-prod alerts go through the **alert relay**: one e-mail thread per incident (the resolved e-mail is a reply "
           "in it) and, once Teams is set up, one Teams thread. If the relay itself is down or failing, Grafana e-mails the "
           "same people directly. Prod and hub alerts still go to ops@aauti.com.\n\n"
           "[Alert rules](/alerting/list?search=namespace:Alerts) · [Silences](/alerting/silences) · "
           f"[Runbooks]({RUNBOOKS}) · [Services](/d/nonprod-services) · [Relay](/d/nonprod-devops-relay) · "
           "[All tiers: Alerts overview](/dashboards/f/alerts/)", h=3)
    b.row("Summary (alert instances per state)")
    b.put(alertlist("Alert instances per state", f, needs + ("normal",), view="stat"), 24, 5)
    b.row("Needs attention")
    b.put(alertlist("Firing / pending / error", f, needs,
                    desc="Grouped by rule. Click an alert for its labels, value, summary and runbook."), 16, 12)
    b.put(alertlist("Critical only", '{tenant=~".+-nonprod", cluster=~"${cluster}", severity="critical"}', needs), 8, 12)
    b.row("Alert relay (grafana-relay, hub)")
    b.kpi("Relay pods available", f'max(kube_deployment_status_replicas_available{{cluster="{HUB}", namespace="grafana", '
          f'deployment="grafana-relay"}}) or vector(0)', base="red", th=[(1, "green")], decimals=0, ds=MIMIR_ALL,
          desc="0: non-prod alerts are not getting out (alert Alert relay down, sent directly).")
    b.kpi("E-mails sent", cnt("sent"), base="green", decimals=0, ds=LOKI_ALL)
    b.kpi("E-mail failures", cnt("send failed"), th=[(1, "red")], decimals=0, ds=LOKI_ALL,
          desc="Office 365 refused or timed out; Grafana retries.")
    b.kpi("Teams posts", cnt("teams posted"), base="blue", decimals=0, ds=LOKI_ALL, desc="0 while Teams is off.")
    b.kpi("Teams failures", cnt("teams failed"), th=[(1, "orange")], decimals=0, ds=LOKI_ALL)
    b.kpi("Rejected requests", cnt("rejected"), th=[(1, "orange")], decimals=0, ds=LOKI_ALL,
          desc="Calls without the right token (not from Grafana).")
    b.kpi("Relay restarts", f'sum(increase(kube_pod_container_status_restarts_total{{{rpods}}}[$__range])) or vector(0)',
          th=[(1, "orange")], decimals=0, ds=MIMIR_ALL)
    b.kpi("State disk used", f'max(kubelet_volume_stats_used_bytes{{cluster="{HUB}", persistentvolumeclaim="grafana-relay-state"}} / '
          f'kubelet_volume_stats_capacity_bytes{{cluster="{HUB}", persistentvolumeclaim="grafana-relay-state"}})',
          unit="percentunit", th=[(0.7, "orange"), (0.85, "red")], decimals=1, ds=MIMIR_ALL, no_value="-")
    sev = {"name": "severity", "label": "Severity", "type": "custom", "query": "critical,warning", "includeAll": True,
           "allValue": ".*", "multi": False, "current": {"text": "All", "value": "$__all"},
           "options": [{"text": v, "value": v, "selected": False} for v in ("critical", "warning")]}
    return board("nonprod-alerts-overview", "Alerts overview (non-prod)", b, [cluster_var(), sev], "services.py",
                 ["alerts"], refresh="30s", time_from="now-24h")


def errors():
    srch = ' |~ "(?i)${search}"'
    e = f'{APP_LOGS} | {ERR}'
    w = f'{APP_LOGS} | {WARN}'
    cnt = lambda sel, by, rng="$__auto": f'sum by ({by}) (count_over_time({sel} [{rng}]))'
    # The message without a leading timestamp, cut to 120 characters: repeated messages group together.
    msg = ('| regexp `^(?:\\S*\\d{2}:\\d{2}:\\d{2}\\S*\\s+)?(?:\\[?[A-Za-z]+\\]?:?\\s+)?(?P<message>.{1,120})`')
    b = B()
    b.note("**Which workload is failing, since when, and with what message?** Error / warning = the level Loki detected "
           "in the line (`detected_level`). Keep the time range short for the top-messages table. Purple marks = rollouts. "
           "Pods and rollouts: [Workloads & rollouts](/d/nonprod-workloads) · [What changed](/d/nonprod-devops-events).")
    b.kpi("Error lines", f'sum(count_over_time({e} [$__range])) or vector(0)', th=[(1, "orange"), (1000, "red")], decimals=0, ds=LOKI)
    b.kpi("Warning lines", f'sum(count_over_time({w} [$__range])) or vector(0)', base="blue", decimals=0, ds=LOKI)
    b.kpi("Namespaces with errors", f'count({cnt(e, "cluster, namespace", "$__range")})', th=[(1, "orange")], decimals=0, ds=LOKI)
    b.kpi("Containers with errors", f'count({cnt(e, "cluster, namespace, container", "$__range")})', th=[(1, "orange")],
          decimals=0, ds=LOKI)
    b.row("Over time")
    b.put(bars("Error lines by namespace", [L(cnt(e, "namespace"), "{{namespace}}")]), 12, 8)
    b.put(bars("Warning lines by namespace", [L(cnt(w, "namespace"), "{{namespace}}")]), 12, 8)
    b.row("Top errors (selected time range)")
    b.put(grid("Most frequent error messages", [L(f'topk(25, sum by (namespace, container, message) (count_over_time({e} {msg} [$__range])))',
                                                 instant=True)], ["namespace", "container", "message"], w=16, h=12,
               sort="Count", rename={"Value": "Count"},
               cols=[col("Count", decimals=0, cell="color-background", th=[(10, "orange"), (100, "red")])],
               desc="The first 120 characters after the timestamp / level; messages with ids or addresses in them split "
                    "into several rows."), 16, 12)
    b.put(grid("Error lines per container", [L(f'topk(25, {cnt(e, "cluster, namespace, container", "$__range")})', instant=True)],
               ["cluster", "namespace", "container"], w=8, h=12, sort="Count", rename={"Value": "Count"},
               cols=[col("Count", decimals=0, cell="color-background", th=[(10, "orange"), (100, "red")])]), 8, 12)
    b.row("Log lines (Search box filters them)")
    b.put(logs("Errors", [L(e + srch)]), 12, 14)
    b.put(logs("Warnings", [L(w + srch)]), 12, 14)
    return board("nonprod-errors", "Errors explorer (non-prod)", b, scope_vars() + [textbox("search", "Search")],
                 "services.py", ["errors"], annos=[rollouts()], time_from="now-3h")
