"""Generates the extra aauti Grafana-managed alert rules (Menthra non-prod / Zorvi pattern; non-prod 2026-12-23,
prod 2026-12-30), one file per scope of thresholds.yaml:

    python alerting-gen/generate.py          (from clusters/aauti-hub-as1-obs-gke/grafana)
        -> alerting/nonprod-generated.yaml, alerting/prod-generated.yaml
           (loaded by ../deploy.ps1 with the other alerting/*.yaml)

Thresholds, durations and lists come from thresholds.yaml next to this file: tune there, not here.
The hand-written files alerting/{media,jitsi,platform}-{nonprod,prod}.yaml stay as they are (decisions
2026-12-23 / 2026-12-30); this file only adds the rules they don't have (see thresholds.yaml's header).

- One group per cluster, folder "Alerts", labels severity / tenant / cluster like the
  hand-written rules, so the Alerts overview board and the notification policy treat them the same.
  The policy (deploy.ps1) sends every tenant=*-nonprod alert to relay grafana-relay and every tenant=*-prod
  alert to grafana-relay-prod (threaded e-mail + Teams); each relay's own two alerts go by Grafana's
  e-mail (contact points nonprod-direct / prod-direct).
- Every query is pinned to its cluster and keeps environment / namespace (+ pod, deployment, ...),
  from the agents' labels; nothing is derived with label_replace, so the file holds no dollar sign
  (provisioning would expand it as an environment variable). main() rejects any.
- Rules return only the series with a problem (Menthra lesson: a 0 for every healthy pod each minute
  locked Grafana's SQLite). A resolve comes from the series disappearing.
- Every rule has `runbook` (runbooks/<slug>.md) and `runbook_url` (GitHub, main: live once pushed).
- Descriptions start with what the alert is about (from its own labels), then the explanation.
- Thresholds are starting points: tune after two weeks.
"""
import pathlib
import re

import yaml

HERE = pathlib.Path(__file__).resolve().parent
CFG = yaml.safe_load((HERE / "thresholds.yaml").read_text(encoding="utf-8"))
REPO = ("https://github.com/DNAG-PlatformEngineering/aauti-observability-agents/blob/main/"
        "clusters/aauti-hub-as1-obs-gke/grafana")
FOLDER = "Alerts"
MIMIR, LOKI = "mimir", "loki"
KSM_JOB = "integrations/kubernetes/kube-state-metrics"
KUBELET_JOB = "integrations/kubernetes/kubelet"
# Label matchers (no backslash inside f-string expressions: Python < 3.12).
CODE_5XX = 'code=~"5.."'
NOT_READY = 'condition="false"'
RUNNING = 'phase="Running"'
JOB_OWNED = 'owner_kind="Job"'
NOT_PROGRESSING = 'condition="Progressing", status="false"'
KSM = f'job="{KSM_JOB}"'
KUBELET = f'job="{KUBELET_JOB}"'


SCOPE = "nonprod"        # set by main() for each scope of thresholds.yaml


def cfg(key):
    """A rule's settings, with its overrides for the current scope (e.g. prod: { for: 5m })."""
    d = {k: v for k, v in CFG[key].items() if k not in CFG["scopes"]}
    d.update(CFG[key].get(SCOPE) or {})
    return d


def words(d):
    """A duration for people: "5m" -> "5 minutes", "1h" -> "1 hour"."""
    num, unit = int(d[:-1]), {"s": "second", "m": "minute", "h": "hour", "d": "day"}[d[-1]]
    return f"{num} {unit}{'' if num == 1 else 's'}"


def sel(*parts):
    """A PromQL label selector from the non-empty matchers."""
    return "{" + ", ".join(p for p in parts if p) + "}"


def ign(s=None):
    """Matchers dropping the globally ignored namespaces, plus the rule's own skip_namespaces / skip_pods."""
    out = []
    if CFG.get("ignore_namespaces"):
        out.append(f'namespace!~"{"|".join(CFG["ignore_namespaces"])}"')
    if s and s.get("skip_namespaces"):
        out.append(f'namespace!~"{"|".join(s["skip_namespaces"])}"')
    if s and s.get("skip_pods"):
        out.append(f'pod!~"{"|".join(s["skip_pods"])}"')
    return ", ".join(out)


