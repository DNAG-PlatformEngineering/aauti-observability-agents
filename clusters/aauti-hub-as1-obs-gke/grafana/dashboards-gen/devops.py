"""Folder "Nonprod DevOps" (Menthra non-prod's "Menthra DevOps" folder, ported 2026-12-23).

  cluster()      Cluster capacity        uid nonprod-devops-cluster
  workloads()    Workloads & rollouts    uid nonprod-workloads
  ha()           HA & zero downtime      uid nonprod-devops-ha
  rightsizing()  Right-sizing            uid nonprod-devops-rightsizing
  namespace()    Namespace resources     uid nonprod-devops-namespace
  datastores()   Datastores              uid nonprod-devops-datastores
  relay()        E-mail & Teams relay    uid nonprod-devops-relay
  events()       What changed            uid nonprod-devops-events
  jobs()         CronJobs                uid nonprod-devops-jobs
  monitoring()   Monitoring health       uid nonprod-devops-monitoring

aauti vs Menthra:
  * Node pool = the segment before the hash in the GKE node name (gke-<cluster>-<pool>-<hash>-<id>); no node labels.
  * node-exporter only on jitsi-nonprod: the per-node OS section is empty elsewhere.
  * HTTP = Traefik (platform-nonprod only); no menthra-api runtime / BullMQ / Faro / payment panels.
  * Kubernetes events are already in Loki ({log_type="k8s-event"}, logfmt lines) from the agents: no events collector.
  * Datastores = the StatefulSets (vault, qdrant, copilot-pg / redis, rtcstats-mongodb, ...) + the rtcstats MongoDB
    exporter (jitsi-nonprod); no PostgreSQL / Redis exporters.
  * The relay and Monitoring health read the hub: datasources "Mimir" / "Loki" (all tenants).
"""
from common import (B, CE, CL, HUB, LOKI, LOKI_ALL, MIMIR, MIMIR_ALL, NONPROD_ALERTS, RUNBOOKS, S, L, P, alertlist,
                    bars, board, cluster_var, col, env_var, grid, logs, ns_var, rollouts, scope_vars, textbox, timeline)

POOL = '"pool", "$1", "node", ".*-([a-z0-9]+)-[0-9a-f]{8}-[a-z0-9]{4}"'
EV = f'{{{S}, log_type="k8s-event"}}'
SRC = "devops.py"


def _b(uid, title, b, tmpl, tags, **k):
    d = board(uid, title, b, tmpl, SRC, ["devops"] + tags, **k)
    return d


# ================================================================ Cluster capacity
def cluster():
    b = B()
    node = f'{CL}, node=~".*-(${{pool}})-[0-9a-f]{{8}}-[a-z0-9]{{4}}"'
    run = f'max by (cluster, namespace, pod) (kube_pod_status_phase{{{CL}, phase=~"Pending|Running"}} == 1)'
    req = lambda r, by="": (f'sum{by} (kube_pod_container_resource_requests{{resource="{r}", {node}}} '
                            f'* on (cluster, namespace, pod) group_left () {run})')
    req_env = lambda r: (f'sum by (environment) (kube_pod_container_resource_requests{{resource="{r}", {node}}} '
                         f'* on (cluster, namespace, pod) group_left () {run})')
    alloc = lambda r, by="": f'sum{by} (kube_node_status_allocatable{{resource="{r}", {node}}})'
    cpu = lambda by="": f'sum{by} (rate(container_cpu_usage_seconds_total{{container!="", {node}}}[5m]))'
    mem = lambda by="": f'sum{by} (container_memory_working_set_bytes{{container!="", {node}}})'
    b.note("**Is there room for more pods?** Requested = what the scheduler reserves (a pod that doesn't fit stays Pending "
           "until the node pool autoscaler adds a node); used = real consumption. dev, qa, demo, sandbox and the shared "
           "namespaces run on the same nodes. **Node pool** = the pool in the GKE node name.")
    b.kpi("Nodes ready", f'sum(kube_node_status_condition{{condition="Ready", status="true", {node}}})', base="blue", decimals=0)
    b.kpi("Nodes with problems", f'count(kube_node_status_condition{{condition="Ready", status!="true", {node}}} == 1 or '
          f'kube_node_status_condition{{condition=~"MemoryPressure|DiskPressure|PIDPressure", status="true", {node}}} == 1) '
          f'or vector(0)', th=[(1, "red")], decimals=0, desc="Not Ready, or under memory / disk / PID pressure.")
    b.gauge("CPU requested", f'{req("cpu")} / {alloc("cpu")}', [(0.75, "orange"), (0.9, "red")],
            desc="CPU reserved by running / pending pods out of allocatable. Near 100%: new pods wait for a node.")
    b.gauge("Memory requested", f'{req("memory")} / {alloc("memory")}', [(0.75, "orange"), (0.9, "red")])
    b.gauge("CPU used", f'{cpu()} / {alloc("cpu")}', [(0.7, "orange"), (0.85, "red")])
    b.gauge("Memory used", f'{mem()} / {alloc("memory")}', [(0.75, "orange"), (0.9, "red")],
            desc="Working set (what the OOM killer looks at) out of allocatable.")
    b.gauge("Pod slots used", f'sum(kubelet_running_pods{{{node}}}) / {alloc("pods")}', [(0.8, "orange"), (0.9, "red")])
    b.kpi("Pods unschedulable", f'count(kube_pod_status_scheduled{{{CL}, condition="false"}} == 1) or vector(0)',
          th=[(1, "red")], decimals=0)

    b.row("Requested and used, over time")
    for name, r, unit, use in (("CPU", "cpu", "short", cpu), ("Memory", "memory", "bytes", mem)):
        b.graph(f"{name}: % of allocatable", [P(f'{req(r)} / {alloc(r)}', "requested"), P(f'{use()} / {alloc(r)}', "used")],
                w=8, unit="percentunit", hi=1, bands=[(0.75, "orange"), (0.9, "red")])
        b.graph(f"{name}: requested by environment" + (" (cores)" if r == "cpu" else ""),
                [P(req_env(r), "{{environment}}"), P(alloc(r), "allocatable")], w=8, unit=unit, stack=True, lines=["allocatable"])
        b.graph(f"{name}: used by environment" + (" (cores)" if r == "cpu" else ""),
                [P(use(" by (environment)"), "{{environment}}"), P(alloc(r), "allocatable")], w=8, unit=unit, stack=True,
                lines=["allocatable"])
    b.graph("Nodes by pool", [P(f'count by (cluster, pool) (label_replace(kube_node_info{{{node}}}, {POOL}))', "{{cluster}} / {{pool}}")],
            stack=True, desc="The node pool autoscaler adds nodes when pods don't fit and removes idle ones.")
    b.graph("Pod slots used", [P(f'sum by (cluster) (kubelet_running_pods{{{node}}}) / {alloc("pods", " by (cluster)")}', "{{cluster}}")],
            unit="percentunit", hi=1, bands=[(0.8, "orange"), (0.9, "red")])

    b.row("Nodes: requested vs allocatable")
    nb = " by (cluster, node)"
    b.put(grid("Per node", [
        P(f'max by (cluster, node) (kube_node_status_condition{{condition="Ready", status="true", {node}}})'),
        P(f'{req("cpu", nb)} / {alloc("cpu", nb)}'), P(req("cpu", nb)), P(alloc("cpu", nb)),
        P(f'{req("memory", nb)} / {alloc("memory", nb)}'), P(req("memory", nb)), P(alloc("memory", nb)),
        P(f'sum by (cluster, node) (kubelet_running_pods{{{node}}})')],
        ["cluster", "node"], sort="CPU requested %",
        rename={"Value #A": "Ready", "Value #B": "CPU requested %", "Value #C": "CPU requested", "Value #D": "CPU allocatable",
                "Value #E": "Memory requested %", "Value #F": "Memory requested", "Value #G": "Memory allocatable", "Value #H": "Pods"},
        cols=[col("Ready", cell="color-background", th=[(1, "green")], base="red", decimals=0),
              col("CPU requested %", "percentunit", "gauge", th=[(0.75, "orange"), (0.9, "red")], base="green"),
              col("Memory requested %", "percentunit", "gauge", th=[(0.75, "orange"), (0.9, "red")], base="green"),
              col("CPU requested", decimals=2), col("CPU allocatable", decimals=2),
              col("Memory requested", "bytes"), col("Memory allocatable", "bytes")]), 24, 11)

    b.row("Nodes: real use (node-exporter, jitsi-nonprod only)")
    ne = f'{CL}, job="integrations/node_exporter"'
    cpu_busy = f'1 - avg by (cluster, node) (rate(node_cpu_seconds_total{{{ne}, mode="idle"}}[5m]))'
    mem_used = f'max by (cluster, node) (1 - node_memory_MemAvailable_bytes{{{ne}}} / node_memory_MemTotal_bytes{{{ne}}})'
    disk_used = (f'max by (cluster, node) (1 - node_filesystem_avail_bytes{{{ne}, mountpoint="/"}} / '
                 f'node_filesystem_size_bytes{{{ne}, mountpoint="/"}})')
    load = (f'max by (cluster, node) (node_load5{{{ne}}}) / on (cluster, node) '
            f'count by (cluster, node) (node_cpu_seconds_total{{{ne}, mode="idle"}})')
    b.put(grid("Per node (operating system view)", [P(cpu_busy), P(mem_used), P(disk_used), P(load)], ["cluster", "node"],
               sort="Disk used", rename={"Value #A": "CPU busy", "Value #B": "Memory used", "Value #C": "Disk used", "Value #D": "Load / core"},
               cols=[col("CPU busy", "percentunit", "gauge", th=[(0.7, "orange"), (0.85, "red")], base="green"),
                     col("Memory used", "percentunit", "gauge", th=[(0.8, "orange"), (0.9, "red")], base="green"),
                     col("Disk used", "percentunit", "gauge", th=[(0.75, "orange"), (0.85, "red")], base="green"),
                     col("Load / core", decimals=2, cell="color-text", th=[(1, "orange"), (2, "red")], base="green")],
               desc="node-exporter runs only on jitsi-nonprod (media / platform: empty)."), 24, 10)

    b.row("Autoscalers (HPA)")
    hp = lambda m: f'max by (cluster, namespace, horizontalpodautoscaler) (kube_horizontalpodautoscaler_{m}{{{CL}}})'
    b.put(grid("HPAs", [P(hp("status_current_replicas")), P(hp("spec_min_replicas")), P(hp("spec_max_replicas")),
                        P(f'{hp("status_current_replicas")} / {hp("spec_max_replicas")}')],
               ["cluster", "namespace", "horizontalpodautoscaler"], sort="Of max",
               rename={"Value #A": "Replicas", "Value #B": "Min", "Value #C": "Max", "Value #D": "Of max", "horizontalpodautoscaler": "HPA"},
               cols=[col("Of max", "percentunit", "gauge", th=[(0.8, "orange"), (1, "red")], base="green")],
               desc="Of max 100%: the HPA can't add pods. On platform-nonprod many HPAs sit at max by design (max 2, or min = max)."), 24, 10)

    b.row("Scrape targets")
    b.kpi("Scrape targets down", f'count(up{{{CL}}} == 0) or vector(0)', w=4, th=[(1, "red")], decimals=0)
    b.kpi("Scrape targets up", f'count(up{{{CL}}} == 1)', w=4, base="blue", decimals=0)
    b.put(grid("Targets down (empty = all fine)", [P(f'max by (cluster, job, instance) (up{{{CL}}} == 0)')],
               ["cluster", "job", "instance"], cols=[col("Value", hidden=True)]), 16, 4)
    pool = {"name": "pool", "label": "Node pool", "type": "query", "datasource": MIMIR, "refresh": 2, "sort": 1,
            "query": {"query": f'label_values(kube_node_info{{{CL}}}, node)', "refId": "pool"},
            "definition": f'label_values(kube_node_info{{{CL}}}, node)', "regex": "/.*-([a-z0-9]+)-[0-9a-f]{8}-[a-z0-9]{4}$/",
            "multi": True, "includeAll": True, "allValue": "[a-z0-9]+", "current": {"text": ["All"], "value": ["$__all"]}}
    return _b("nonprod-devops-cluster", "Cluster capacity (non-prod)", b, [cluster_var(), pool], ["capacity"])


