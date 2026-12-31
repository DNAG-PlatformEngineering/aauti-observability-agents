"""Alert e-mail relay: Grafana webhook in, threaded alert e-mail out.

aauti hub (2026-12-23): copied from Menthra non-prod (D:\\Menthra_k8s, Monitoring/helm/menthra-monitoring/files/relay.py,
itself Zorvi's), deployed by ../deploy.ps1 from relay.yaml twice: grafana-relay for the NON-PROD alerts (tenant *-nonprod)
and grafana-relay-prod (2026-12-30) for the PROD alerts (tenant *-prod).
aauti settings, all optional (unset = the Zorvi / Menthra behaviour, so test_relay.py still checks it unchanged):
  WHERE_LABELS   comma list of labels joined by " / " for the "Where" line (aauti: cluster,environment,namespace)
  DASHBOARD_VARS comma list var=label for the Dashboard link of DASHBOARD_UID (aauti: cluster=cluster,env=environment,
                 namespace=namespace); unset = var-env / var-service from env / service
  RUNBOOK_TITLES JSON {"alert title": "runbook slug"}: runbook of an alert without a "runbook" annotation (the
                 hand-written aauti rules, which are left untouched)
  EMAIL_LINKS    "1" = the e-mail also gets the Dashboard and Runbook buttons (the Teams card always has them)
  RELAY_SUBJECT  subject prefix (default "<RELAY_BRAND> alert"; aauti prod relay: "aauti PROD alert")

Copied from the Zorvi-Monitoring repo (grafana/relay/relay.py, 2026-12-22) for Menthra non-prod; deployed by
the menthra-monitoring chart (templates/grafana-relay.yaml), tested by Monitoring/helm/relay/test_relay.py. Only change:
the Zorvi names are settings (defaults = Zorvi, so Zorvi's test_relay.py still passes unchanged):
  RELAY_BRAND ("Zorvi"; Menthra: "Menthra"), RELAY_DOMAIN ("monitoring.zorvi.ai"; Menthra: monitoring.menthra.ai),
  SMTP_FROM (From address; default SMTP_USER), DASHBOARD_URL (Menthra: a board uid; the Dashboard link opens
  it with var-env / var-service from the alert; unset = Zorvi's boards).

Grafana's own e-mail can't make the resolved e-mail a reply to the firing one (it picks a
random Message-ID and can't set In-Reply-To / References). This relay receives Grafana's
webhook and sends the e-mail itself. One relay per environment, same code (2026-12-10):
grafana-relay (contact point zorvi-nonprod, env=dev), grafana-relay-prod (zorvi-critical, prod).

  first firing e-mail of an incident   Message-ID = <thread id>
  every later e-mail (repeat, resolved) In-Reply-To / References = <thread id>, subject "Re: ..."

  thread id = zorvi-<hash of the alert's group labels>-<incident start, UTC>@monitoring.zorvi.ai

The relay keeps the open thread of each alert group until the group is fully resolved, so every
e-mail in between replies to the first one, even when the alert flapped and its startsAt changed.
Each open thread also keeps the fingerprints of its alerts: an e-mail for an unknown group whose
alerts belong to an open thread (dev group_by was changed mid-incident) continues that thread.
A firing e-mail whose alerts all started over STALE (1h) after the thread's last e-mail starts a new
thread: the old incident's resolved e-mail never came (muted / silenced; 2026-12-16).
A thread is recorded only after its e-mail was sent (a failed send that Grafana retries stays the
first e-mail). Open threads are saved after every e-mail (STATE_FILE: a file on the relay's own disk,
PVC <name>-state, since 2026-12-16; STATE_CONFIGMAP: a ConfigMap through the Kubernetes API, before
that, and with STATE_FILE the place they are moved from once) and loaded at start, so a restart
or a failed pod forgets nothing.
Until they are loaded the relay is not ready (GET /readyz and POST /alert answer 503; Grafana
retries) and keeps trying in the background. After STATE_WAIT seconds (300) it gets ready anyway
and sends from memory ("state not loaded ... sending from memory"); a later load is merged in.
A failed save is retried in the background.

Python standard library only (no packages to patch). Configuration via environment:
  SMTP_HOST (host:port, STARTTLS), SMTP_USER, SMTP_PASSWORD, SMTP_FROM_NAME,
  ALERT_EMAILS ("a@x;b@x"), RELAY_TOKEN (Bearer token Grafana sends), PORT (8080),
  GRAFANA_URL (https://monitoring.zorvi.ai), SMTP_TLS ("starttls" | "none", tests only),
  STATE_FILE (file for open threads, on the PVC) and/or STATE_CONFIGMAP (ConfigMap: alone = the store,
  with STATE_FILE = moved from once); neither = memory only,
  STATE_WAIT (seconds to wait for the state before sending from memory, 300),
  TEAMS_APP_ID, TEAMS_APP_PASSWORD, TEAMS_TENANT_ID, TEAMS_CHANNEL_ID (all four = also post to that
  Teams channel), TEAMS_SERVICE_URL (https://smba.trafficmanager.net/teams/),
  RUNBOOK_BASE (where the cards' Runbook button opens runbooks/<rule>.md; GitHub main)

Microsoft Teams (optional; off until the TEAMS_* settings are set; dev live 2026-12-15, prod the same day,
both to the channel Zorvi Alerts): after the e-mail went out, the same notification is posted to a Teams
channel as the Zorvi Alerts bot (Bot Framework REST API, app id + secret), as an Adaptive Card laid out
like the e-mail (colour band, tables, View alert / Dashboard / Runbook / Silence). The first
post of an incident starts a channel thread; repeats and the resolved one are replies to it (its id is
kept in the open thread, "teams", and saved with it). Teams never fails the webhook: the e-mail is
already sent, and a 5xx would make Grafana send it again. A post that fails within TEAMS_BUDGET
seconds is logged ("teams failed") and dropped; a reply that fails is tried once as a new post.
Alert text in the card is plain (no markdown) and cut to TEAMS_VALUE / TEAMS_TEXT characters; one
alert still over TEAMS_BYTES is posted without its description and labels.
Endpoints: POST /alert (Grafana webhook), GET /healthz (alive), GET /readyz (state loaded).
"""
import datetime as dt
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import smtplib
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage
from email.utils import formataddr, formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")   # no DST; no tzdata needed
BRAND = os.environ.get("RELAY_BRAND", "Zorvi")
SUBJECT = os.environ.get("RELAY_SUBJECT") or f"{BRAND} alert"
DOMAIN = os.environ.get("RELAY_DOMAIN", "monitoring.zorvi.ai")
MAX_BODY = 1 << 20
KEEP = dt.timedelta(days=30)    # forget an open thread 30 days after its last e-mail
# A firing webhook whose alerts all started more than STALE after the open thread's last e-mail is a
# new incident: the resolved e-mail of the old one never came (dev mutes 19:00-09:00, and Grafana drops
# a resolved notification during a mute timing or silence). Without this the next day's incident was a
# "Re:" in yesterday's thread, for up to KEEP. An ongoing incident's alerts started before its last
# e-mail; an alert that flapped started at most one group interval (5m) after a notification.
STALE = dt.timedelta(hours=1)
STATE_WAIT = float(os.environ.get("STATE_WAIT") or 300)
RETRY = 5               # seconds between background load / save attempts
open_threads = {}       # group id -> {"root": thread id, "start": ISO time, "last": ISO time,
                        #              "fps": alert fingerprints, "subject": first subject,
                        #              "teams": Teams thread (conversation id), if posted}, until resolved