# Labels that say what an alert is about, in the order the description lists them.
SHOW = [("cluster", "Cluster"), ("environment", "Environment"), ("namespace", "Namespace"), ("pod", "Pod"),
        ("deployment", "Deployment"), ("statefulset", "StatefulSet"), ("persistentvolumeclaim", "Volume (PVC)"),
        ("service", "Service")]


def about(expr, labels):
    names = expr + " " + " ".join(labels or {})
    return "".join("{{ with .Labels.%s }}%s: {{ . }}\n{{ end }}" % (k, name)
                   for k, name in SHOW if k == "cluster" or re.search(rf"\b{k}\b", names))


def rule(uid, tenant, cluster, slug, title, severity, ds, expr, op, value, for_, summary, description,
         window=600, runbook=None, labels=None):
    page = f"{runbook or slug}.md"
    q = {"refId": "A", "expr": expr}
    a = {"refId": "A", "datasourceUid": ds, "relativeTimeRange": {"from": window, "to": 0}}
    if ds == LOKI:
        q["queryType"] = a["queryType"] = "instant"
    else:
        q["instant"] = True
    a["model"] = q
    return {
        "uid": f"{uid}-{slug}"[:40],
        "title": title,
        "condition": "C",
        "data": [a, {"refId": "C", "datasourceUid": "__expr__",
                     "model": {"refId": "C", "type": "threshold", "expression": "A",
                               "conditions": [{"evaluator": {"type": op, "params": [value]}}]}}],
        "noDataState": "OK",
        "execErrState": "Error",
        "for": for_,
        "labels": {"severity": severity, "tenant": tenant, "cluster": cluster, **(labels or {})},
        "annotations": {"summary": summary, "description": about(expr, labels) + description,
                        "runbook": f"runbooks/{page} in the aauti-observability-agents repo "
                                   "(clusters/aauti-hub-as1-obs-gke/grafana)",
                        "runbook_url": f"{REPO}/runbooks/{page}"},
    }