# ================================================================ Workloads & rollouts
def workloads():
    s = S
    k = "cluster, namespace, deployment"
    dep = lambda m: f'max by ({k}) ({m}{{{s}}})'
    b = B()
    b.note("Every Deployment in the selected **Cluster / Environment / Namespace**. Purple marks on graphs = rollouts. "
           "A namespace's CPU, memory and logs: [Services](/d/nonprod-services). Alerts: [Alerts overview](/d/nonprod-alerts-overview).")
    for t, e, base, th, d in [
        ("Deployments", f'count(kube_deployment_spec_replicas{{{s}}})', "blue", (), ""),
        ("Fully available", f'count((kube_deployment_status_replicas_available{{{s}}} - kube_deployment_spec_replicas{{{s}}}) >= 0)',
         "green", (), ""),
        ("Degraded", f'count(kube_deployment_status_replicas_unavailable{{{s}}} > 0) or vector(0)', "green", [(1, "orange")],
         "Deployments with at least one replica unavailable."),
        ("Rollouts in progress", f'count((kube_deployment_status_replicas_updated{{{s}}} < kube_deployment_spec_replicas{{{s}}}) or '
                                 f'(kube_deployment_status_observed_generation{{{s}}} < kube_deployment_metadata_generation{{{s}}})) or vector(0)',
         "green", [(1, "blue")], "Above 0 for a long time = a stuck rollout."),
        ("Crash-looping", f'count(kube_pod_container_status_waiting_reason{{{s}, reason="CrashLoopBackOff"}} == 1) or vector(0)',
         "green", [(1, "red")], ""),
        ("Image pull errors", f'count(kube_pod_container_status_waiting_reason{{{s}, reason=~"ImagePullBackOff|ErrImagePull|InvalidImageName"}} == 1) '
                              f'or vector(0)', "green", [(1, "red")], ""),
        ("Restarts (time range)", f'sum(increase(kube_pod_container_status_restarts_total{{{s}}}[$__range])) or vector(0)',
         "green", [(1, "orange"), (10, "red")], ""),
        ("Failed jobs", f'count(kube_job_status_failed{{{s}}} > 0) or vector(0)', "green", [(1, "orange")],
         "Jobs (mostly CronJob runs) with a failed pod that still exist."),
    ]:
        b.kpi(t, e, base=base, th=th, desc=d, decimals=0)

    b.row("Deployments")
    rs_age = (f'time() - max by ({k}) (label_replace(kube_replicaset_created{{{s}}} '
              f'* on (cluster, namespace, replicaset) group_left (owner_name) kube_replicaset_owner{{{s}, owner_kind="Deployment"}}, '
              f'"deployment", "$1", "owner_name", "(.*)"))')
    b.put(grid("Deployments", [
        P(dep("kube_deployment_spec_replicas")), P(dep("kube_deployment_status_replicas_available")),
        P(dep("kube_deployment_status_replicas_updated")), P(dep("kube_deployment_status_replicas_unavailable")),
        P(f'{dep("kube_deployment_status_replicas_available")} / ({dep("kube_deployment_spec_replicas")} > 0)'), P(rs_age)],
        ["cluster", "namespace", "deployment"], sort="Unavailable",
        rename={"Value #A": "Desired", "Value #B": "Available", "Value #C": "Up to date", "Value #D": "Unavailable",
                "Value #E": "Available %", "Value #F": "Last rollout"},
        cols=[col("Available %", "percentunit", "gauge", th=[(0.01, "orange"), (1, "green")], base="red"),
              col("Unavailable", cell="color-background", th=[(1, "orange")]), col("Last rollout", "s", decimals=0)],
        desc="Last rollout: time since the newest ReplicaSet was created (= the last new version / config change)."), 24, 11)
    b.put(timeline("Availability over time (available / desired replicas)", [
        P(f'{dep("kube_deployment_status_replicas_available")} / ({dep("kube_deployment_spec_replicas")} > 0)',
          "{{namespace}} / {{deployment}}")], th=[(0.01, "orange"), (1, "green")],
        desc="Green: all replicas available; orange: some; red: none. Scaled to 0 on purpose: not shown."), 24, 12)
    b.put(grid("Running versions (image per container)", [
        P(f'count by (cluster, namespace, container, image) (label_replace(kube_pod_container_info{{{s}}}, "image", "$1", "image", ".*/(.+)") '
          f'* on (cluster, namespace, pod) group_left () max by (cluster, namespace, pod) (kube_pod_status_phase{{{s}, phase="Running"}} == 1))')],
        ["namespace", "container", "image"], sort="Pods", rename={"Value": "Pods"},
        desc="Two rows for one container = two versions running at once (a rollout in progress or stuck)."), 12, 10)
    b.put(bars("Rollouts (new ReplicaSets) per namespace", [
        P(f'count by (namespace) ((time() - kube_replicaset_created{{{s}}}) < 300 and on (cluster, namespace, replicaset) '
          f'kube_replicaset_owner{{{s}, owner_kind="Deployment"}})', "{{namespace}}")], interval="5m"), 12, 10)

    b.row("Pods with problems")
    b.put(grid("Containers waiting (not starting)", [
        P(f'max by (cluster, namespace, pod, container, reason) (kube_pod_container_status_waiting_reason{{{s}}} == 1)')],
        ["namespace", "pod", "container", "reason"], cols=[col("reason", cell="color-text", th=[], base="red"), col("Value", hidden=True)],
        desc="CrashLoopBackOff: starts and dies; ImagePullBackOff: wrong image or registry access; "
             "CreateContainerConfigError: missing Secret / ConfigMap key."), 12, 9)
    b.put(grid("Restarted in the selected time range", [
        P(f'sum by (cluster, namespace, pod, container, reason) (increase(kube_pod_container_status_restarts_total{{{s}}}[$__range]) '
          f'* on (cluster, namespace, pod, container) group_left (reason) max by (cluster, namespace, pod, container, reason) '
          f'(kube_pod_container_status_last_terminated_reason{{{s}}})) > 0')],
        ["namespace", "pod", "container", "reason"], sort="Restarts", rename={"Value": "Restarts", "reason": "Last exit reason"},
        cols=[col("Restarts", cell="color-background", th=[(1, "orange"), (5, "red")], decimals=0)]), 12, 9)
    b.put(bars("Restarts per namespace", [P(f'sum by (namespace) (increase(kube_pod_container_status_restarts_total{{{s}}}[5m])) > 0',
                                           "{{namespace}}")], interval="5m"), 12, 8)
    pp = b.graph("Pods by phase", [P(f'sum by (phase) (kube_pod_status_phase{{{s}}} == 1)', "{{phase}}")], stack=True)
    pp["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": n},
                                       "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}
                                      for n, c in {"Running": "green", "Pending": "orange", "Failed": "red",
                                                   "Succeeded": "#8e8e8e", "Unknown": "purple"}.items()]
    b.row("Disruption budgets")
    b.put(grid("Pod disruption budgets", [
        P(f'max by (cluster, namespace, poddisruptionbudget) (kube_poddisruptionbudget_status_current_healthy{{{s}}})'),
        P(f'max by (cluster, namespace, poddisruptionbudget) (kube_poddisruptionbudget_status_desired_healthy{{{s}}})'),
        P(f'max by (cluster, namespace, poddisruptionbudget) (kube_poddisruptionbudget_status_pod_disruptions_allowed{{{s}}})')],
        ["cluster", "namespace", "poddisruptionbudget"],
        rename={"Value #A": "Healthy", "Value #B": "Desired healthy", "Value #C": "Disruptions allowed", "poddisruptionbudget": "PDB"},
        cols=[col("Disruptions allowed", cell="color-background", th=[(1, "green")], base="orange")],
        desc="Disruptions allowed 0: a node drain / GKE upgrade waits for this workload."), 24, 8)
    return _b("nonprod-workloads", "Workloads & rollouts (non-prod)", b, scope_vars(), ["workloads"], annos=[rollouts()])


