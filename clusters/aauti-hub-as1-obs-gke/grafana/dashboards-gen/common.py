"""Shared helpers for the aauti NON-PROD boards (ported 2026-12-23 from Menthra non-prod's
Monitoring/helm/dashboards/{generate,boards,devops}.py, themselves the Zorvi-Monitoring pattern).

aauti differs from Menthra in what the helpers assume:
  * One hub Grafana for several clusters: every board has a Cluster variable and every query a cluster matcher.
  * The agents label every series and log stream with cluster / environment / namespace (environment from the
    namespace suffix, "shared" otherwise), so Environment is a plain label: no namespace-suffix parsing.
  * Datasources "Mimir – Nonprod" / "Loki – Nonprod" (read-only users pinned to the non-prod tenants), so a
    non-prod board can't show prod data. Boards about the hub itself (relay, monitoring) use "Mimir" / "Loki".
"""
MIMIR = {"type": "prometheus", "uid": "mimir-nonprod"}
LOKI = {"type": "loki", "uid": "loki-nonprod"}
MIMIR_ALL = {"type": "prometheus", "uid": "mimir"}
LOKI_ALL = {"type": "loki", "uid": "loki"}
HUB = "aauti-hub-as1-obs-gke"
REPO = "https://github.com/DNAG-PlatformEngineering/aauti-observability-agents/blob/main/clusters/aauti-hub-as1-obs-gke/grafana"
RUNBOOKS = f"{REPO}/runbooks"
NONPROD_ALERTS = '{tenant=~".+-nonprod", cluster=~"${cluster}"}'

# The selectors every query is built from (variables cluster / env / namespace).
CL = 'cluster=~"${cluster}"'
CE = 'cluster=~"${cluster}", environment=~"${env}"'
S = 'cluster=~"${cluster}", environment=~"${env}", namespace=~"${namespace}"'

LINKS = [{"title": "Non-prod boards", "type": "dashboards", "tags": ["nonprod"], "asDropdown": True,
          "includeVars": True, "keepTime": True},
         {"title": "Runbooks", "type": "link", "targetBlank": True, "url": RUNBOOKS}]

_id = 0


def nid():
    global _id
    _id += 1
    return _id


def reset_ids():
    global _id
    _id = 0


def P(expr, legend="", instant=False, fmt=None, ref=None, ds=None):
    t = {"datasource": ds or MIMIR, "expr": expr, "legendFormat": legend, "range": not instant, "instant": instant}
    if fmt:
        t["format"] = fmt
    if ref:
        t["refId"] = ref
    return t


def L(expr, legend="", instant=False, ds=None):
    t = {"datasource": ds or LOKI, "expr": expr, "legendFormat": legend, "queryType": "instant" if instant else "range"}
    if instant:
        t.update({"instant": True, "range": False})
    return t


def refs(targets):
    for i, t in enumerate(targets):
        t.setdefault("refId", chr(65 + i))
    return targets


def steps(base, th):
    return {"mode": "absolute", "steps": [{"color": base, "value": None}] + [{"color": c, "value": v} for v, c in th]}


def row(title, y):
    return {"type": "row", "title": title, "id": nid(), "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1},
            "panels": []}


def stat(title, expr, x=0, y=0, w=3, h=4, th=(), base="green", unit="none", desc="", decimals=None, ds=None,
         no_value="0"):
    ds = ds or MIMIR
    t = L(expr, instant=True, ds=ds) if ds["type"] == "loki" else P(expr, instant=True, ds=ds)
    d = {"unit": unit, "noValue": no_value, "color": {"mode": "thresholds"}, "thresholds": steps(base, th)}
    if decimals is not None:
        d["decimals"] = decimals
    return {"type": "stat", "title": title, "id": nid(), "datasource": ds, "description": desc,
            "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": refs([t]),
            "fieldConfig": {"defaults": d, "overrides": []},
            "options": {"colorMode": "value", "graphMode": "none", "textMode": "value", "justifyMode": "center",
                        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}}


def ts(title, targets, x=0, y=0, w=12, h=8, unit="short", desc="", stack=False, ds=None, thresholds=None):
    d = {"unit": unit, "custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 18, "gradientMode": "opacity",
                                  "lineInterpolation": "smooth", "showPoints": "never", "spanNulls": True,
                                  "stacking": {"mode": "normal" if stack else "none", "group": "A"}},
         "color": {"mode": "palette-classic"}}
    if thresholds is not None:
        d["thresholds"] = steps("green", [(thresholds, "red")])
        d["custom"]["thresholdsStyle"] = {"mode": "dashed"}
    return {"type": "timeseries", "title": title, "id": nid(), "datasource": ds or targets[0]["datasource"],
            "description": desc, "gridPos": {"x": x, "y": y, "w": w, "h": h}, "targets": refs(targets),
            "fieldConfig": {"defaults": d, "overrides": []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "desc"}}}