lock = threading.Lock() # one webhook at a time: decide, send, record (volume is a few e-mails a day)
store = None            # where open_threads survives a restart (FileStore on the PVC in the cluster)
state_ok = False        # True once open_threads was loaded from the store
dirty = False           # open_threads changed and is not saved yet
gone = set()            # groups resolved before the state was loaded (a late load must not revive them)
since = time.monotonic()        # when the relay started waiting for the state
wake = threading.Event()        # wakes the state worker (a save failed / the test reset the state)
TEAMS_LOGIN = "https://login.microsoftonline.com"    # test_relay.py points it at a fake
TEAMS_BUDGET = 10.0     # seconds for all Teams calls of one webhook (Grafana waits for the answer)
TEAMS_PAUSE = 1.0       # seconds between Teams attempts
TEAMS_MAX = 10          # at most this many alerts in one Teams card (TEAMS_BYTES decides first); the e-mail has them all
TEAMS_BYTES = 24000     # card JSON budget: Teams refuses bot messages over ~28 KB; fewer alerts if needed
TEAMS_TEXT = 2000       # longest description in a card (characters; the e-mail has all of it)
TEAMS_VALUE = 300       # longest summary / label value in a card
teams_token = (None, 0.0)       # (Bot Framework access token, monotonic expiry)
# Where the "runbook" annotation ("runbooks/<rule>.md in the Zorvi-Grafana repo") is opened from.
RUNBOOK_BASE = os.environ.get("RUNBOOK_BASE", "https://github.com/DNAG-PlatformEngineering/Zorvi-Grafana/blob/main/")


class FileStore:
    """open_threads in a JSON file: in the cluster on the relay's own disk (PVC <name>-state, mounted
    at /state, 2026-12-16), in the tests a temp file. `seed` (the old ConfigMapStore): when the file
    does not exist yet, the threads are moved from it once (read, written to the file, then emptied,
    so a lost disk later never brings back threads that closed in the meantime)."""

    def __init__(self, path, seed=None):
        self.path, self.seed = path, seed

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            if self.seed is None:
                return {}
            data = self.seed.load()                  # raises if unreachable: retried, never starts empty by mistake
            self.save(data)
            try:
                self.seed.save({})
            except Exception as ex:                  # noqa: BLE001 - the file has them; only the old copy stays
                log("state moved, old copy not emptied", error=f"{type(ex).__name__}: {ex}")
            log("state moved to file", open_threads=len(data) if isinstance(data, dict) else 0, path=self.path)
            return data
        except ValueError as ex:                     # truncated / edited by hand: unusable, start empty
            log("state unreadable, starting empty", error=f"{type(ex).__name__}: {ex}")
            return {}

    def save(self, threads):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(threads, f)
            f.flush()
            os.fsync(f.fileno())                     # on the disk before it replaces the old file
        os.replace(tmp, self.path)
        try:                                         # and the rename itself on the disk (node crash right after)
            d = os.open(os.path.dirname(os.path.abspath(self.path)), os.O_RDONLY)
            try:
                os.fsync(d)
            finally:
                os.close(d)
        except OSError:                              # Windows (tests) can't fsync a directory; the file is written
            pass


class ConfigMapStore:
    """open_threads in key "threads" of a ConfigMap in the pod's namespace, through the Kubernetes API
    with the pod's ServiceAccount (Role: get / patch on this one ConfigMap only)."""
    SA = "/var/run/secrets/kubernetes.io/serviceaccount"
    API = "https://kubernetes.default.svc"           # test_relay.py points both at a fake API

    def __init__(self, name):
        with open(f"{self.SA}/namespace", encoding="utf-8") as f:
            ns = f.read().strip()
        self.url = f"{self.API}/api/v1/namespaces/{ns}/configmaps/{name}"
        self.ctx = ssl.create_default_context(cafile=f"{self.SA}/ca.crt") if self.API.startswith("https:") else None

    def _call(self, method, body=None):
        with open(f"{self.SA}/token", encoding="utf-8") as f:   # re-read: the token is rotated
            token = f.read().strip()
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/merge-patch+json"
        req = urllib.request.Request(self.url, data=body, method=method, headers=headers)
        with urllib.request.urlopen(req, context=self.ctx, timeout=10) as r:
            return json.loads(r.read())

    def load(self):
        raw = (self._call("GET").get("data") or {}).get("threads") or "{}"
        try:
            return json.loads(raw)
        except ValueError as ex:                     # edited by hand / truncated: unusable, start empty
            log("state unreadable, starting empty", error=f"{type(ex).__name__}: {ex}")
            return {}

    def save(self, threads):
        self._call("PATCH", json.dumps({"data": {"threads": json.dumps(threads, sort_keys=True)}}).encode())


def ready():
    """Ready = the stored threads are loaded (or there is no store, or STATE_WAIT ran out)."""
    return store is None or state_ok or time.monotonic() - since > STATE_WAIT


def valid(v):
    """A stored thread build() can use (anything else would fail every webhook of its group)."""
    try:
        return isinstance(v, dict) and isinstance(v["root"], str) and bool(ts(v["start"]) and ts(v["last"])) \
            and isinstance(v.get("fps") or [], list) and isinstance(v.get("teams") or "", str)
    except Exception:                                # noqa: BLE001
        return False