# ================================================================ HA & zero downtime
def ha():
    s = S
    k = "cluster, namespace, deployment"
    G = f'sum(kube_deployment_status_replicas_available{{{s}}}) / (sum(kube_deployment_spec_replicas{{{s}}}) > 0)'
    active = f'(max by (cluster, namespace, pod) (kube_pod_status_phase{{{s}, phase=~"Running|Pending"}}) == 1)'
    notready = lambda by="": (f'count{by} (max by (cluster, namespace, pod) (kube_pod_status_ready{{{s}, condition="false"}}) == 1 '
                              f'and on (cluster, namespace, pod) {active})')
    crash = lambda by="": f'count{by} (kube_pod_container_status_waiting_reason{{{s}, reason="CrashLoopBackOff"}} == 1)'
    oom = lambda by="": (f'count{by} (max by (cluster, namespace, pod, container) (kube_pod_container_status_last_terminated_reason'
                         f'{{{s}, reason="OOMKilled"}}) == 1 and on (cluster, namespace, pod, container) '
                         f'increase(kube_pod_container_status_restarts_total{{{s}}}[$__range]) > 0)')
    restarts = lambda by="": f'sum{by} (increase(kube_pod_container_status_restarts_total{{{s}}}[$__range]))'
    tr = f'{CL}'
    req = lambda by="": f'sum{by} (rate(traefik_service_requests_total{{{tr}}}[5m]))'
    err = lambda by="": (f'(sum{by} (rate(traefik_service_requests_total{{{tr}, code=~"5.."}}[5m])) or {req(by)} * 0) / ({req(by)} > 0)')
    p95 = lambda by="": (f'histogram_quantile(0.95, sum by (le{by.replace(" by (", ", ").rstrip(")") if by else ""}) '
                         f'(rate(traefik_service_request_duration_seconds_bucket{{{tr}}}[5m])))')
    hpa_ratio = lambda by: (f'max by ({by}) (kube_horizontalpodautoscaler_status_current_replicas{{{s}}}) / '
                            f'max by ({by}) (kube_horizontalpodautoscaler_spec_max_replicas{{{s}}})')
    dep = lambda m: f'max by ({k}) ({m}{{{s}}})'
    b = B()
    b.note("**Can we lose a pod, a node or a rollout without users noticing?** Green = fine, orange = look, red = act. "
           "Purple marks = rollouts. HTTP numbers: Traefik only (platform-nonprod). One namespace in detail: "
           "[Namespace resources](/d/nonprod-devops-namespace).")
    b.row("At a glance")
    b.kpi("Replica availability (time range)", f'avg_over_time(({G})[$__range:5m])', w=4, unit="percentunit",
          th=[(0.99, "orange"), (0.999, "green")], base="red", decimals=3, no_value="-")
    b.kpi("Pods healthy", f'1 - (({notready()}) or vector(0)) / count({active})', w=4, unit="percentunit",
          th=[(0.95, "orange"), (1, "green")], base="red", decimals=1, no_value="-")
    b.kpi("Pods not ready", f'({notready()}) or vector(0)', w=4, th=[(1, "orange"), (3, "red")], decimals=0)
    b.kpi("Restarts (time range)", f'{restarts()} or vector(0)', w=4, th=[(1, "orange"), (10, "red")], decimals=0)
    b.kpi("CrashLoopBackOff", f'({crash()}) or vector(0)', w=4, th=[(1, "red")], decimals=0)
    b.kpi("OOMKilled (time range)", f'({oom()}) or vector(0)', w=4, th=[(1, "red")], decimals=0)
    b.kpi("5xx error rate (Traefik)", err(), w=4, unit="percentunit", th=[(0.01, "orange"), (0.05, "red")], decimals=2, no_value="-")
    b.kpi("p95 response time (Traefik)", p95(), w=4, unit="s", th=[(1, "orange"), (2, "red")], decimals=2, no_value="-")
    b.kpi("HPAs at max replicas", f'count({hpa_ratio("cluster, namespace, horizontalpodautoscaler")} >= 1) or vector(0)', w=4,
          th=[(1, "orange")], decimals=0)
    b.kpi("Single-replica deployments", f'count({dep("kube_deployment_spec_replicas")} == 1) or vector(0)', w=4,
          th=[(1, "orange")], decimals=0, desc="A crash, node drain or rollout of these = an outage.")
    b.kpi("Nodes not ready", f'count(kube_node_status_condition{{{CL}, condition="Ready", status="true"}} == 0) or vector(0)', w=4,
          th=[(1, "red")], decimals=0)
    b.put(alertlist("Firing alerts", NONPROD_ALERTS, ("firing",), view="stat"), 4, 4)

    b.row("Namespace comparison")
    by = " by (cluster, namespace)"
    running = f'count{by} (kube_pod_status_phase{{{s}, phase="Running"}} == 1)'
    z = lambda e: f'({e}) or ({running} * 0)'
    b.put(grid("All namespaces side by side", [
        P(running), P(z(notready(by))), P(z(restarts(by))), P(z(crash(by))),
        P(f'sum{by} (rate(container_cpu_usage_seconds_total{{{s}, container!=""}}[5m]))'),
        P(f'sum{by} (container_memory_working_set_bytes{{{s}, container!=""}})'),
        P(z(f'count{by} ({hpa_ratio("cluster, namespace, horizontalpodautoscaler")} >= 1)')),
        P(f'sum{by} (kube_deployment_status_replicas_available{{{s}}}) / (sum{by} (kube_deployment_spec_replicas{{{s}}}) > 0)')],
        ["cluster", "namespace"], sort="Restarts",
        rename={"Value #A": "Running", "Value #B": "Not ready", "Value #C": "Restarts", "Value #D": "CrashLoop",
                "Value #E": "CPU (cores)", "Value #F": "Memory", "Value #G": "HPA at max", "Value #H": "Available"},
        cols=[col("Not ready", cell="color-background", th=[(1, "orange"), (3, "red")]),
              col("Restarts", decimals=0, cell="color-background", th=[(1, "orange"), (10, "red")]),
              col("CrashLoop", cell="color-background", th=[(1, "red")]),
              col("CPU (cores)", decimals=2), col("Memory", "bytes"),
              col("HPA at max", cell="color-background", th=[(1, "orange")]),
              col("Available", "percentunit", "gauge", th=[(0.01, "orange"), (1, "green")], base="red")],
        desc="Coloured cells only where something needs a look. Restarts: selected time range."), 24, 10)

    b.row("Zero-downtime deployments")
    b.hbars("Replicas available / desired", [P(f'{dep("kube_deployment_status_replicas_available")} / '
                                              f'({dep("kube_deployment_spec_replicas")} > 0) < 1', "{{namespace}} / {{deployment}}")],
            unit="percentunit", th=[(0.75, "orange"), (1, "green")], base="red", hi=1,
            desc="Only deployments below 100% (empty = every replica is up).")
    b.hbars("HPA current / max replicas", [P(f'{hpa_ratio("cluster, namespace, horizontalpodautoscaler")} >= 0.8',
                                            "{{namespace}} / {{horizontalpodautoscaler}}")],
            unit="percentunit", th=[(0.8, "orange"), (1, "red")], hi=1, desc="HPAs at 80% of their maximum or more.")
    b.put(grid("Single-replica deployments (a restart = downtime)", [P(f'{dep("kube_deployment_spec_replicas")} == 1')],
               ["cluster", "namespace", "deployment"], cols=[col("Value", hidden=True)]), 8, 10)
    b.put(grid("Rollouts in progress or stuck", [
        P(f'{dep("kube_deployment_spec_replicas")} and on ({k}) '
          f'({dep("kube_deployment_status_replicas_updated")} < {dep("kube_deployment_spec_replicas")} or '
          f'{dep("kube_deployment_status_observed_generation")} < {dep("kube_deployment_metadata_generation")})')],
        ["cluster", "namespace", "deployment"], rename={"Value": "Desired"},
        desc="Empty = no rollout running. A row that stays for minutes = a stuck rollout."), 8, 8)
    b.put(grid("Disruption budgets blocking node drains", [
        P(f'max by (cluster, namespace, poddisruptionbudget) (kube_poddisruptionbudget_status_pod_disruptions_allowed{{{s}}}) == 0')],
        ["cluster", "namespace", "poddisruptionbudget"], rename={"Value": "Disruptions allowed", "poddisruptionbudget": "PDB"},
        desc="0 disruptions allowed: a GKE upgrade or drain waits for this workload. Empty = none."), 8, 8)
    b.put(bars("Unavailable replicas", [P(f'sum by (namespace, deployment) (kube_deployment_status_replicas_unavailable{{{s}}}) > 0',
                                         "{{namespace}} / {{deployment}}")], interval="1m"), 8, 8)

    b.row("Traffic and errors (Traefik, platform-nonprod)")
    sv = " by (service)"
    b.graph("Requests / s by service", [P(req(sv), "{{service}}")], w=8, unit="reqps", stack=True)
    b.graph("5xx error rate by service", [P(err(sv), "{{service}}")], w=8, unit="percentunit", bands=[(0.01, "orange"), (0.05, "red")])
    b.graph("p95 response time by service", [P(p95(sv), "{{service}}")], w=8, unit="s", bands=[(1, "orange"), (2, "red")])

    b.row("Pod health")
    b.put(bars("Pod restarts (per 5 min)", [P(f'sum by (namespace) (increase(kube_pod_container_status_restarts_total{{{s}}}[5m])) > 0',
                                             "{{namespace}}")], interval="5m"), 12, 8)
    b.put(grid("Top restarting pods (time range)", [
        P(f'topk(10, sum by (cluster, namespace, pod, reason) (increase(kube_pod_container_status_restarts_total{{{s}}}[$__range]) '
          f'* on (cluster, namespace, pod, container) group_left (reason) max by (cluster, namespace, pod, container, reason) '
          f'(kube_pod_container_status_last_terminated_reason{{{s}}})) > 0)')],
        ["namespace", "pod", "reason"], sort="Restarts", rename={"Value": "Restarts", "reason": "Last exit reason"},
        cols=[col("Restarts", decimals=0, cell="color-background", th=[(1, "orange"), (5, "red")])]), 12, 8)
    b.hbars("Memory vs limit (top 10 containers)", [
        P(f'topk(10, max by (cluster, namespace, pod, container) (container_memory_working_set_bytes{{{s}, container!=""}}) / '
          f'on (cluster, namespace, pod, container) max by (cluster, namespace, pod, container) '
          f'(kube_pod_container_resource_limits{{{s}, resource="memory"}} > 0))', "{{pod}} / {{container}}")],
        w=12, unit="percentunit", th=[(0.8, "orange"), (0.9, "red")], hi=1, desc="At 100% the container is OOMKilled.")
    b.put(grid("Pods Pending / Failed / Unknown", [
        P(f'max by (cluster, namespace, pod, phase) (kube_pod_status_phase{{{s}, phase=~"Pending|Failed|Unknown"}} == 1)')],
        ["cluster", "namespace", "pod", "phase"], cols=[col("phase", cell="color-text", th=[], base="orange"), col("Value", hidden=True)],
        desc="Empty = every pod is Running or finished."), 12, 10)

    b.row("Nodes and storage")
    b.put(grid("Node problems (empty = all nodes fine)", [
        P(f'max by (cluster, node, condition) (kube_node_status_condition{{{CL}, condition=~"MemoryPressure|DiskPressure|PIDPressure|'
          f'NetworkUnavailable", status="true"}} == 1) or max by (cluster, node, condition) '
          f'(kube_node_status_condition{{{CL}, condition="Ready", status!="true"}} == 1)')],
        ["cluster", "node", "condition"], cols=[col("condition", cell="color-text", th=[], base="red"), col("Value", hidden=True)]), 8, 9)
    b.hbars("PVC usage", [P(f'max by (cluster, namespace, persistentvolumeclaim) (kubelet_volume_stats_used_bytes{{{s}}} / '
                            f'kubelet_volume_stats_capacity_bytes{{{s}}})', "{{namespace}} / {{persistentvolumeclaim}}")],
            h=9, unit="percentunit", th=[(0.75, "orange"), (0.85, "red")], hi=1,
            desc="Alerts: Persistent volume almost full (85% used), Volume filling up (predicted).")
    b.put(alertlist("Firing alerts", NONPROD_ALERTS, ("firing",)), 8, 9)
    return _b("nonprod-devops-ha", "HA & zero downtime (non-prod)", b, scope_vars(), ["ha"], annos=[rollouts()])