def col(name, unit=None, cell=None, th=None, base="transparent", rename=None, decimals=None, hidden=False):
    props = []
    if unit:
        props.append({"id": "unit", "value": unit})
    if cell == "gauge":
        props.append({"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}})
        props += [{"id": "min", "value": 0}, {"id": "max", "value": 1}]
    elif cell:
        props.append({"id": "custom.cellOptions", "value": {"type": cell}})
    if th is not None:
        props.append({"id": "thresholds", "value": steps(base, th)})
        props.append({"id": "color", "value": {"mode": "thresholds"}})
    if decimals is not None:
        props.append({"id": "decimals", "value": decimals})
    if rename:
        props.append({"id": "displayName", "value": rename})
    if hidden:
        props.append({"id": "custom.hidden", "value": True})
    return {"matcher": {"id": "byName", "options": name}, "properties": props}


def grid(title, targets, keep, w=24, h=10, rename=None, cols=(), sort=None, desc="", ds=None):
    """Instant table queries merged on their labels; keep = the label columns to show, then the values."""
    ds = ds or targets[0]["datasource"]
    for t in targets:
        t.update({"instant": True, "range": False, "format": "table"})
        if ds["type"] == "loki":
            t["queryType"] = "instant"
    refs(targets)
    values = [f"Value #{t['refId']}" for t in targets] if len(targets) > 1 else ["Value"]
    order = {k: i for i, k in enumerate(list(keep) + values)}
    return {"type": "table", "title": title, "id": nid(), "datasource": ds, "description": desc,
            "gridPos": {"x": 0, "y": 0, "w": w, "h": h}, "targets": targets,
            "transformations": [
                {"id": "merge", "options": {}},
                {"id": "filterFieldsByName", "options": {"include": {"names": list(keep) + values}}},
                {"id": "organize", "options": {"indexByName": order, "renameByName": rename or {}}}],
            "fieldConfig": {"defaults": {"custom": {"align": "auto", "filterable": True}, "noValue": "-"},
                            "overrides": list(cols)},
            "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False},
                        "sortBy": [{"displayName": sort, "desc": True}] if sort else []}}


def timeline(title, targets, th=(), base="red", desc=""):
    return {"type": "state-timeline", "title": title, "id": nid(), "datasource": targets[0]["datasource"],
            "description": desc, "targets": refs(targets),
            "fieldConfig": {"defaults": {"unit": "percentunit", "min": 0, "max": 1, "color": {"mode": "thresholds"},
                                         "thresholds": steps(base, th), "custom": {"fillOpacity": 75, "lineWidth": 0}},
                            "overrides": []},
            "options": {"showValue": "never", "mergeValues": True, "alignValue": "left", "rowHeight": 0.85,
                        "legend": {"showLegend": False}, "tooltip": {"mode": "single"}}}


def bars(title, targets, desc="", interval=None):
    p = ts(title, targets, desc=desc)
    p["fieldConfig"]["defaults"]["custom"].update({"drawStyle": "bars", "fillOpacity": 80, "gradientMode": "none",
                                                   "stacking": {"mode": "normal", "group": "A"}})
    p["options"]["legend"].update({"displayMode": "table", "placement": "right", "calcs": ["sum"]})
    if interval:
        for t in p["targets"]:
            t["interval"] = interval
    return p


def text(md, title=""):
    return {"type": "text", "title": title, "id": nid(), "options": {"mode": "markdown", "content": md}}


def alertlist(title, labels, states, view="list", desc=""):
    st = {s: s in states for s in ("firing", "pending", "noData", "normal", "error", "recovering")}
    return {"type": "alertlist", "title": title, "id": nid(), "description": desc,
            "options": {"viewMode": view, "groupMode": "default", "groupBy": [], "maxItems": 100, "sortOrder": 3,
                        "dashboardAlerts": False, "alertName": "", "alertInstanceLabelFilter": labels,
                        "folder": None, "datasource": None, "stateFilter": st, "showInstances": True}}


def logs(title, targets, desc=""):
    return {"type": "logs", "title": title, "id": nid(), "datasource": targets[0]["datasource"], "description": desc,
            "targets": refs(targets),
            "options": {"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending", "enableLogDetails": True,
                        "prettifyLogMessage": False, "dedupStrategy": "none"}}


class B:
    """Panels placed left to right, wrapping at 24 columns (Menthra / Zorvi Board layout)."""

    def __init__(self):
        self.panels, self.x, self.y, self.h = [], 0, 0, 0

    def _nl(self):
        if self.x:
            self.y, self.x, self.h = self.y + self.h, 0, 0

    def put(self, p, w, h):
        if self.x + w > 24:
            self._nl()
        p["gridPos"] = {"x": self.x, "y": self.y, "w": w, "h": h}
        self.x += w
        self.h = max(self.h, h)
        self.panels.append(p)
        return p

    def row(self, title):
        self._nl()
        self.panels.append(row(title, self.y))
        self.y += 1

    def note(self, md, h=2):
        p = self.put(text(md), 24, h)
        p["transparent"] = True

    def kpi(self, title, expr, w=3, h=4, **k):
        return self.put(stat(title, expr, w=w, h=h, **k), w, h)

    def gauge(self, title, expr, th, w=3, h=4, base="green", hi=1, unit="percentunit", decimals=0, desc="", ds=None):
        p = stat(title, expr, w=w, h=h, th=th, base=base, unit=unit, desc=desc, decimals=decimals, ds=ds)
        p["type"] = "gauge"
        p["fieldConfig"]["defaults"].update({"min": 0, "max": hi, "noValue": "-"})
        p["options"] = {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "showThresholdMarkers": True, "showThresholdLabels": False, "orientation": "auto"}
        return self.put(p, w, h)

    def hbars(self, title, targets, w=8, h=10, unit="none", th=(), base="green", hi=None, decimals=None, desc=""):
        for t in targets:
            t.update({"instant": True, "range": False})
        d = {"unit": unit, "min": 0, "thresholds": steps(base, th), "color": {"mode": "thresholds"}, "noValue": "-"}
        if hi is not None:
            d["max"] = hi
        if decimals is not None:
            d["decimals"] = decimals
        p = {"type": "bargauge", "title": title, "id": nid(), "datasource": targets[0]["datasource"], "description": desc,
             "targets": refs(targets), "fieldConfig": {"defaults": d, "overrides": []},
             "options": {"displayMode": "basic", "orientation": "horizontal", "valueMode": "color",
                         "namePlacement": "top", "showUnfilled": True, "sizing": "manual", "minVizHeight": 8,
                         "maxVizHeight": 8, "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}}
        return self.put(p, w, h)

    def graph(self, title, targets, w=12, h=8, unit="short", stack=False, desc="", bands=None, hi=None, lines=()):
        """bands: [(value, colour)] background zones; lines: series drawn dashed and unstacked (requested / limit)."""
        p = ts(title, targets, w=w, h=h, unit=unit, desc=desc, stack=stack)
        d = p["fieldConfig"]["defaults"]
        d["min"] = 0
        if hi is not None:
            d["max"] = hi
        if bands:
            d["thresholds"] = steps("transparent", bands)
            d["custom"]["thresholdsStyle"] = {"mode": "area"}
        colours = {"requested": "orange", "limit": "red", "allocatable": "#8e8e8e"}
        p["fieldConfig"]["overrides"] = [{"matcher": {"id": "byName", "options": n}, "properties": [
            {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [10, 10]}},
            {"id": "custom.stacking", "value": {"mode": "none", "group": "A"}},
            {"id": "custom.fillOpacity", "value": 0},
            {"id": "color", "value": {"mode": "fixed", "fixedColor": colours.get(n, "orange")}}]} for n in lines]
        return self.put(p, w, h)


# ---------------------------------------------------------------- variables
def cluster_var(multi=True, ds=None):
    q = 'label_values(kube_node_info, cluster)'
    v = {"name": "cluster", "label": "Cluster", "type": "query", "datasource": ds or MIMIR, "refresh": 1, "sort": 1,
         "query": {"query": q, "refId": "cl"}, "definition": q, "multi": multi, "includeAll": multi}
    if multi:
        v.update({"allValue": ".+", "current": {"text": ["All"], "value": ["$__all"]}})
    return v


# Exact non-prod texts replaced on the prod boards before the word conversion (generate.to_prod): notes
# that say where data exists, which differs between the scopes. (non-prod text, prod text)
# Substrings are matched, so a sentence inside a longer note works. Prod facts checked 2026-12-30 (mimir-prod):
# environment="prod" everywhere, no Traefik, node-exporter only on jitsi-prod, no MongoDB exporter, StatefulSets
# only jitsi (prosody, jvb) + monitoring, 2 of 17 HPAs at max (platform-prod).
PROD_TEXT = [
    ("dev, qa, demo, sandbox and the shared namespaces run on the same nodes.",
     "Every namespace of a cluster runs on the same nodes."),
    (" On platform-nonprod many HPAs sit at max by design (max 2, or min = max).", ""),
    ("Autoscalers at their maximum (platform-nonprod has many by design: max 2, or min = max).",
     "Autoscalers at their maximum: they can't add pods."),
    ("HTTP numbers: Traefik only (platform-nonprod).", "HTTP numbers: Traefik only, and prod has no Traefik (empty)."),
    ("Traffic and errors (Traefik, platform-nonprod)", "Traffic and errors (Traefik: none in prod, empty)"),
    ("HTTP requests/s by Traefik service (platform-nonprod)", "HTTP requests/s by Traefik service (none in prod)"),
    ("Only what Traefik serves (copilot sandbox, vault, livekit). Apps behind the GKE Gateway export no HTTP metrics.",
     "Prod runs no Traefik, so this stays empty. Apps behind the GKE Gateway export no HTTP metrics."),
    ("Non-prod datastores are **StatefulSets** (vault, qdrant, copilot-pg, copilot-redis, rtcstats-mongodb, ...) plus "
     "the **rtcstats MongoDB exporter** (jitsi-nonprod, namespace jitsi-sandbox). There are no PostgreSQL / Redis "
     "exporters,",
     "Prod datastores are **StatefulSets**: jitsi (prosody, jvb) on jitsi-prod, plus the monitoring stacks. There is "
     "no MongoDB exporter in prod (the MongoDB panels stay empty) and no PostgreSQL / Redis exporters,"),
    ("1 = the exporter reaches rtcstats-mongodb (jitsi-nonprod).", "No MongoDB exporter in prod: always empty."),
    ("rtcstats MongoDB (jitsi-nonprod)", "MongoDB (no exporter in prod, empty)"),
]

ENVS = {"nonprod": ["dev", "qa", "demo", "sandbox", "shared"], "prod": ["prod"]}
ENV_DESC = {"nonprod": "From the namespace suffix (-dev, -qa, -demo, -sandbox); shared = every other namespace.",
            "prod": "Every prod namespace is environment prod."}


def env_var(scope="nonprod"):
    envs = ENVS[scope]
    return {"name": "env", "label": "Environment", "type": "custom", "query": ",".join(envs), "includeAll": True,
            "allValue": ".+", "multi": True, "current": {"text": ["All"], "value": ["$__all"]},
            "options": [{"text": e, "value": e, "selected": False} for e in envs],
            "description": ENV_DESC[scope]}


def ns_var(multi=True):
    q = f'label_values(kube_namespace_status_phase{{{CE}}}, namespace)'
    v = {"name": "namespace", "label": "Namespace", "type": "query", "datasource": MIMIR, "refresh": 2, "sort": 1,
         "query": {"query": q, "refId": "ns"}, "definition": q, "multi": multi, "includeAll": multi}
    if multi:
        v.update({"allValue": ".+", "current": {"text": ["All"], "value": ["$__all"]}})
    return v


def scope_vars(ns_multi=True):
    return [cluster_var(), env_var(), ns_var(ns_multi)]


def textbox(name, label):
    return {"name": name, "label": label, "type": "textbox", "query": "", "current": {"text": "", "value": ""}}


def rollouts(sel=S):
    """Annotation: a new ReplicaSet of a Deployment = a rollout (HPA scaling doesn't create one)."""
    e = (f'(time() - kube_replicaset_created{{{sel}}}) < 60 and on (cluster, namespace, replicaset) '
         f'kube_replicaset_owner{{{sel}, owner_kind="Deployment"}}')
    return {"name": "Rollouts", "enable": True, "hide": False, "iconColor": "purple", "datasource": MIMIR,
            "expr": e, "step": "60s", "titleFormat": "Rollout", "textFormat": "{{namespace}} / {{replicaset}}",
            "useValueForTime": False, "target": {"datasource": MIMIR, "expr": e, "refId": "Anno", "interval": "60s"}}


def board(uid, title, b, templating, src, tags, annos=(), refresh="1m", time_from="now-6h"):
    return {"uid": uid, "title": title, "tags": ["nonprod", "generated"] + list(tags), "editable": False,
            "timezone": "browser", "schemaVersion": 39, "version": 1, "refresh": refresh, "graphTooltip": 1,
            "time": {"from": time_from, "to": "now"},
            "description": f"Generated by dashboards-gen/{src} - edit that file, not the dashboard.",
            "links": LINKS, "templating": {"list": templating}, "annotations": {"list": list(annos)},
            "panels": b.panels}