def load_state():
    """Read open_threads from the store, once (raises on failure). Threads already in memory win:
    they can only exist if the relay sent from memory after STATE_WAIT ran out."""
    global state_ok, dirty
    data = store.load()
    if not isinstance(data, dict):
        log("state unreadable, starting empty", error=f"not an object: {type(data).__name__}")
        data = {}
    bad = [k for k, v in data.items() if not valid(v)]
    if bad:
        log("state entries dropped (unreadable)", count=len(bad))
        data = {k: v for k, v in data.items() if k not in bad}
    with lock:
        owned = {f for v in open_threads.values() for f in v.get("fps") or ()}
        merged = 0
        for k, v in data.items():
            if k in open_threads or k in gone:
                continue
            if v.get("fps"):
                v["fps"] = [f for f in v["fps"] if f not in owned]
                if not v["fps"]:
                    continue
            open_threads[k] = v
            merged += 1
        if merged != len(open_threads) or gone or bad:
            dirty = True                             # memory had something the store hasn't: save the merge
        gone.clear()
        state_ok = True
    log("state loaded", open_threads=merged, from_memory=len(open_threads) - merged)


def save_state():
    """Save open_threads (caller holds `lock`). Before the state is loaded, never: that would
    overwrite the stored threads with memory alone. A failed save is left to the state worker."""
    global dirty
    dirty = True
    if store is None or not state_ok:
        return
    try:
        store.save(open_threads)
        dirty = False
    except Exception as ex:                          # noqa: BLE001 - the e-mail went out; only the memory is at risk
        log("state save failed", error=f"{type(ex).__name__}: {ex}", retry="in the background")
        wake.set()


def state_worker():
    """Background: load the state until it works, then retry failed saves. Runs for the life of the relay."""
    global dirty
    warned, fails = False, 0
    while True:
        wake.clear()                                 # before the work: a wake-up during it is kept
        try:
            if not state_ok:
                load_state()
            with lock:
                if dirty and state_ok:
                    store.save(open_threads)
                    dirty = False
                    log("state saved")
            fails = 0
            wake.wait()
        except Exception as ex:                      # noqa: BLE001
            fails += 1
            delay = RETRY if fails < 12 else RETRY * 12          # 5 s for a minute, then every minute
            log("state save failed" if state_ok else "state load failed", error=f"{type(ex).__name__}: {ex}",
                retry_in=f"{delay:g}s")
            if not state_ok and not warned and time.monotonic() - since > STATE_WAIT:
                warned = True
                log("state not loaded after STATE_WAIT; sending from memory (threads may split)", wait=STATE_WAIT)
            time.sleep(delay)