def cluster_rules(tenant, c):
    """The rules of one cluster of the current scope."""
    cl = f'cluster="{c["cluster"]}"'
    n = ign()
    mk = lambda *a, **k: rule(c["uid"], tenant, c["cluster"], *a, **k)   # noqa: E731
    out = []

    def on(key):
        return tenant in (cfg(key).get("only") or [tenant])

    if on("service-error-rate"):
        e = cfg("service-error-rate")
        tot = f'sum by (environment, service) (rate(traefik_service_requests_total{sel(cl)}[5m]))'
        err = f'sum by (environment, service) (rate(traefik_service_requests_total{sel(cl, CODE_5XX)}[5m]))'
        expr = (f'(((({err}) or ({tot}) * 0) / clamp_min({tot}, 1e-9)) > {e["value"]}) '
                f'and on (environment, service) (({tot}) > {e["min_rps"]})')
        out.append(mk("service-error-rate", "Service error rate high", "warning", MIMIR, expr, "gt", e["value"], e["for"],
                      "{{ .Labels.service }}: {{ humanizePercentage .Values.A.Value }} of responses are 5xx",
                      f"More than {e['value']:.0%} of the Traefik service's responses were 5xx for {words(e['for'])} "
                      f"(ignored below {e['min_rps']} requests/s). Check the backing pods' logs in Grafana Explore."))
    if on("service-latency"):
        lt = cfg("service-latency")
        tot = f'sum by (environment, service) (rate(traefik_service_requests_total{sel(cl)}[5m]))'
        p95 = (f'histogram_quantile(0.95, sum by (environment, service, le) '
               f'(rate(traefik_service_request_duration_seconds_bucket{sel(cl)}[5m])))')
        expr = f'(({p95}) > {lt["value"]}) and on (environment, service) (({tot}) > {lt["min_rps"]})'
        out.append(mk("service-latency", "Service latency high", "warning", MIMIR, expr, "gt", lt["value"], lt["for"],
                      "{{ .Labels.service }}: p95 response time {{ printf \"%.1f\" .Values.A.Value }} s",
                      f"The Traefik service's 95th-percentile response time was above {lt['value']} s for "
                      f"{words(lt['for'])} (ignored below {lt['min_rps']} requests/s). Check the pods' CPU / memory "
                      "and logs."))

    nr = cfg("pod-not-ready")
    m = ign(nr)
    out.append(mk("pod-not-ready", "Pod not ready", "warning", MIMIR,
                  f'((max by (environment, namespace, pod) (kube_pod_status_ready{sel(cl, NOT_READY, m)}) > 0) '
                  f'* on (namespace, pod) group_left () (max by (namespace, pod) (kube_pod_status_phase{sel(cl, RUNNING, m)}) > 0)) '
                  f'unless on (namespace, pod) (max by (namespace, pod) (kube_pod_owner{sel(cl, JOB_OWNED)}))',
                  "gt", 0, nr["for"],
                  "{{ .Labels.namespace }}/{{ .Labels.pod }} is running but not ready",
                  f"The pod has been Running but failing its readiness probe for {words(nr['for'])} (kube-prometheus "
                  "KubePodNotReady; Job pods ignored, Pending ones are \"Pod stuck Pending or Unknown\"). It gets no "
                  "traffic. Check kubectl describe pod (readiness probe events) and its logs."))

    rs = cfg("deploy-rollout-stuck")
    dep = "namespace, deployment"
    out.append(mk("deploy-rollout-stuck", "Deployment rollout stuck", "warning", MIMIR,
                  f'clamp_max(max by (environment, {dep}) (kube_deployment_status_condition{sel(cl, NOT_PROGRESSING, n)}) '
                  f'+ on ({dep}) (max by ({dep}) (kube_deployment_status_observed_generation{sel(cl, n)}) '
                  f'!= bool max by ({dep}) (kube_deployment_metadata_generation{sel(cl, n)})), 1) > 0',
                  "gt", 0, rs["for"],
                  "{{ .Labels.namespace }}/{{ .Labels.deployment }} rollout is stuck",
                  f"For {words(rs['for'])} the Deployment's rollout has stopped progressing (progress deadline exceeded) "
                  "or the controller has not picked up its latest spec (kube-prometheus KubeDeploymentRolloutStuck). "
                  "The old version keeps serving. Check kubectl rollout status and the new pods' events; roll back in "
                  "ArgoCD if the new version is broken."))

    st = cfg("sts-replicas-mismatch")
    s = "namespace, statefulset"
    out.append(mk("sts-replicas-mismatch", "StatefulSet replicas missing", "warning", MIMIR,
                  f'((max by (environment, {s}) (kube_statefulset_status_replicas_ready{sel(cl, n)}) '
                  f'!= bool on ({s}) max by ({s}) (kube_statefulset_replicas{sel(cl, n)})) '
                  f'* on ({s}) (max by ({s}) (changes(kube_statefulset_status_replicas_updated{sel(cl, n)}[10m])) == bool 0)) > 0',
                  "gt", 0, st["for"],
                  "{{ .Labels.namespace }}/{{ .Labels.statefulset }} does not have all replicas ready",
                  f"The StatefulSet has had a different number of ready replicas than desired for {words(st['for'])}, "
                  "with no rollout progress (kube-prometheus KubeStatefulSetReplicasMismatch). Check its pods and "
                  "their volumes."))

    pf = cfg("pvc-filling-up")
    v = "environment, namespace, persistentvolumeclaim"
    avail, cap = f'kubelet_volume_stats_available_bytes{sel(cl, n)}', f'kubelet_volume_stats_capacity_bytes{sel(cl, n)}'
    out.append(mk("pvc-filling-up", "Volume filling up", "warning", MIMIR,
                  f'max by ({v}) ((({avail} / {cap}) < bool {pf["value"]}) '
                  f'* (predict_linear({avail}[6h], {pf["days"]} * 24 * 3600) < bool 0)) > 0',
                  "gt", 0, pf["for"],
                  "{{ .Labels.namespace }}/{{ .Labels.persistentvolumeclaim }} will be full within " + f"{pf['days']} days",
                  f"Less than {pf['value']:.0%} of the volume is free and, at the rate of the last 6 hours, it fills "
                  f"up within {pf['days']} days (earlier than \"Persistent volume almost full\", which fires at 85% "
                  "used). Expand it or find what is writing."))

    kd = cfg("ksm-down")
    out.append(mk("ksm-down", "Kubernetes metrics missing", "warning", MIMIR,
                  f'((max(up{sel(cl, KSM)}) or on () vector(0)) < 1) '
                  f'and on () (count(up{sel(cl, KUBELET)}) > 0)',
                  "lt", 1, kd["for"],
                  "kube-state-metrics on " + c["cluster"] + " is not being scraped",
                  f"The agent still sends kubelet metrics, but its kube-state-metrics has not answered for "
                  f"{words(kd['for'])}. Every Kubernetes rule (crash looping, Deployment unavailable, HPA, Pending, "
                  "not ready, rollout stuck) is blind until it is back. Check the observability-agent namespace."))
    return out