# ================================================================ Right-sizing
def rightsizing():
    s = S
    by = "cluster, namespace, container"
    run = f'max by (cluster, namespace, pod) (kube_pod_status_phase{{{s}, phase=~"Pending|Running"}} == 1)'
    res = lambda m, r: (f'sum by ({by}) (kube_pod_container_resource_{m}{{{s}, resource="{r}"}} '
                        f'* on (cluster, namespace, pod) group_left () {run})')
    cpu_now = f'sum by ({by}) (rate(container_cpu_usage_seconds_total{{{s}, container!=""}}[5m]))'
    cpu_p95 = f'quantile_over_time(0.95, sum by ({by}) (rate(container_cpu_usage_seconds_total{{{s}, container!=""}}[5m]))[24h:5m])'
    mem_now = f'sum by ({by}) (container_memory_working_set_bytes{{{s}, container!=""}})'
    mem_max = f'max_over_time(sum by ({by}) (container_memory_working_set_bytes{{{s}, container!=""}})[24h:5m])'
    thr = (f'sum by ({by}) (rate(container_cpu_cfs_throttled_periods_total{{{s}, container!=""}}[5m])) / '
           f'sum by ({by}) (rate(container_cpu_cfs_periods_total{{{s}, container!=""}}[5m]))')
    b = B()
    b.note("**Requested** is what each container reserves on the nodes (paid for whether used or not); **used** is real "
           "consumption. Big gap = nodes paid for nothing (lower the request); used near the **limit** = throttling (CPU) "
           "or OOM kills (memory). Peaks are over the **last 24 hours**, whatever the time picker says.")
    b.kpi("CPU requested (cores)", f'sum({res("requests", "cpu")})', base="blue", decimals=1)
    b.kpi("CPU used (cores)", f'sum({cpu_now})', base="blue", decimals=2)
    b.gauge("CPU used / requested", f'sum({cpu_now}) / sum({res("requests", "cpu")})', [(0.3, "orange"), (0.5, "green")],
            base="red", hi=1.5, desc="Red under 30%: most reserved CPU sits idle.")
    b.kpi("CPU reserved, never used (p95, 24h)", f'sum(clamp_min({res("requests", "cpu")} - {cpu_p95}, 0))', base="orange", decimals=1)
    b.kpi("Memory requested", f'sum({res("requests", "memory")})', unit="bytes", base="blue")
    b.kpi("Memory used", f'sum({mem_now})', unit="bytes", base="blue")
    b.gauge("Memory used / requested", f'sum({mem_now}) / sum({res("requests", "memory")})', [(0.3, "orange"), (0.5, "green")],
            base="red", hi=1.5)
    b.kpi("Memory reserved, never used (24h)", f'sum(clamp_min({res("requests", "memory")} - {mem_max}, 0))', unit="bytes", base="orange")

    b.row("Per container (sum over its pods)")
    b.put(grid("Requests and limits vs use", [
        P(res("requests", "cpu")), P(cpu_now), P(cpu_p95), P(f'{cpu_p95} / {res("requests", "cpu")}'), P(res("limits", "cpu")),
        P(res("requests", "memory")), P(mem_max), P(f'{mem_max} / {res("requests", "memory")}'),
        P(f'{mem_max} / {res("limits", "memory")}'), P(res("limits", "memory"))],
        ["cluster", "namespace", "container"], sort="CPU req",
        rename={"Value #A": "CPU req", "Value #B": "CPU now", "Value #C": "CPU p95 24h", "Value #D": "p95 / req",
                "Value #E": "CPU limit", "Value #F": "Mem req", "Value #G": "Mem peak 24h", "Value #H": "Peak / req",
                "Value #I": "Peak / limit", "Value #J": "Mem limit"},
        cols=[col("CPU req", decimals=2), col("CPU now", decimals=2), col("CPU p95 24h", decimals=2), col("CPU limit", decimals=2),
              col("p95 / req", "percentunit", "gauge", th=[(0.3, "orange"), (0.5, "green"), (1, "red")], base="red"),
              col("Mem req", "bytes"), col("Mem peak 24h", "bytes"), col("Mem limit", "bytes"),
              col("Peak / req", "percentunit", "gauge", th=[(0.3, "orange"), (0.5, "green"), (1, "red")], base="red"),
              col("Peak / limit", "percentunit", "gauge", th=[(0.8, "orange"), (0.9, "red")], base="green")],
        desc="p95 / req: red under 30% = request far too high; over 100% = needs more than it reserves. Peak / req "
             "matters for memory-based HPAs: above the HPA's target it stays at max. Peak / limit near 100% = OOM kill next."), 24, 14)
    b.hbars("Most CPU reserved but unused (cores, p95 24h)",
            [P(f'topk(10, {res("requests", "cpu")} - {cpu_p95})', "{{namespace}} / {{container}}")], w=12, h=9, base="orange", decimals=2)
    b.hbars("Closest to their memory limit (peak 24h)",
            [P(f'topk(10, {mem_max} / {res("limits", "memory")})', "{{namespace}} / {{container}}")], w=12, h=9,
            unit="percentunit", th=[(0.8, "orange"), (0.9, "red")], hi=1)
    b.row("Over time")
    b.graph("CPU used by namespace vs requested (cores)",
            [P(f'sum by (namespace) ({cpu_now})', "{{namespace}}"), P(f'sum({res("requests", "cpu")})', "requested")],
            stack=True, lines=["requested"])
    b.graph("Memory used by namespace vs requested",
            [P(f'sum by (namespace) ({mem_now})', "{{namespace}}"), P(f'sum({res("requests", "memory")})', "requested")],
            unit="bytes", stack=True, lines=["requested"])
    b.graph("CPU throttling (share of periods throttled, top 10)", [P(f'topk(10, {thr}) > 0.01', "{{namespace}} / {{container}}")],
            unit="percentunit", hi=1, bands=[(0.25, "orange"), (0.5, "red")])
    b.graph("Memory: working set as share of limit (top 10)",
            [P(f'topk(10, max by ({by}) ({mem_now} / {res("limits", "memory")}))', "{{namespace}} / {{container}}")],
            unit="percentunit", hi=1, bands=[(0.8, "orange"), (0.9, "red")])
    return _b("nonprod-devops-rightsizing", "Right-sizing (non-prod)", b, scope_vars(), ["rightsizing"])