def log(msg, **kv):
    print(json.dumps({"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "msg": msg, **kv}), flush=True)


def ts(s):
    """Grafana timestamp -> aware datetime (None for Go's zero time)."""
    if not s or s.startswith("0001-"):
        return None
    s = re.sub(r"\.(\d{6})\d*", r".\1", s.replace("Z", "+00:00"))
    return dt.datetime.fromisoformat(s)


def one_line(s):
    """Text for a mail header: control characters (CR / LF in a label value) become spaces.
    EmailMessage refuses a header with a line break, which failed every webhook of that alert."""
    return re.sub(r"[\x00-\x1f\x7f]+", " ", str(s)).strip()


def clip(s, n):
    s = str(s)
    return s if len(s) <= n else s[:n].rstrip() + " ... (cut; the e-mail has all of it)"


def dur(d):
    """Go-style duration rounded to seconds: 42m30s, 1h2m0s, 31s."""
    s = int(round(d.total_seconds()))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m}m{s}s" if h else f"{m}m{s}s" if m else f"{s}s"


def ist(t):
    return t.astimezone(IST).strftime("%d %b %Y, %H:%M") + " IST"


def utc(t):
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S +0000 UTC")


def where(labels):
    keys = [k.strip() for k in os.environ.get("WHERE_LABELS", "").split(",") if k.strip()]
    if keys:                                          # aauti: cluster / environment / namespace
        return " / ".join(labels[k] for k in keys if labels.get(k))
    return labels.get("env", "") + (f" / {labels['service']}" if labels.get("service") else "")


# The "Name: value" lines generate.py puts at the top of a description (its SHOW names)
DETAIL_KEYS = {"Service", "Namespace", "Pod", "Container", "Deployment", "StatefulSet", "HPA", "Volume (PVC)",
               "Node", "Datastore", "Queue", "Source", "Last exit reason"}


def split_description(desc):
    """-> ([(name, value)], rest): the description's leading "Name: value" lines (DETAIL_KEYS only),
    shown as a table, and the explanation after them, shown as text."""
    lines, rows = str(desc or "").splitlines(), []
    while lines:
        k, sep, v = lines[0].partition(": ")
        if not (sep and k in DETAIL_KEYS):
            break
        rows.append((k, v.strip()))
        lines.pop(0)
    return rows, "\n".join(lines).strip()


def resolve_note(alert):
    reason = alert.get("annotations", {}).get("grafana_state_reason", "")
    if reason in ("NoData", "MissingSeries"):
        return "warn", "Resolved because the query returned no data. This does not confirm the problem is fixed; check before closing."
    if reason:
        return "warn", f"Resolved by Grafana ({reason}), not by a normal reading. Check before closing."
    return "ok", "The condition is back to normal."


def group_of(payload):
    """The alert group: its group labels (alertname, env, service, ...). Not Grafana's groupKey, which
    also contains the notification route's matchers and so changes whenever a route is edited."""
    labels = payload.get("groupLabels") or {}
    return json.dumps(labels, sort_keys=True) if labels else payload.get("groupKey", "")


def fps_of(payload):
    """Fingerprints of the webhook's alerts: Grafana's id of each alert from all its labels, the same
    however the alerts are grouped."""
    return sorted({a["fingerprint"] for a in payload.get("alerts") or [] if a.get("fingerprint")})


def open_thread(group, fps):
    """The open thread of this alert group; else the oldest open thread that has one of its alerts
    (dev group_by was changed mid-incident: a merged group continues the older thread, split groups
    each continue the old one)."""
    if group in open_threads:
        return open_threads[group]
    hits = [v for v in open_threads.values() if set(v.get("fps") or ()) & set(fps)]
    return min(hits, key=lambda v: ts(v["start"])) if hits else None


def thread_of(payload):
    alerts = payload.get("alerts") or []
    starts = [t for t in (ts(a.get("startsAt")) for a in alerts) if t]
    start = min(starts) if starts else dt.datetime.now(dt.timezone.utc)
    key = hashlib.sha256(group_of(payload).encode()).hexdigest()[:16]
    return f"<{BRAND.lower()}-{key}-{start.astimezone(dt.timezone.utc):%Y%m%dT%H%M%S}@{DOMAIN}>", start


def subject(payload, start):
    common = payload.get("commonLabels") or {}
    alerts = payload.get("alerts") or []
    name = common.get("alertname") or (alerts[0]["labels"].get("alertname", "alert") if alerts else "alert")
    if os.environ.get("WHERE_LABELS"):                # aauti: the WHERE_LABELS all the group's alerts share
        if len(alerts) == 1:
            common = {**alerts[0].get("labels", {}), **common}
        place = where(common)
        return one_line(f"{SUBJECT}: {name}" + (f" \u2014 {place}" if place else "") +
                        f" (started {start.astimezone(IST):%d %b})")
    env = common.get("env") or (alerts[0]["labels"].get("env", "") if alerts else "")
    if common.get("service"):
        svc = f" / {common['service']}"
    elif any(a.get("labels", {}).get("service") for a in alerts):
        svc = " / multiple services"
    else:
        svc = ""
    # \u2014 = em dash. Keep this file pure ASCII: deploy.ps1 pipes it through PowerShell, which
    # mangles non-ASCII on a non-UTF-8 console (on 2026-12-09 the dash arrived as 3 garbage characters).
    return one_line(f"{SUBJECT}: {name} \u2014 {env}{svc} (started {start.astimezone(IST):%d %b})")


def stale(entry, payload):
    """The open thread belongs to an earlier incident whose resolved e-mail never came (see STALE)."""
    starts = [t for t in (ts(a.get("startsAt")) for a in payload.get("alerts") or []) if t]
    return payload.get("status") == "firing" and bool(starts) and min(starts) - ts(entry["last"]) > STALE


def ordered(payload):
    alerts = payload.get("alerts") or []
    return [a for a in alerts if a.get("status") == "firing"] + [a for a in alerts if a.get("status") != "firing"]


def text_body(payload, now):
    out = []
    for a in ordered(payload):
        lab, ann = a.get("labels", {}), a.get("annotations", {})
        start, end = ts(a.get("startsAt")), ts(a.get("endsAt"))
        firing = a.get("status") == "firing"
        out.append(f"{'ALERT FIRING' if firing else 'RESOLVED'}: {lab.get('alertname', '')}\n")
        if not firing:
            out.append(resolve_note(a)[1] + "\n")
        out.append(f"Summary: {ann.get('summary', '')}")
        out.append(f"Where: {where(lab)}")
        out.append(f"Severity: {lab.get('severity', '')}")
        if start:
            out.append(f"Started: {ist(start)}")
        if not firing and start and end:
            out += [f"Resolved: {ist(end)}", f"Lasted: {dur(end - start)}"]
        if start:
            out.append(f"Observed {dur(now - start)} before this notification was delivered, at {utc(start)}")
        if ann.get("description"):
            out += ["", "Description:", ann["description"]]
        out += ["", "Labels:"] + [f"{k} = {v}" for k, v in sorted(lab.items())]
        if a.get("generatorURL"):
            out += ["", f"View alert: {a['generatorURL']}"]
        if os.environ.get("EMAIL_LINKS") == "1":
            for label, url in (("Dashboard", dashboard_url(lab, start, None if firing else end)), ("Runbook", runbook_url(ann, lab))):
                if url:
                    out.append(f"{label}: {url}")
        out += ["", "-" * 40, ""]
    out.append(f"Grafana: {os.environ.get('GRAFANA_URL', 'https://' + DOMAIN)}")
    return "\n".join(out)


TD_K = 'width="130" valign="top" style="padding:9px 18px; border-top:1px solid #eaeef2; color:#57606a; font-weight:bold;"'
TD_V = 'valign="top" style="padding:9px 18px 9px 0; border-top:1px solid #eaeef2;"'


def html_body(payload, now):
    e = lambda s: html.escape(str(s))
    firing_n = sum(a.get("status") == "firing" for a in payload.get("alerts") or [])
    resolved_n = len(payload.get("alerts") or []) - firing_n
    head = " and ".join(x for x in (
        f'<strong style="color:#c62828;">{firing_n} firing</strong>' if firing_n else "",
        f'<strong style="color:#2e7d32;">{resolved_n} resolved</strong>' if resolved_n else "") if x)
    cards = []
    for a in ordered(payload):
        lab, ann = a.get("labels", {}), a.get("annotations", {})
        start, end = ts(a.get("startsAt")), ts(a.get("endsAt"))
        firing = a.get("status") == "firing"
        rows = [("Summary", ann.get("summary", "")), ("Where", where(lab)), ("Severity", lab.get("severity", ""))]
        if start:
            rows.append(("Started", ist(start)))
        if not firing and start and end:
            rows += [("Resolved", ist(end)), ("Lasted", dur(end - start))]
        if start:
            rows.append(("Observed", f"{dur(now - start)} before this notification was delivered, at {utc(start)}"))
        c = [f'<tr><td colspan="2" style="background-color:{"#c62828" if firing else "#2e7d32"}; color:#ffffff; padding:14px 18px; font-size:17px; font-weight:bold;">'
             f'{"ALERT FIRING" if firing else "RESOLVED"}: {e(lab.get("alertname", ""))}</td></tr>']
        if not firing:
            kind, note = resolve_note(a)
            colors = "background-color:#fff8e1; color:#7a4f00;" if kind == "warn" else "background-color:#e8f5e9; color:#1b5e20;"
            c.append(f'<tr><td colspan="2" style="padding:12px 18px; {colors}">{e(note)}</td></tr>')
        c += [f"<tr><td {TD_K}>{e(k)}</td><td {TD_V}>{e(v)}</td></tr>" for k, v in rows]
        if ann.get("description"):
            details, rest = split_description(ann["description"])
            c.append(f'<tr><td colspan="2" style="padding:12px 18px 4px 18px; border-top:1px solid #eaeef2; color:#57606a; font-weight:bold;">Description</td></tr>')
            if details:
                drows = "".join(f'<tr><td width="130" style="padding:6px 10px; background-color:#f6f8fa; border-bottom:1px solid #eaeef2; color:#57606a;">{e(k)}</td>'
                                f'<td style="padding:6px 10px; border-bottom:1px solid #eaeef2;">{e(v)}</td></tr>' for k, v in details)
                c.append(f'<tr><td colspan="2" style="padding:4px 18px 8px 18px;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #eaeef2; font-size:13px;">{drows}</table></td></tr>')
            if rest:
                c.append(f'<tr><td colspan="2" style="padding:0 18px 12px 18px; line-height:1.5;">{"<br>".join(e(x) for x in rest.splitlines())}</td></tr>')
        labels = "".join(f'<tr><td width="130" style="padding:6px 10px; background-color:#f6f8fa; border-bottom:1px solid #eaeef2; color:#57606a;">{e(k)}</td>'
                         f'<td style="padding:6px 10px; border-bottom:1px solid #eaeef2;">{e(v)}</td></tr>' for k, v in sorted(lab.items()))
        c.append(f'<tr><td colspan="2" style="padding:12px 18px 6px 18px; border-top:1px solid #eaeef2; color:#57606a; font-weight:bold;">Labels</td></tr>'
                 f'<tr><td colspan="2" style="padding:0 18px 14px 18px;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #eaeef2; font-size:13px;">{labels}</table></td></tr>')
        buttons = []
        if a.get("generatorURL"):
            buttons.append(f'<a href="{e(a["generatorURL"])}" style="display:inline-block; background-color:#1f6feb; color:#ffffff; text-decoration:none; padding:9px 18px; border-radius:4px; font-weight:bold;">View alert</a>')
        if os.environ.get("EMAIL_LINKS") == "1":      # aauti: Dashboard / Runbook in the e-mail too
            for label, url in (("Dashboard", dashboard_url(lab, start, None if firing else end)), ("Runbook", runbook_url(ann, lab))):
                if url:
                    buttons.append(f'<a href="{e(url)}" style="display:inline-block; background-color:#ffffff; color:#1f6feb; text-decoration:none; padding:8px 17px; border:1px solid #1f6feb; border-radius:4px; font-weight:bold;">{label}</a>')
        if firing and a.get("silenceURL"):
            buttons.append(f'<a href="{e(a["silenceURL"])}" style="display:inline-block; background-color:#ffffff; color:#1f6feb; text-decoration:none; padding:8px 17px; border:1px solid #1f6feb; border-radius:4px; font-weight:bold;">Silence</a>')
        if buttons:
            c.append(f'<tr><td colspan="2" style="padding:4px 18px 18px 18px;">{"&nbsp;".join(buttons)}</td></tr>')
        cards.append('<tr><td style="padding:0 0 20px 0;"><table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
                     'style="background-color:#ffffff; border:1px solid #d0d7de;">' + "".join(c) + "</table></td></tr>")
    grafana = e(os.environ.get("GRAFANA_URL", "https://" + DOMAIN))
    return ('<!doctype html><html lang="en"><head><meta http-equiv="Content-Type" content="text/html; charset=UTF-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"></head>'
            '<body style="margin:0; padding:0; background-color:#f4f5f7;">'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background-color:#f4f5f7;"><tr><td align="center" style="padding:24px 12px;">'
            '<table role="presentation" width="640" cellpadding="0" cellspacing="0" border="0" style="width:640px; max-width:640px; font-family:Segoe UI, Helvetica, Arial, sans-serif; font-size:14px; color:#1f2328;">'
            f'<tr><td style="padding:0 0 16px 0; font-size:13px; color:#57606a;">{BRAND} Monitoring &middot; {head}</td></tr>'
            + "".join(cards) +
            f'<tr><td style="font-size:12px; color:#8c959f;">Sent by the {BRAND} alert relay &middot; <a href="{grafana}" style="color:#8c959f;">{grafana.replace("https://", "")}</a></td></tr>'
            "</table></td></tr></table></body></html>")


def build(payload, now=None):
    """-> (EmailMessage, thread id, is_first, record, Teams thread or None). Reads open_threads only;
    call record() after the e-mail was sent, so a failed send (Grafana retries) changes nothing.
    Caller holds `lock`."""
    now = now or dt.datetime.now(dt.timezone.utc)
    group, fps = group_of(payload), fps_of(payload)
    resolved = payload.get("status") == "resolved"
    # An open thread for this alert group wins over the calculated id: an alert that clears and
    # fires again inside one Grafana group interval gets a new startsAt, and Grafana sends no
    # e-mail for that (2026-12-09, dev "Service down": firing 11:59, flapped, resolved e-mail
    # carried startsAt 12:05 and was a reply to an e-mail that never existed).
    entry = open_thread(group, fps)
    if entry and stale(entry, payload):
        log("old thread closed: new incident, its resolved e-mail never came", thread=entry["root"], last=entry["last"])
        entry = None                                 # record() replaces / empties it
    if entry:
        root, start, first = entry["root"], ts(entry["start"]), False
        subj = one_line(entry.get("subject") or subject(payload, start))   # the thread keeps its first subject
    else:
        root, start = thread_of(payload)
        subj = subject(payload, start)
        # No open thread. Firing: this is the first e-mail. Resolved: if the stored state is known,
        # the firing e-mail never went out (send failed for good, or before the relay existed), so
        # send this one on its own instead of as a reply to nothing. If the state could not be
        # loaded, guess: reply to the calculated id (right unless the alert flapped).
        first = not resolved or state_ok

    def record():
        # An alert belongs to one open thread only: this group's. Older threads give its alerts up
        # and close when none are left (after a group_by change), so they can't catch a later incident.
        for k, v in list(open_threads.items()):
            if k != group and v.get("fps"):
                v["fps"] = [f for f in v["fps"] if f not in fps]
                if not v["fps"]:
                    del open_threads[k]
        if resolved:
            open_threads.pop(group, None)                    # group fully clear: next firing = new thread
            if not state_ok:
                gone.add(group)
        else:
            open_threads[group] = {"root": root, "start": start.isoformat(), "last": now.isoformat(), "fps": fps,
                                   "subject": subj}
            if entry and entry.get("teams"):                 # the Teams thread continues too
                open_threads[group]["teams"] = entry["teams"]
        for k in [k for k, v in open_threads.items() if now - ts(v["last"]) > KEEP]:
            del open_threads[k]                              # not heard of for 30 days
        save_state()

    m = EmailMessage()
    m["Subject"] = subj if first else f"Re: {subj}"
    m["From"] = formataddr((os.environ.get("SMTP_FROM_NAME", f"{BRAND} Monitoring"), os.environ.get("SMTP_FROM") or os.environ["SMTP_USER"]))
    m["To"] = ", ".join(recipients())
    m["Date"] = formatdate(localtime=False)
    if first:
        m["Message-ID"] = root
    else:
        m["Message-ID"] = f"<{BRAND.lower()}-{now:%Y%m%dT%H%M%S}-{secrets.token_hex(6)}@{DOMAIN}>"
        m["In-Reply-To"] = root
        m["References"] = root
    m["Thread-Topic"] = subj
    m[f"X-{BRAND}-Thread"] = root
    m.set_content(text_body(payload, now))
    m.add_alternative(html_body(payload, now), subtype="html")
    return m, root, first, record, (entry or {}).get("teams")


def recipients():
    return [x for x in re.split(r"[;,\s]+", os.environ.get("ALERT_EMAILS", "")) if x]


def send(m):
    """Raises if the e-mail was not accepted. Not after: once the server took it (send_message
    returned), a failed QUIT (slow / non-221 goodbye) is logged only. `with smtplib.SMTP` raised it,
    the webhook got a 500 and Grafana sent the same "first" e-mail again."""
    host, _, port = os.environ["SMTP_HOST"].partition(":")
    s = smtplib.SMTP(host, int(port or 587), timeout=30)
    try:
        if os.environ.get("SMTP_TLS", "starttls") != "none":
            s.starttls()
        if os.environ.get("SMTP_PASSWORD"):
            s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        s.send_message(m)
    except BaseException:
        s.close()
        raise
    try:
        s.quit()
    except Exception as ex:                          # noqa: BLE001 - the e-mail is accepted
        log("smtp quit failed after the e-mail was accepted (ignored)", error=f"{type(ex).__name__}: {ex}")
        s.close()


def teams_on():
    return all(os.environ.get(k) for k in ("TEAMS_APP_ID", "TEAMS_APP_PASSWORD", "TEAMS_TENANT_ID", "TEAMS_CHANNEL_ID"))


def runbook_titles():
    try:
        return json.loads(os.environ.get("RUNBOOK_TITLES") or "{}")
    except ValueError:
        return {}


def runbook_url(ann, lab=None):
    """The rule's runbook in the repo, from its "runbook" annotation, else (aauti) from its title through
    RUNBOOK_TITLES; None if it has neither."""
    m = re.search(r"runbooks/[\w.-]+\.md", ann.get("runbook", ""))
    if m:
        return RUNBOOK_BASE + m.group(0)
    slug = runbook_titles().get((lab or {}).get("alertname", ""))
    return f"{RUNBOOK_BASE}runbooks/{slug}.md" if slug else None


def dashboard_url(lab, start, end):
    """The dashboard for this alert (dashboards/generate.py uids), around the time it fired: Kafka
    alerts -> Kafka board, one service -> Service Drilldown for it, else the env's Overview."""
    env = lab.get("env")
    frm = int((start - dt.timedelta(minutes=30)).timestamp() * 1000) if start else None
    to = int((end + dt.timedelta(minutes=15)).timestamp() * 1000) if end else "now"
    rng = f"from={frm}&to={to}" if frm else "from=now-1h&to=now"
    if os.environ.get("DASHBOARD_UID"):
        # Menthra: one board with Environment / Service variables (Zorvi Env-switch pattern).
        pairs = [p.split("=", 1) for p in os.environ.get("DASHBOARD_VARS", "env=env,service=service").split(",") if "=" in p]
        var = "".join(f"&var-{v.strip()}=" + urllib.parse.quote(lab[k.strip()]) for v, k in pairs if lab.get(k.strip()))
        return f"{os.environ.get('GRAFANA_URL', 'https://' + DOMAIN).rstrip('/')}/d/{os.environ['DASHBOARD_UID']}?orgId=1&{rng}{var}"
    if env not in ("prod", "dev") or BRAND != "Zorvi":   # Menthra without DASHBOARD_UID: no Dashboard link
        return None
    if "kafka" in lab.get("tenant", ""):
        uid, var = f"zorvi-kafka-{env}-overview", ""
    elif lab.get("service"):
        uid, var = f"zorvi-{env}-service", "&var-service=" + urllib.parse.quote(lab["service"])
    else:
        uid, var = f"zorvi-{env}-overview", ""
    frm = int((start - dt.timedelta(minutes=30)).timestamp() * 1000) if start else None
    to = int((end + dt.timedelta(minutes=15)).timestamp() * 1000) if end else "now"
    rng = f"from={frm}&to={to}" if frm else "from=now-1h&to=now"
    return f"{os.environ.get('GRAFANA_URL', 'https://' + DOMAIN).rstrip('/')}/d/{uid}?orgId=1&{rng}{var}"


def tb(text, **kw):
    """Adaptive Card TextBlock (wraps). Teams renders markdown in it: only for our own fixed text."""
    return {"type": "TextBlock", "text": str(text), "wrap": True, **kw}


RUN_KEYS = ("weight", "size", "color", "isSubtle")


def rt(text, **kw):
    """Text from an alert (labels, summary, description) as a RichTextBlock: its TextRun is plain text,
    so a "[x](https://...)" or "**" in a label shows as typed, not as a link / bold (TextBlock is markdown)."""
    run = {"type": "TextRun", "text": str(text), **{k: v for k, v in kw.items() if k in RUN_KEYS}}
    return {"type": "RichTextBlock", "inlines": [run], **{k: v for k, v in kw.items() if k not in RUN_KEYS}}


def tb_table(rows, key_style=None):
    """Two-column Adaptive Card table with grid lines (key | value), like the e-mail's tables.
    Keys and values come from the alert (label names / values): plain text, values cut at TEAMS_VALUE."""
    cell = lambda items, style=None: {"type": "TableCell", "items": items, **({"style": style} if style else {})}
    return {"type": "Table", "columns": [{"width": 1}, {"width": 3}], "firstRowAsHeader": False,
            "showGridLines": True, "gridStyle": "default", "spacing": "Small",
            "rows": [{"type": "TableRow", "cells": [cell([rt(clip(k, TEAMS_VALUE), weight="Bolder", isSubtle=True)], key_style),
                                                    cell([rt(clip(v, TEAMS_VALUE))])]}
                     for k, v in rows]}


def teams_alert(a, now, brief=False):
    """One alert as a card section, laid out like its e-mail card: a red / green header band, the
    resolve note band, a fields table, description, a labels table, then the buttons. brief: without
    description and labels (one alert alone was over TEAMS_BYTES; the e-mail has them)."""
    lab, ann = a.get("labels", {}), a.get("annotations", {})
    start, end = ts(a.get("startsAt")), ts(a.get("endsAt"))
    firing = a.get("status") == "firing"
    items = [{"type": "Container", "style": "attention" if firing else "good", "bleed": True,
              "items": [rt(f"{'ALERT FIRING' if firing else 'RESOLVED'}: {clip(lab.get('alertname', ''), TEAMS_VALUE)}",
                           weight="Bolder", size="Large", color="Attention" if firing else "Good")]}]
    if not firing:
        kind, note = resolve_note(a)
        items.append({"type": "Container", "style": "warning" if kind == "warn" else "good", "spacing": "None",
                      "bleed": True, "items": [rt(clip(note, TEAMS_VALUE))]})
    rows = [("Summary", ann.get("summary", "")), ("Where", where(lab)), ("Severity", lab.get("severity", ""))]
    if start:
        rows.append(("Started", ist(start)))
    if firing and start:
        rows.append(("Firing for", dur(now - start)))
    if not firing and start and end:
        rows += [("Resolved", ist(end)), ("Lasted", dur(end - start))]
    items.append(tb_table([(k, v) for k, v in rows if v]))
    if brief:
        items.append(tb("Description and labels are too long for Teams: they are in the e-mail.", isSubtle=True, spacing="Medium"))
    elif ann.get("description"):
        details, rest = split_description(ann["description"])
        items.append(tb("Description", weight="Bolder", isSubtle=True, spacing="Medium"))
        if details:
            items.append(tb_table(details, key_style="emphasis"))
        if rest:
            items.append(rt(clip(rest, TEAMS_TEXT), spacing="Small"))
    if lab and not brief:
        items += [tb("Labels", weight="Bolder", isSubtle=True, spacing="Medium"),
                  tb_table(sorted(lab.items()), key_style="emphasis")]
    acts = []
    if a.get("generatorURL"):
        acts.append({"type": "Action.OpenUrl", "title": "View alert", "url": a["generatorURL"], "style": "positive"})
    dash = dashboard_url(lab, start, None if firing else end)
    if dash:
        acts.append({"type": "Action.OpenUrl", "title": "Dashboard", "url": dash})
    rb = runbook_url(ann, lab)
    if rb:
        acts.append({"type": "Action.OpenUrl", "title": "Runbook", "url": rb})
    if firing and a.get("silenceURL"):
        acts.append({"type": "Action.OpenUrl", "title": "Silence", "url": a["silenceURL"]})
    if acts:
        items.append({"type": "ActionSet", "actions": acts, "spacing": "Medium"})
    return {"type": "Container", "separator": True, "spacing": "Large", "items": items}


def card_size(card):
    return len(json.dumps(card, separators=(",", ":")))


def teams_card(payload, now, title=None):
    """The notification as a Bot Framework message with one Adaptive Card, laid out like the e-mail
    (title only on a thread's first post; the replies sit under it): "Zorvi Monitoring - n firing and
    n resolved" in colour, one section per alert (teams_alert), a footer. At most TEAMS_MAX alerts and
    TEAMS_BYTES of JSON (Teams refuses bot messages over ~28 KB); the rest is counted, the e-mail has all."""
    alerts = ordered(payload)
    firing_n = sum(a.get("status") == "firing" for a in alerts)
    counts = [r for r in (
        {"type": "TextRun", "text": f"{firing_n} firing", "weight": "Bolder", "color": "Attention"} if firing_n else None,
        {"type": "TextRun", "text": " and ", "isSubtle": True} if firing_n and len(alerts) > firing_n else None,
        {"type": "TextRun", "text": f"{len(alerts) - firing_n} resolved", "weight": "Bolder", "color": "Good"}
        if len(alerts) > firing_n else None) if r]
    body = [rt(clip(title, TEAMS_VALUE), weight="Bolder", size="Medium")] if title else []
    body.append({"type": "RichTextBlock", "inlines": [{"type": "TextRun", "text": f"{BRAND} Monitoring \u00b7 ", "isSubtle": True}] + counts})
    grafana = os.environ.get("GRAFANA_URL", "https://" + DOMAIN)
    foot = tb(f"Sent by the {BRAND} alert relay \u00b7 [{grafana.replace('https://', '')}]({grafana})",
              size="Small", isSubtle=True, spacing="Large")
    card = {"type": "AdaptiveCard", "$schema": "http://adaptivecards.io/schemas/adaptive-card.json",
            "version": "1.5", "msteams": {"width": "Full"}, "body": body}
    shown = 0
    for a in alerts[:TEAMS_MAX]:
        body.append(teams_alert(a, now))
        if card_size(card) > TEAMS_BYTES:
            body.pop()
            if shown:
                break
            body.append(teams_alert(a, now, brief=True))     # one alert alone too big (many / long labels)
        shown += 1
    if len(alerts) > shown:
        body.append(tb(f"... and {len(alerts) - shown} more alerts (all of them are in the e-mail and in Grafana)",
                       isSubtle=True, spacing="Large"))
    body.append(foot)
    first = alerts[0].get("labels", {}).get("alertname", "") if alerts else ""
    return {"type": "message", "summary": title or f"{payload.get('status', '').upper()}: {first}",
            "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive", "content": card}]}