def relay_rules(sc):
    """The scope's alert relay (relay/relay.yaml). The policy sends these two by Grafana's own e-mail (contact
    point <scope>-direct), never through a relay. Its log is in Loki (hub namespace grafana, container relay,
    pod <deployment>-...)."""
    r = cfg("alert-relay")
    cl, ns, name = r["cluster"], r["namespace"], sc["relay"]["deployment"]
    pre, who = sc["relay"]["title_prefix"], sc["name"]
    lbl = {"service": name}
    mk = lambda *a, **k: rule(sc["relay"]["uid"], "aauti-hub", cl, *a, runbook="alert-relay", labels=lbl, **k)   # noqa: E731
    logs = (f'{{cluster="{cl}", namespace="{ns}", container="relay", '
            f'pod=~"{name}-[a-z0-9]+-[a-z0-9]+"}}')
    return [
        mk("alert-relay-down", f"{pre}Alert relay down".capitalize() if pre else "Alert relay down", "critical", MIMIR,
           f'max(kube_deployment_status_replicas_available{{cluster="{cl}", namespace="{ns}", deployment="{name}"}}) or on () vector(0)',
           "lt", 1, r["down_for"],
           f"The {who} alert relay has no ready pod",
           f"Deployment {name} (hub, namespace {ns}) has had no available pod for {words(r['down_for'])}. The {who} alert "
           "e-mails and Teams posts go through it: until it is back, Grafana retries and then drops them. Check its pod "
           "and log."),
        mk("alert-relay-failing", f"{pre}alert relay failing" if pre else "Alert relay failing", "critical", LOKI,
           f'sum(count_over_time({logs} |~ "send failed|rejected: bad token" [15m])) or vector(0)',
           "gt", r["failures"], "0s",
           "The alert relay failed {{ printf \"%.0f\" .Values.A.Value }} times in 15m",
           f"More than {r['failures']} \"send failed\" / \"rejected: bad token\" lines in the relay's log in 15 minutes: "
           f"Office 365 refused the e-mail, or the token Grafana sends does not match. The {who} alert e-mails are not "
           f"getting out. Grafana Explore, Loki: {logs}.",
           window=900),
    ]


def main():
    global SCOPE
    seen = set()
    for SCOPE, sc in CFG["scopes"].items():
        write(sc, seen)


def write(sc, seen):
    groups = [{"orgId": 1, "name": c["group"], "folder": FOLDER, "interval": "1m", "rules": cluster_rules(t, c)}
              for t, c in sc["clusters"].items()]
    groups.append({"orgId": 1, "name": sc["relay"]["group"], "folder": FOLDER, "interval": "1m",
                   "rules": relay_rules(sc)})
    doc = {"apiVersion": 1, "groups": groups}
    text = ("# Generated by alerting-gen/generate.py - edit that file / alerting-gen/thresholds.yaml, not this one.\n"
            + yaml.safe_dump(doc, sort_keys=False, width=10000, allow_unicode=True))
    if "$" in text:
        raise SystemExit("generated rules contain a '$' (provisioning would expand it as an environment variable)")
    uids = [r["uid"] for g in groups for r in g["rules"]]
    if len(uids) != len(set(uids)) or seen & set(uids):
        raise SystemExit("duplicate rule uid")
    seen.update(uids)
    missing = sorted({r["annotations"]["runbook"].split()[0] for g in groups for r in g["rules"]}
                     - {f"runbooks/{p.name}" for p in (HERE.parent / "runbooks").glob("*.md")})
    if missing:
        raise SystemExit(f"runbook page missing: {', '.join(missing)}")
    out = HERE.parent / "alerting" / sc["out"]
    out.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {out.relative_to(HERE.parent)}: {len(uids)} rules in {len(groups)} groups")


if __name__ == "__main__":
    main()