# ================================================================ Namespace resources
def namespace():
    s = 'cluster=~"${cluster}", namespace="${namespace}"'
    run = f'max by (cluster, namespace, pod) (kube_pod_status_phase{{{s}, phase=~"Pending|Running"}} == 1)'
    res = lambda m, r, by=" by (pod)": (f'sum{by} (kube_pod_container_resource_{m}{{{s}, resource="{r}"}} '
                                        f'* on (cluster, namespace, pod) group_left () {run})')
    cpu = lambda by=" by (pod)": f'sum{by} (rate(container_cpu_usage_seconds_total{{{s}, container!=""}}[5m]))'
    mem = lambda by=" by (pod)": f'sum{by} (container_memory_working_set_bytes{{{s}, container!=""}})'
    b = B()
    b.note("**One namespace, pod by pod.** Used = real consumption (CPU over 5 minutes; memory = working set). Requests and "
           "limits count running and pending pods. Per container over 24 hours: [Right-sizing](/d/nonprod-devops-rightsizing).")
    th = [(0.8, "red")]
    b.kpi("CPU used / requested", f'{cpu("")} / {res("requests", "cpu", "")}', w=6, h=3, unit="percentunit", th=th, no_value="-")
    b.kpi("CPU used / limits", f'{cpu("")} / {res("limits", "cpu", "")}', w=6, h=3, unit="percentunit", th=th, no_value="-",
          desc="Near 100%: CPU throttling. Empty: no CPU limits set.")
    b.kpi("Memory used / requested", f'{mem("")} / {res("requests", "memory", "")}', w=6, h=3, unit="percentunit", th=th, no_value="-",
          desc="Above a memory-based HPA's target (often 70%) = the HPA stays at its maximum.")
    b.kpi("Memory used / limits", f'{mem("")} / {res("limits", "memory", "")}', w=6, h=3, unit="percentunit", th=th, no_value="-")
    for name, unit, use in (("CPU", "short", cpu), ("Memory", "bytes", mem)):
        r = "cpu" if name == "CPU" else "memory"
        b.row(name)
        b.graph(f"{name} usage by pod" + (" (cores)" if r == "cpu" else ""),
                [P(use(), "{{pod}}"), P(res("requests", r, ""), "requested"), P(res("limits", r, ""), "limit")],
                w=24, unit=unit, stack=True, lines=["requested", "limit"])
        b.put(grid(f"{name} per pod", [P(use()), P(res("requests", r)), P(f'{use()} / {res("requests", r)}'),
                                      P(res("limits", r)), P(f'{use()} / {res("limits", r)}')],
                   ["pod"], sort=f"{name} used",
                   rename={"Value #A": f"{name} used", "Value #B": f"{name} requests", "Value #C": f"{name} requests %",
                           "Value #D": f"{name} limits", "Value #E": f"{name} limits %"},
                   cols=[col(f"{name} used", unit, decimals=3 if r == "cpu" else None),
                         col(f"{name} requests", unit, decimals=3 if r == "cpu" else None),
                         col(f"{name} limits", unit, decimals=3 if r == "cpu" else None),
                         col(f"{name} requests %", "percentunit", "gauge", th=[(0.8, "orange"), (1, "red")], base="green"),
                         col(f"{name} limits %", "percentunit", "gauge", th=[(0.8, "orange"), (0.9, "red")], base="green")]), 24, 9)
    b.row("Network")
    net = lambda d: f'sum by (pod) (rate(container_network_{d}_bytes_total{{{s}}}[5m]))'
    b.graph("Received by pod", [P(net("receive"), "{{pod}}")], unit="Bps", stack=True)
    b.graph("Sent by pod", [P(net("transmit"), "{{pod}}")], unit="Bps", stack=True)
    b.graph("Packets dropped", [P(f'sum by (pod) (rate(container_network_receive_packets_dropped_total{{{s}}}[5m]) + '
                                  f'rate(container_network_transmit_packets_dropped_total{{{s}}}[5m])) > 0', "{{pod}}")],
            w=24, h=6, unit="pps", desc="Empty = no drops.")
    tmpl = [cluster_var(multi=False), env_var(), ns_var(multi=False)]
    tmpl[0]["current"] = {"text": "aauti-platform-nonprod-as1-gke", "value": "aauti-platform-nonprod-as1-gke"}
    return _b("nonprod-devops-namespace", "Namespace resources (non-prod)", b, tmpl, ["namespace"])