def teams_call(path, body, deadline):
    """POST to the Bot Framework API (token fetched / cached first). Raises on any failure."""
    global teams_token
    left = lambda: max(0.5, min(5.0, deadline - time.monotonic()))
    tok, exp = teams_token
    if not tok or time.monotonic() > exp:
        form = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": os.environ["TEAMS_APP_ID"],
                                       "client_secret": os.environ["TEAMS_APP_PASSWORD"],
                                       "scope": "https://api.botframework.com/.default"}).encode()
        req = urllib.request.Request(f"{TEAMS_LOGIN}/{os.environ['TEAMS_TENANT_ID']}/oauth2/v2.0/token", data=form,
                                     method="POST", headers={"Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=left()) as r:
            t = json.loads(r.read())
        tok, exp = t["access_token"], time.monotonic() + int(t.get("expires_in") or 3600) - 300
        teams_token = (tok, exp)
    svc = os.environ.get("TEAMS_SERVICE_URL", "https://smba.trafficmanager.net/teams/").rstrip("/")
    req = urllib.request.Request(svc + path, data=json.dumps(body, separators=(",", ":")).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=left()) as r:
        raw = r.read()
    return json.loads(raw) if raw.strip() else {}


def teams_post(payload, tid, title, now, deadline):
    """A reply in Teams thread tid, or (tid None) a new channel post. -> the thread's id."""
    if tid:
        teams_call(f"/v3/conversations/{urllib.parse.quote(tid, safe='')}/activities", teams_card(payload, now), deadline)
        return tid
    tenant = os.environ["TEAMS_TENANT_ID"]
    r = teams_call("/v3/conversations", {"isGroup": True, "tenantId": tenant, "activity": teams_card(payload, now, title),
                                         "channelData": {"channel": {"id": os.environ["TEAMS_CHANNEL_ID"]},
                                                         "tenant": {"id": tenant}}}, deadline)
    cid = r["id"]
    if ";messageid=" not in cid and r.get("activityId"):        # replies go to "<channel>;messageid=<post>"
        cid = f"{cid};messageid={r['activityId']}"
    return cid


def teams(payload, group, tid, title, now=None):
    """After the e-mail went out (caller holds `lock`). Posts / replies in Teams within TEAMS_BUDGET;
    on success remembers the thread in the open thread. Never raises."""
    global teams_token
    now = now or dt.datetime.now(dt.timezone.utc)
    deadline = time.monotonic() + TEAMS_BUDGET
    tries = [tid, tid, None] if tid else [None, None]    # a reply that keeps failing (post deleted?): new post
    err = None
    for i, t in enumerate(tries):
        if i and time.monotonic() + TEAMS_PAUSE >= deadline:
            break
        if i:
            time.sleep(TEAMS_PAUSE)
        try:
            new = teams_post(payload, t, title, now, deadline)
        except Exception as ex:                      # noqa: BLE001
            err = f"{type(ex).__name__}: {ex}"
            if isinstance(ex, urllib.error.HTTPError) and ex.code == 401:
                teams_token = (None, 0.0)            # expired / revoked: fetch a new one next try
            continue
        if payload.get("status") != "resolved" and group in open_threads and open_threads[group].get("teams") != new:
            open_threads[group]["teams"] = new
            save_state()
        log("teams posted", teams_thread=new, first=t is None, status=payload.get("status"),
            **({"note": "reply failed, posted new"} if tid and t is None else {}))
        return
    log("teams failed", error=err, teams_thread=tid, status=payload.get("status"))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):                       # no default access log (would show nothing useful)
        pass

    def reply(self, code, text):
        body = text.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/healthz":                  # liveness: the process answers
            return self.reply(200, "ok")
        if self.path == "/readyz":                   # readiness: the open threads are loaded
            return self.reply(200, "ok") if ready() else self.reply(503, "state not loaded")
        self.reply(404, "not found")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > MAX_BODY:
            self.close_connection = True
            return self.reply(400, "bad length")
        # Read the body before any reply: closing with unread data resets the connection (seen on
        # Windows), and the caller gets "connection aborted" instead of the 401 / 404.
        raw = self.rfile.read(length)
        if self.path != "/alert":
            return self.reply(404, "not found")
        token = os.environ.get("RELAY_TOKEN", "")
        if token and not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token}"):
            log("rejected: bad token", peer=self.client_address[0])
            return self.reply(401, "unauthorized")
        if not ready():                              # don't send from empty memory; Grafana retries
            log("not ready: state not loaded", status=503)
            return self.reply(503, "state not loaded")
        try:
            payload = json.loads(raw)
            with lock:
                m, root, first, record, tid = build(payload)
                send(m)
                record()                             # only after the e-mail went out
                log("sent", thread=root, first=first, status=payload.get("status"),
                    alerts=len(payload.get("alerts") or []), subject=m["Subject"])
                if teams_on():                       # the e-mail is out: Teams must not cause a retry
                    try:
                        teams(payload, group_of(payload), tid, str(m["Subject"]).removeprefix("Re: "))
                    except Exception as ex:          # noqa: BLE001 - a bug here must not resend the e-mail
                        log("teams failed", error=f"{type(ex).__name__}: {ex}")
        except Exception as ex:                      # noqa: BLE001 - 5xx makes Grafana retry
            log("send failed", error=f"{type(ex).__name__}: {ex}")
            return self.reply(500, "send failed")
        self.reply(200, "sent")


def main():
    for k in ("SMTP_HOST", "SMTP_USER"):
        if not os.environ.get(k):
            sys.exit(f"{k} is not set")
    if not recipients():
        sys.exit("ALERT_EMAILS is not set")
    global store, since
    if os.environ.get("STATE_FILE"):                 # both set: file, moved once from the ConfigMap
        cm, path = os.environ.get("STATE_CONFIGMAP"), os.environ["STATE_FILE"]
        # The ConfigMap is only needed while the file does not exist (first start with the disk); after
        # that the relay never touches the Kubernetes API, so a missing token can't stop it starting.
        store = FileStore(path, ConfigMapStore(cm) if cm and not os.path.exists(path) else None)
    elif os.environ.get("STATE_CONFIGMAP"):
        store = ConfigMapStore(os.environ["STATE_CONFIGMAP"])
    since = time.monotonic()
    if store is not None:
        threading.Thread(target=state_worker, name="state", daemon=True).start()
    port = int(os.environ.get("PORT", "8080"))
    log("listening", port=port, recipients=len(recipients()), state=type(store).__name__ if store else "memory only",
        state_wait=STATE_WAIT, teams="on" if teams_on() else "off")
    ThreadingHTTPServer(("", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