# ================================================================ Datastores
def datastores():
    s = S
    k = "cluster, namespace, statefulset"
    sts = lambda m: f'max by ({k}) ({m}{{{s}}})'
    pods = f'{s}, pod=~"${{sts}}-[0-9]+"'
    mg = f'{CL}, job=~".*mongodb-exporter"'
    b = B()
    b.note("Non-prod datastores are **StatefulSets** (vault, qdrant, copilot-pg, copilot-redis, rtcstats-mongodb, ...) plus "
           "the **rtcstats MongoDB exporter** (jitsi-nonprod, namespace jitsi-sandbox). There are no PostgreSQL / Redis "
           "exporters, so (unlike Zorvi) no server-internal panels for them. Pick a **StatefulSet** for its pods.")
    b.kpi("StatefulSets", f'count(kube_statefulset_replicas{{{s}}})', base="blue", decimals=0)
    b.kpi("Not all replicas ready", f'count({sts("kube_statefulset_status_replicas_ready")} < {sts("kube_statefulset_replicas")}) or vector(0)',
          th=[(1, "red")], decimals=0)
    b.kpi("Datastore restarts (time range)", f'sum(increase(kube_pod_container_status_restarts_total{{{pods}}}[$__range])) or vector(0)',
          th=[(1, "orange")], decimals=0)
    b.gauge("Fullest datastore volume", f'max(kubelet_volume_stats_used_bytes{{{s}}} / kubelet_volume_stats_capacity_bytes{{{s}}})',
            [(0.75, "orange"), (0.85, "red")], decimals=1)
    b.kpi("rtcstats MongoDB", f'min(mongodb_up{{{mg}}})', base="red", th=[(1, "green")], no_value="-",
          desc="1 = the exporter reaches rtcstats-mongodb (jitsi-nonprod).")
    b.kpi("MongoDB connections", f'sum(mongodb_connections{{{mg}, state="current"}})', base="blue", decimals=0, no_value="-")
    b.kpi("MongoDB ops / s", f'sum(rate(mongodb_op_counters_total{{{mg}}}[5m]))', base="blue", decimals=1, no_value="-")
    b.row("StatefulSets")
    b.put(grid("StatefulSets", [P(sts("kube_statefulset_replicas")), P(sts("kube_statefulset_status_replicas_ready")),
                                P(sts("kube_statefulset_status_replicas_updated"))],
               ["cluster", "namespace", "statefulset"], sort="Ready",
               rename={"Value #A": "Desired", "Value #B": "Ready", "Value #C": "Up to date"}), 12, 10)
    b.hbars("Volumes used", [P(f'max by (cluster, namespace, persistentvolumeclaim) (kubelet_volume_stats_used_bytes{{{s}}} / '
                               f'kubelet_volume_stats_capacity_bytes{{{s}}})', "{{namespace}} / {{persistentvolumeclaim}}")],
            w=12, unit="percentunit", th=[(0.75, "orange"), (0.85, "red")], hi=1)
    b.row("Pods of ${sts}")
    b.graph("Memory working set vs limit", [
        P(f'sum by (pod) (container_memory_working_set_bytes{{{pods}, container!=""}})', "{{pod}}"),
        P(f'max(sum by (pod) (kube_pod_container_resource_limits{{{pods}, resource="memory"}}))', "limit")],
        w=8, unit="bytes", lines=["limit"])
    b.graph("CPU (cores)", [P(f'sum by (pod) (rate(container_cpu_usage_seconds_total{{{pods}, container!=""}}[5m]))', "{{pod}}")], w=8)
    b.put(bars("Restarts", [P(f'sum by (pod) (increase(kube_pod_container_status_restarts_total{{{pods}}}[5m])) > 0', "{{pod}}")],
               interval="5m"), 8, 8)
    b.row("rtcstats MongoDB (jitsi-nonprod)")
    b.graph("Operations / s", [P(f'sum by (type) (rate(mongodb_op_counters_total{{{mg}}}[5m]))', "{{type}}")], w=12, unit="ops", stack=True)
    b.graph("Connections", [P(f'sum by (state) (mongodb_connections{{{mg}}})', "{{state}}")], w=12)
    q = f'label_values(kube_statefulset_replicas{{{S}}}, statefulset)'
    tmpl = scope_vars() + [{"name": "sts", "label": "StatefulSet", "type": "query", "datasource": MIMIR, "refresh": 2, "sort": 1,
                            "query": {"query": q, "refId": "sts"}, "definition": q, "multi": True, "includeAll": True,
                            "allValue": ".+", "current": {"text": ["All"], "value": ["$__all"]}}]
    return _b("nonprod-devops-datastores", "Datastores (non-prod)", b, tmpl, ["datastores"])


# ================================================================ E-mail & Teams relay
def relay():
    sel = f'{{cluster="{HUB}", namespace="grafana", container="relay", pod=~"grafana-relay-[a-z0-9]+-[a-z0-9]+"}}'
    pods = f'cluster="{HUB}", namespace="grafana", pod=~"grafana-relay-[a-z0-9]+-[a-z0-9]+"'
    pvc = f'cluster="{HUB}", namespace="grafana", persistentvolumeclaim="grafana-relay-state"'
    cnt = lambda msg: f'sum(count_over_time({sel} |= `"msg": "{msg}` [$__range])) or vector(0)'
    b = B()
    b.note("Every **non-prod** alert goes through the **alert relay** (grafana-relay, hub namespace grafana): one e-mail thread "
           "per incident (the resolved e-mail is a reply in it) and, with Teams on, one Teams thread. Its own two alerts "
           "(Alert relay down / failing) come by Grafana's plain e-mail. Counts are for the selected time range. "
           f"Runbook: [alert-relay]({RUNBOOKS}/alert-relay.md). Alerts: [Alerts overview](/d/nonprod-alerts-overview).", h=3)
    b.kpi("Relay pods available", f'max(kube_deployment_status_replicas_available{{cluster="{HUB}", namespace="grafana", '
          f'deployment="grafana-relay"}}) or vector(0)', base="red", th=[(1, "green")], decimals=0, ds=MIMIR_ALL)
    for t, m, th, base, d in [("E-mails sent", "sent", (), "green", ""),
                              ("E-mail failures", "send failed", [(1, "red")], "green", "Office 365 refused or timed out; Grafana retries."),
                              ("Teams posts", "teams posted", (), "blue", "0 while Teams is off."),
                              ("Teams failures", "teams failed", [(1, "orange")], "green", "HTTP 401 = the bot's secret expired or is wrong."),
                              ("Rejected requests", "rejected", [(1, "orange")], "green", "Calls without the right token.")]:
        b.kpi(t, cnt(m), th=th, base=base, desc=d, decimals=0, ds=LOKI_ALL)
    b.kpi("Restarts", f'sum(increase(kube_pod_container_status_restarts_total{{{pods}}}[$__range])) or vector(0)',
          th=[(1, "orange")], decimals=0, ds=MIMIR_ALL)
    b.gauge("State disk used", f'max(kubelet_volume_stats_used_bytes{{{pvc}}} / kubelet_volume_stats_capacity_bytes{{{pvc}}})',
            [(0.7, "orange"), (0.85, "red")], decimals=1, ds=MIMIR_ALL, desc="PVC grafana-relay-state (1Gi): the open threads.")
    b.row("Activity")
    b.put(bars("Messages", [L(f'sum by (msg) (count_over_time({sel} | json | msg=~"sent|send failed|teams posted|teams failed|rejected.*" '
                              f'[$__auto]))', "{{msg}}", ds=LOKI_ALL)]), 12, 8)
    b.put(bars("E-mails: new thread vs reply, firing vs resolved",
               [L(f'sum by (status, first) (count_over_time({sel} | json | msg="sent" [$__auto]))',
                  "{{status}} (new thread: {{first}})", ds=LOKI_ALL)],
               desc="new thread: true = the first e-mail of an incident; false = a repeat or the resolved reply."), 12, 8)
    b.put(logs("E-mails sent (status, subject, thread start)",
               [L(f'{sel} | json | msg="sent" | line_format `{{{{.status | ToUpper}}}}  {{{{.subject}}}}  (new thread: {{{{.first}}}})`',
                  ds=LOKI_ALL)]), 12, 11)
    b.put(logs("Problems (send / Teams failures, rejected, state)",
               [L(f'{sel} |~ `"msg": "(send failed|teams failed|rejected|state (load|save) failed|state unreadable|'
                  f'state entries dropped|not ready|old thread closed|smtp quit failed)`', ds=LOKI_ALL)]), 12, 11)
    b.row("Pod")
    b.graph("Memory working set vs limit", [
        P(f'sum(container_memory_working_set_bytes{{{pods}, container!=""}})', "used", ds=MIMIR_ALL),
        P(f'max(kube_pod_container_resource_limits{{{pods}, resource="memory"}})', "limit", ds=MIMIR_ALL)], w=12, unit="bytes", lines=["limit"])
    b.graph("CPU (cores)", [P(f'sum(rate(container_cpu_usage_seconds_total{{{pods}, container!=""}}[5m]))', "relay", ds=MIMIR_ALL)], w=12)
    b.put(logs("All relay logs (Log search box above)", [L(f'{sel} |~ "(?i)${{search}}"', ds=LOKI_ALL)]), 24, 12)
    return _b("nonprod-devops-relay", "E-mail & Teams relay (non-prod)", b, [textbox("search", "Log search")], ["relay"],
              time_from="now-24h")


# ================================================================ What changed
def events():
    warn = f'{EV} |= "type=Warning" | logfmt reason, kind, name'
    cnt = lambda sel, by, rng="$__auto": f'sum by ({by}) (count_over_time({sel} [{rng}]))'
    rcount = lambda reasons: f'sum(count_over_time({warn} | reason=~"{reasons}" [$__range])) or vector(0)'
    b = B()
    b.note("**What changed just before it broke?** Kubernetes events (restarts, OOM kills, failed scheduling, image pulls, "
           "probe failures, volume mounts, autoscaler problems), shipped to Loki by each cluster's agent, next to rollouts "
           "(purple marks). Kubernetes keeps events about an hour; Loki keeps them for the tenant's retention.")
    b.kpi("Warning events", f'sum(count_over_time({EV} |= "type=Warning" [$__range])) or vector(0)',
          th=[(1, "orange"), (500, "red")], decimals=0, ds=LOKI)
    b.kpi("Rollouts", f'count((kube_replicaset_created{{{S}}} > time() - $__range_s) and on (cluster, namespace, replicaset) '
                      f'kube_replicaset_owner{{{S}, owner_kind="Deployment"}}) or vector(0)', base="blue", decimals=0,
          desc="New ReplicaSets in the time range (= new versions or config changes).")
    for t, r, th in [("Back-off (crash loops)", "BackOff", [(1, "red")]), ("Probe failures", "Unhealthy", [(1, "orange")]),
                     ("Image / start failures", "Failed|ErrImagePull|InspectFailed", [(1, "red")]),
                     ("Scheduling failures", "FailedScheduling", [(1, "orange")]),
                     ("Volume mount failures", "FailedMount|FailedAttachVolume", [(1, "red")]),
                     ("OOM / evictions", "OOMKilling|Evicted|SystemOOM|Preempting", [(1, "red")])]:
        b.kpi(t, rcount(r), th=th, decimals=0, ds=LOKI)
    b.row("Events over time")
    b.put(bars("Warning events by reason", [L(cnt(warn, "reason"), "{{reason}}")]), 12, 8)
    b.put(bars("Warning events by namespace", [L(cnt(f'{EV} |= "type=Warning"', "namespace"), "{{namespace}}")]), 12, 8)
    b.row("What is complaining (selected time range)")
    b.put(grid("Warning events by object", [L(f'topk(30, sum by (namespace, reason, kind, name) (count_over_time({warn} [$__range])))',
                                             instant=True)], ["namespace", "kind", "name", "reason"], w=14, h=11,
               sort="Events", rename={"Value": "Events"},
               cols=[col("Events", decimals=0, cell="color-background", th=[(1, "orange"), (50, "red")])]), 14, 11)
    b.put(grid("Rollouts in the time range", [
        P(f'max by (cluster, namespace, replicaset) ((kube_replicaset_created{{{S}}} > time() - $__range_s) and on (cluster, namespace, replicaset) '
          f'kube_replicaset_owner{{{S}, owner_kind="Deployment"}}) * 1000')], ["namespace", "replicaset"],
        sort="When", rename={"Value": "When"}, cols=[col("When", "dateTimeFromNow")]), 10, 11)
    b.row("Event log (Search box filters it)")
    b.put(logs("Warning events", [L(f'{EV} |= "type=Warning" |~ "(?i)${{search}}"')]), 12, 14)
    b.put(logs("All events", [L(f'{EV} |~ "(?i)${{search}}"')]), 12, 14)
    return _b("nonprod-devops-events", "What changed (non-prod)", b, scope_vars() + [textbox("search", "Search")], ["events"],
              annos=[rollouts()])


# ================================================================ CronJobs
def jobs():
    s = S
    k = "cluster, namespace, cronjob"
    cj = lambda m: f'max by ({k}) ({m}{{{s}}})'
    owned = (f'max by (cluster, namespace, job_name, cronjob) (label_replace(kube_job_owner{{{s}, owner_kind="CronJob"}}, '
             f'"cronjob", "$1", "owner_name", "(.*)"))')
    jf = lambda m: f'(max by (cluster, namespace, job_name) ({m}{{{s}}}) * on (cluster, namespace, job_name) group_left (cronjob) {owned})'
    last_failed = (f'({cj("kube_cronjob_status_last_schedule_time")} > {cj("kube_cronjob_status_last_successful_time")} + 60) '
                   f'unless on ({k}) ({cj("kube_cronjob_status_active")} > 0)')
    never = f'{cj("kube_cronjob_info")} unless on ({k}) {cj("kube_cronjob_status_last_successful_time")}'
    overdue = (f'(time() - {cj("kube_cronjob_next_schedule_time")} > 600) unless on ({k}) ({cj("kube_cronjob_spec_suspend")} == 1)')
    b = B()
    b.note("**Are the scheduled jobs running and succeeding?** Kubernetes CronJobs; each run is a Job, kept per the "
           "CronJob's history limits.")
    b.kpi("CronJobs", f'count({cj("kube_cronjob_info")}) or vector(0)', base="blue", decimals=0)
    b.kpi("Last run failed", f'count({last_failed}) or vector(0)', th=[(1, "red")], decimals=0,
          desc="The last scheduled run has not succeeded (and nothing is running now).")
    b.kpi("Never succeeded", f'count({never}) or vector(0)', th=[(1, "orange")], decimals=0)
    b.kpi("Overdue", f'count({overdue}) or vector(0)', th=[(1, "orange")], decimals=0,
          desc="Next run time passed more than 10 minutes ago and the CronJob is not suspended.")
    b.kpi("Suspended", f'count({cj("kube_cronjob_spec_suspend")} == 1) or vector(0)', th=[(1, "blue")], decimals=0)
    b.kpi("Failed Jobs (kept)", f'count(kube_job_status_failed{{{s}}} > 0) or vector(0)', th=[(1, "orange")], decimals=0)
    b.kpi("Jobs running", f'sum(kube_job_status_active{{{s}}}) or vector(0)', base="blue", decimals=0)
    b.kpi("Job pods failed (time range)", f'sum(increase(kube_job_status_failed{{{s}}}[$__range])) or vector(0)',
          th=[(1, "orange")], decimals=0)
    b.row("CronJobs")
    b.put(grid("CronJobs", [
        P(f'{cj("kube_cronjob_status_last_schedule_time")} * 1000'), P(f'{cj("kube_cronjob_status_last_successful_time")} * 1000'),
        P(f'{cj("kube_cronjob_next_schedule_time")} * 1000'), P(cj("kube_cronjob_status_active")), P(cj("kube_cronjob_spec_suspend")),
        P(f'({last_failed}) * 0 + 1 or {cj("kube_cronjob_info")} * 0'), P(f'sum by ({k}) ({jf("kube_job_status_failed")})')],
        ["cluster", "namespace", "cronjob"], sort="Last run failed",
        rename={"Value #A": "Last run", "Value #B": "Last success", "Value #C": "Next run", "Value #D": "Running",
                "Value #E": "Suspended", "Value #F": "Last run failed", "Value #G": "Failed runs kept"},
        cols=[col("Last run", "dateTimeFromNow"), col("Last success", "dateTimeFromNow"), col("Next run", "dateTimeFromNow"),
              col("Last run failed", cell="color-background", th=[(1, "red")], decimals=0),
              col("Failed runs kept", cell="color-background", th=[(1, "orange")], decimals=0)]), 24, 9)
    b.put(grid("Job runs (kept by Kubernetes)", [
        P(jf("kube_job_status_start_time") + " * 1000"),
        P(f'({jf("kube_job_status_completion_time")} - {jf("kube_job_status_start_time")})'),
        P(jf("kube_job_status_succeeded")), P(jf("kube_job_status_failed")), P(jf("kube_job_status_active"))],
        ["cluster", "namespace", "cronjob", "job_name"], sort="Started",
        rename={"Value #A": "Started", "Value #B": "Took", "Value #C": "Succeeded", "Value #D": "Failed", "Value #E": "Running", "job_name": "Job"},
        cols=[col("Started", "dateTimeFromNow"), col("Took", "s", decimals=0),
              col("Failed", cell="color-background", th=[(1, "red")], decimals=0)]), 24, 10)
    b.put(logs("Job pod logs: errors", [L(f'{{{s}, pod=~".+-[0-9]{{8}}-[a-z0-9]{{5}}"}} | detected_level=~"error|fatal|critical"')],
               desc="Pods named like CronJob runs (<cronjob>-<8 digits>-<5 chars>)."), 24, 10)
    return _b("nonprod-devops-jobs", "CronJobs (non-prod)", b, scope_vars(), ["jobs"])


# ================================================================ Monitoring health
def monitoring():
    ag = f'{CL}, namespace=~"observability-agent-.+"'
    hub = f'cluster="{HUB}", namespace=~"observability|grafana"'
    b = B()
    b.note("**Is the monitoring itself healthy?** Each non-prod cluster runs an **agent** (Alloy + kube-state-metrics, "
           "namespace observability-agent-*) that ships to the **hub** (Mimir, Loki, Grafana). If an agent or the hub breaks, "
           "boards go quietly empty and alerts stop (alerts *Metrics / Logs stopped arriving* cover that).", h=2)
    b.kpi("Seconds since last metrics", f'min by () (time() - timestamp(max by (cluster) (up{{{CL}, job="integrations/kubernetes/kubelet"}})))',
          unit="s", th=[(120, "orange"), (600, "red")], decimals=0, no_value="-", desc="The stalest selected cluster.")
    b.kpi("Agent pods not ready", f'count(max by (cluster, pod) (kube_pod_status_ready{{{ag}, condition="true"}}) == 0) or vector(0)',
          th=[(1, "red")], decimals=0)
    b.kpi("Agent restarts (time range)", f'sum(increase(kube_pod_container_status_restarts_total{{{ag}}}[$__range])) or vector(0)',
          th=[(1, "orange")], decimals=0)
    b.kpi("Scrape targets down", f'count(up{{{CL}}} == 0) or vector(0)', th=[(1, "red")], decimals=0)
    b.kpi("Hub pods not ready", f'count(max by (pod) (kube_pod_status_ready{{{hub}, condition="true"}}) == 0 and on (pod) '
          f'max by (pod) (kube_pod_status_phase{{{hub}, phase="Running"}}) == 1) or vector(0)', th=[(1, "red")], decimals=0, ds=MIMIR_ALL)
    b.kpi("Hub restarts (time range)", f'sum(increase(kube_pod_container_status_restarts_total{{{hub}}}[$__range])) or vector(0)',
          th=[(1, "orange")], decimals=0, ds=MIMIR_ALL)
    b.gauge("Fullest hub volume", f'max(kubelet_volume_stats_used_bytes{{{hub}}} / kubelet_volume_stats_capacity_bytes{{{hub}}})',
            [(0.75, "orange"), (0.85, "red")], decimals=1, ds=MIMIR_ALL, desc="Alerts Hub volume (aauti-hub group): 75% / 90%.")
    b.kpi("Log lines / s (selected)", f'sum(rate({{{CL}}}[5m]))', base="blue", decimals=0, ds=LOKI)
    b.row("Agents (per cluster)")
    b.graph("Agent memory", [P(f'sum by (cluster, pod) (container_memory_working_set_bytes{{{ag}, container!=""}})', "{{cluster}} / {{pod}}")],
            w=8, unit="bytes")
    b.graph("Agent CPU (cores)", [P(f'sum by (cluster, pod) (rate(container_cpu_usage_seconds_total{{{ag}, container!=""}}[5m]))',
                                    "{{cluster}} / {{pod}}")], w=8)
    b.graph("Samples per cluster (active series)", [P(f'count by (cluster) ({{{CL}, __name__=~"kube_pod_info|up|container_cpu_usage_seconds_total"}})',
                                                      "{{cluster}}")], w=8,
            desc="Series of three core metrics per cluster: a drop = an agent stopped scraping something.")
    b.put(grid("Scrape targets down (empty = all fine)", [P(f'max by (cluster, job, instance) (up{{{CL}}} == 0)')],
               ["cluster", "job", "instance"], cols=[col("Value", hidden=True)]), 12, 6)
    b.put(bars("Log lines per cluster", [L(f'sum by (cluster) (count_over_time({{{CL}}} [$__auto]))', "{{cluster}}")]), 12, 6)
    b.row("Hub (aauti-hub-as1-obs-gke: observability + grafana)")
    b.hbars("Memory vs limit", [P(f'max by (pod, container) (container_memory_working_set_bytes{{{hub}, container!=""}}) / '
                                  f'on (pod, container) max by (pod, container) (kube_pod_container_resource_limits{{{hub}, resource="memory"}} > 0)',
                                  "{{pod}} / {{container}}", ds=MIMIR_ALL)],
            w=12, h=12, unit="percentunit", th=[(0.8, "orange"), (0.9, "red")], hi=1)
    b.graph("Hub volumes used", [P(f'max by (persistentvolumeclaim) (kubelet_volume_stats_used_bytes{{{hub}}} / '
                                   f'kubelet_volume_stats_capacity_bytes{{{hub}}})', "{{persistentvolumeclaim}}", ds=MIMIR_ALL)],
            h=12, unit="percentunit", hi=1, bands=[(0.75, "orange"), (0.85, "red")])
    b.put(grid("Hub restarts in the time range", [
        P(f'sum by (namespace, pod, container) (increase(kube_pod_container_status_restarts_total{{{hub}}}[$__range])) > 0', ds=MIMIR_ALL)],
        ["namespace", "pod", "container"], sort="Restarts", rename={"Value": "Restarts"},
        cols=[col("Restarts", decimals=0, cell="color-background", th=[(1, "orange"), (5, "red")])]), 12, 8)
    b.put(alertlist("Firing alerts (non-prod + hub)", '{tenant=~".+-nonprod|aauti-hub"}', ("firing",)), 12, 8)
    return _b("nonprod-devops-monitoring", "Monitoring health (non-prod)", b, [cluster_var()], ["monitoring"])
