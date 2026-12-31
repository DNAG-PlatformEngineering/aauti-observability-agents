"""Local test for relay.py: no Docker, no network, nothing leaves this machine.

    python Monitoring/helm/relay/test_relay.py [output-dir]   (copied from Zorvi-Monitoring; checks the Zorvi defaults)

Starts a tiny SMTP catcher on 127.0.0.1 and the relay (state in a local file), posts Grafana webhook
payloads and checks:
  - the first firing e-mail carries the thread id as Message-ID
  - repeat and resolved e-mails are replies (In-Reply-To / References = thread id, "Re: " subject)
  - a new incident of the same alert starts a new thread
  - a flapped alert (resolved webhook with a later startsAt) still replies to the first e-mail,
    also after a relay restart (open threads reloaded from the state)
  - a failed send returns 500 and Grafana's retry is still the first e-mail
  - a route edited mid-incident (new groupKey, same alert group) keeps the thread
  - a resolved alert whose firing e-mail never went out is sent on its own
  - a wrong token is refused and sends nothing
  - dev group_by changed mid-incident (same alerts, split group, merged groups): the thread continues
    (alert fingerprints)
  - the state can't be loaded at start: not ready (503, nothing sent) until it loads; after STATE_WAIT
    it sends from memory and merges the stored threads in when they load; a failed save is retried
  - Teams (against a fake Entra ID + Bot Framework API): each incident one channel thread, repeats and
    resolved replies in it (also after a restart / group_by change); a failed e-mail posts nothing;
    Teams down never fails the webhook; a reply that keeps failing becomes a new thread; one token
  - review fixes (2026-12-16): a lost resolved e-mail (mute) does not chain the next incident; a bad SMTP
    goodbye after the e-mail was accepted is no failure; a line break in a label; one huge alert in
    Teams; markdown in labels shown as typed
Every caught e-mail is saved as .eml in the output dir (default: a temp dir) to open in Outlook.
Exit 0 = all checks passed.
"""
import datetime
import email
import email.policy
import http.server
import json
import os
import pathlib
import socket
import socketserver
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent   # relay.py sits next to this file (aauti hub)
caught = []


class SMTPCatcher(socketserver.StreamRequestHandler):
    """Just enough SMTP for smtplib: EHLO, MAIL, RCPT, DATA, QUIT."""
    fail_next = 0
    quit_code = 221                                      # 421: the server accepted the e-mail, then a bad goodbye

    def w(self, line):
        self.wfile.write((line + "\r\n").encode())

    def handle(self):
        self.w("220 catcher")
        while True:
            line = self.rfile.readline().decode(errors="replace").strip()
            if not line:
                return
            cmd = line.split(" ", 1)[0].upper()
            if cmd in ("EHLO", "HELO"):
                self.w("250 catcher")
            elif cmd == "DATA":
                self.w("354 go ahead")
                data = []
                while (d := self.rfile.readline()) not in (b".\r\n", b".\n", b""):
                    data.append(d[1:] if d.startswith(b"..") else d)
                if SMTPCatcher.fail_next:                        # simulate Mailgun refusing one e-mail
                    SMTPCatcher.fail_next -= 1
                    self.w("451 try again later")
                    continue
                caught.append(email.message_from_bytes(b"".join(data), policy=email.policy.default))
                self.w("250 queued")
            elif cmd == "QUIT":
                self.w(f"{SMTPCatcher.quit_code} bye")
                return
            else:
                self.w("250 ok")


class FakeKubeAPI(http.server.BaseHTTPRequestHandler):
    """One ConfigMap, GET + JSON merge-patch PATCH, like the Kubernetes API (for ConfigMapStore)."""
    data, calls = {}, []

    def log_message(self, *a):
        pass

    def answer(self):
        body = json.dumps({"kind": "ConfigMap", "data": FakeKubeAPI.data}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        FakeKubeAPI.calls.append(("GET", self.path, self.headers.get("Authorization"), None))
        self.answer()

    def do_PATCH(self):
        patch = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeKubeAPI.calls.append(("PATCH", self.path, self.headers.get("Authorization"), self.headers.get("Content-Type")))
        FakeKubeAPI.data.update(patch.get("data") or {})
        self.answer()


class FakeTeams(http.server.BaseHTTPRequestHandler):
    """Entra ID token endpoint + Bot Framework conversations API, like Teams (for the relay's Teams posts).
    calls: ("token", path, form, None, None) / ("post", path, body, Authorization, returned id)."""
    calls, fail_next, n = [], 0, 0

    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if FakeTeams.fail_next:                          # Teams / Entra down for a moment
            FakeTeams.fail_next -= 1
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path.endswith("/oauth2/v2.0/token"):
            FakeTeams.calls.append(("token", self.path, urllib.parse.parse_qs(raw.decode()), None, None))
            out = {"token_type": "Bearer", "expires_in": 3599, "access_token": "teams-token"}
        else:
            FakeTeams.n += 1
            out = {"id": f"19:chan@thread.tacv2;messageid={FakeTeams.n}", "activityId": str(FakeTeams.n)} \
                if self.path == "/v3/conversations" else {"id": str(FakeTeams.n)}
            FakeTeams.calls.append(("post", urllib.parse.unquote(self.path), json.loads(raw),
                                    self.headers.get("Authorization"), out["id"]))
        body = json.dumps(out).encode()
        self.send_response(200 if self.path.endswith("/token") or self.path == "/v3/conversations" else 201)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def alert(status, starts, ends=None, reason=None, service="kafka", name="kafka-service can't connect to Kafka"):
    ann = {"summary": "kafka-service logged 312 Kafka connection errors in 15m",
           "description": "kafka-service (kafkajs) cannot connect to the Kafka address in its configuration (KAFKA_BROKERS).\n"
                          "It gives up after ~10 minutes and stops logging.",
           "runbook": "runbooks/kafka-service-connection.md in the Zorvi-Grafana repo"}
    if reason:
        ann["grafana_state_reason"] = reason
    return {"status": status, "labels": {"alertname": name, "env": "dev",
            "grafana_folder": "Zorvi alerts", "service": service, "severity": "warning", "tenant": "zorvi-kafka-nonprod"},
            "annotations": ann, "startsAt": starts, "endsAt": ends or "0001-01-01T00:00:00Z",
            "generatorURL": "https://monitoring.zorvi.ai/alerting/grafana/zorvi-kafka-nonprod-kafka-connect/view?orgId=1",
            "fingerprint": f"fp-{name}-{service}", "silenceURL": "https://monitoring.zorvi.ai/alerting/silence/new?orgId=1"}


BY = ("alertname", "env", "grafana_folder", "service")       # dev group_by in deploy.ps1


def payload(status, alerts, route='{}/{env="dev"}', by=BY):
    """Grafana webhook body. groupLabels = the group_by labels of the alerts; groupKey = route
    matchers + labels, like Grafana's (editing a route changes it, the alert group stays the same)."""
    lab = alerts[0]["labels"]
    group = {k: lab[k] for k in by if k in lab}
    common = {k: v for k, v in lab.items() if all(a["labels"].get(k) == v for a in alerts)}
    return {"receiver": "zorvi-nonprod", "status": status, "orgId": 1, "alerts": alerts,
            "groupLabels": group, "commonLabels": common, "commonAnnotations": {},
            "externalURL": "https://monitoring.zorvi.ai/", "version": "1",
            "groupKey": route + ":{" + ", ".join(f'{k}="{v}"' for k, v in sorted(group.items())) + "}",
            "truncatedAlerts": 0, "title": "", "state": "", "message": ""}


class FlakyStore:
    """A state store that fails until .fail = False (Kubernetes API down / Role wrong)."""

    def __init__(self, data):
        self.data, self.fail = data, True

    def load(self):
        if self.fail:
            raise OSError("API unavailable")
        return json.loads(json.dumps(self.data))

    def save(self, threads):
        if self.fail:
            raise OSError("API unavailable")
        self.data = json.loads(json.dumps(threads))


def until(cond, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return bool(cond())


def http_get(port, path):
    try:
        return urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10).status
    except urllib.error.HTTPError as e:
        return e.code


def post(port, body, token):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/alert", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"})
    try:
        return urllib.request.urlopen(req, timeout=10).status
    except urllib.error.HTTPError as e:
        return e.code


def main():
    out = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp(prefix="zorvi-relay-test-"))
    out.mkdir(parents=True, exist_ok=True)
    smtp_port, relay_port = free_port(), free_port()
    threading.Thread(target=socketserver.ThreadingTCPServer(("127.0.0.1", smtp_port), SMTPCatcher).serve_forever, daemon=True).start()
    state = out / "state.json"
    state.unlink(missing_ok=True)
    teams_port = free_port()
    threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", teams_port), FakeTeams).serve_forever, daemon=True).start()
    os.environ.update(SMTP_HOST=f"127.0.0.1:{smtp_port}", SMTP_TLS="none", SMTP_USER="mukund@tryzorvi.com",
                      ALERT_EMAILS="a@example.com;b@example.com", RELAY_TOKEN="test-token", PORT=str(relay_port),
                      STATE_FILE=str(state), TEAMS_APP_ID="app-id", TEAMS_APP_PASSWORD="app-secret",
                      TEAMS_TENANT_ID="tenant-id", TEAMS_CHANNEL_ID="19:test@thread.tacv2",
                      TEAMS_SERVICE_URL=f"http://127.0.0.1:{teams_port}/")
    sys.path.insert(0, str(HERE))
    import relay
    relay.TEAMS_LOGIN, relay.TEAMS_PAUSE = f"http://127.0.0.1:{teams_port}", 0.05
    threading.Thread(target=relay.main, daemon=True).start()
    time.sleep(0.5)

    mails = {}                                       # step name -> caught e-mail (None = nothing sent)
    teams = {}                                       # step name -> the Teams posts it made

    def step(name, body, token="test-token"):
        n, k = len(caught), len(FakeTeams.calls)
        code = post(relay_port, body, token)
        time.sleep(0.05)
        mails[name] = caught[n] if len(caught) > n else None
        teams[name] = [c for c in FakeTeams.calls[k:] if c[0] == "post"]
        return code

    def restart():                                   # what a pod restart does to the relay's memory
        relay.open_threads.clear()
        relay.state_ok = False
        relay.load_state()

    a1 = "2026-12-09T06:35:10Z"
    codes = [step("01-firing", payload("firing", [alert("firing", a1)])),
             step("02-repeat", payload("firing", [alert("firing", a1)])),
             step("03-resolved-nodata", payload("resolved", [alert("resolved", a1, "2026-12-09T07:17:40Z", "NoData")])),
             step("04-new-incident", payload("firing", [alert("firing", "2026-12-10T05:00:00Z")]))]
    bad = step("05-bad-token", payload("firing", [alert("firing", a1)]), token="wrong")
    # 2026-12-09 real case: alert fires (11:59), clears and fires again inside the group interval
    # (no e-mail for that), resolves; the resolved webhook carries the second startsAt (12:05).
    # Here the relay also restarts in between: the open thread must come back from the state.
    sd = dict(service="email", name="Service down")
    step("06-flap-firing", payload("firing", [alert("firing", "2026-12-09T11:59:00Z", **sd)]))
    restart()
    step("07-flap-resolved-after-restart", payload("resolved", [alert("resolved", "2026-12-09T12:05:00Z", "2026-12-09T12:58:00Z", **sd)]))
    # Mailgun refuses the first firing e-mail; Grafana retries: the retry must still be the first e-mail.
    gw = dict(service="gateway", name="Gateway error rate high")
    SMTPCatcher.fail_next = 1
    failed = step("08-send-fails", payload("firing", [alert("firing", "2026-12-09T13:00:00Z", **gw)]))
    step("09-retry", payload("firing", [alert("firing", "2026-12-09T13:00:00Z", **gw)]))
    # A route was edited between firing and resolved (groupKey changes, the alert group doesn't).
    step("10-resolved-after-route-edit", payload("resolved", [alert("resolved", "2026-12-09T13:00:00Z", "2026-12-09T13:20:00Z", **gw)],
                                                 route='{}/{env="dev"}/{severity="warning"}'))
    # Resolved for an alert whose firing e-mail never went out (state known): sent on its own.
    step("11-resolved-without-firing", payload("resolved", [alert("resolved", "2026-12-09T14:00:00Z", "2026-12-09T14:10:00Z",
                                                                  service="user", name="Queue backing up")]))

    # dev group_by changed mid-incident. Same alerts, fewer group labels: the resolved still replies.
    df = dict(service="db", name="Disk full")
    step("12a-groupby-firing", payload("firing", [alert("firing", "2026-12-09T15:00:00Z", **df)]))
    step("12b-groupby-resolved", payload("resolved", [alert("resolved", "2026-12-09T15:00:00Z", "2026-12-09T15:30:00Z", **df)],
                                         by=("alertname", "env")))
    # Split: one group of two alerts, then group_by adds service; both new groups continue the thread.
    px, py = dict(service="x", name="Pod restarting"), dict(service="y", name="Pod restarting")
    step("13a-split-firing", payload("firing", [alert("firing", "2026-12-09T16:00:00Z", **px), alert("firing", "2026-12-09T16:01:00Z", **py)],
                                     by=("alertname", "env")))
    step("13b-split-x-firing", payload("firing", [alert("firing", "2026-12-09T16:00:00Z", **px)]))
    step("13c-split-y-resolved", payload("resolved", [alert("resolved", "2026-12-09T16:01:00Z", "2026-12-09T16:20:00Z", **py)]))
    step("13d-split-x-resolved", payload("resolved", [alert("resolved", "2026-12-09T16:00:00Z", "2026-12-09T16:25:00Z", **px)]))
    # Merge: two open groups, then group_by drops service; one e-mail continues the older thread.
    qp, qq = dict(service="p", name="Queue lag"), dict(service="q", name="Queue lag")
    step("14a-merge-p-firing", payload("firing", [alert("firing", "2026-12-09T17:00:00Z", **qp)]))
    step("14b-merge-q-firing", payload("firing", [alert("firing", "2026-12-09T17:10:00Z", **qq)]))
    step("14c-merged-resolved", payload("resolved", [alert("resolved", "2026-12-09T17:00:00Z", "2026-12-09T17:40:00Z", **qp),
                                                     alert("resolved", "2026-12-09T17:10:00Z", "2026-12-09T17:40:00Z", **qq)],
                                        by=("alertname", "env")))

    checks = []
    ok = lambda name, cond: checks.append((name, bool(cond)))
    is_reply_to = lambda m, first: m is not None and first is not None and m["In-Reply-To"] == first["Message-ID"] == m["References"] \
        and m["Message-ID"] != first["Message-ID"] and m["Subject"] == "Re: " + first["Subject"]
    f, r, res, new = (mails[k] for k in ("01-firing", "02-repeat", "03-resolved-nodata", "04-new-incident"))
    ok("relay.py is pure ASCII (deploy pipes it through PowerShell)", (HERE / "relay.py").read_bytes().isascii())
    ok("all four posts accepted (200)", codes == [200] * 4 and all((f, r, res, new)))
    ok("wrong token refused (401), nothing sent", bad == 401 and mails["05-bad-token"] is None)
    if all((f, r, res, new)):
        root = f["Message-ID"]
        ok("firing: Message-ID is the thread id", root and root.startswith("<zorvi-") and "-20261209T063510@" in root)
        ok("firing: no In-Reply-To", f["In-Reply-To"] is None)
        ok("repeat: reply to the firing e-mail", is_reply_to(r, f))
        ok("resolved: reply to the firing e-mail", is_reply_to(res, f))
        ok("subject text", f["Subject"] == "Zorvi alert: kafka-service can't connect to Kafka — dev / kafka (started 09 Dec)")
        ok("resolved body: no-data note, IST times, Lasted",
           all(x in res.get_body(("plain",)).get_content() for x in
               ("Resolved because the query returned no data", "Started: 09 Dec 2026, 12:05 IST", "Resolved: 09 Dec 2026, 12:47 IST", "Lasted: 42m30s")))
        ok("HTML part present with table", "<table" in f.get_body(("html",)).get_content())
        ok("new incident: new thread, not a reply", new["Message-ID"] != root and new["In-Reply-To"] is None)
        ok("recipients", f["To"] == "a@example.com, b@example.com")
    ff, fr = mails["06-flap-firing"], mails["07-flap-resolved-after-restart"]
    ok("flapped alert + relay restart: resolved still replies to the first e-mail",
       ff is not None and "-20261209T115900@" in ff["Message-ID"] and is_reply_to(fr, ff))
    retry = mails["09-retry"]
    ok("failed send: 500 (Grafana retries), retry is the first e-mail",
       failed == 500 and mails["08-send-fails"] is None and retry is not None and retry["In-Reply-To"] is None
       and "-20261209T130000@" in retry["Message-ID"] and not retry["Subject"].startswith("Re:"))
    ok("route edited mid-incident: resolved still replies", is_reply_to(mails["10-resolved-after-route-edit"], retry))
    lone = mails["11-resolved-without-firing"]
    ok("resolved with no firing e-mail: sent on its own, not as a reply",
       lone is not None and lone["In-Reply-To"] is None and not lone["Subject"].startswith("Re:"))
    ok("group_by changed mid-incident: resolved still replies", is_reply_to(mails["12b-groupby-resolved"], mails["12a-groupby-firing"]))
    m13 = [mails[k] for k in ("13a-split-firing", "13b-split-x-firing", "13c-split-y-resolved", "13d-split-x-resolved")]
    ok("group split by a group_by change: both new groups reply to the old thread",
       m13[0] is not None and m13[0]["In-Reply-To"] is None and all(is_reply_to(m, m13[0]) for m in m13[1:]))
    m14 = [mails[k] for k in ("14a-merge-p-firing", "14b-merge-q-firing", "14c-merged-resolved")]
    ok("groups merged by a group_by change: e-mail replies to the older thread",
       all(m is not None for m in m14) and m14[1]["In-Reply-To"] is None and is_reply_to(m14[2], m14[0]))

    # Teams: the same threads as the e-mails, in a channel.
    one = lambda name: teams[name][0] if len(teams.get(name) or []) == 1 else None
    started = lambda c: c[4] if c and c[1] == "/v3/conversations" else None       # new post -> its thread
    replies_to = lambda c, tid: c is not None and tid is not None and c[1] == f"/v3/conversations/{tid}/activities"
    text = lambda c: json.dumps(c[2], ensure_ascii=False) if c else ""
    txt = lambda b: b.get("text") or "".join(r.get("text", "") for r in b.get("inlines") or [])   # TextBlock / RichTextBlock
    t01 = one("01-firing")
    ok("teams: firing starts a channel thread (channel, tenant, card titled with the subject)",
       started(t01) and f is not None and t01[2]["channelData"]["channel"]["id"] == "19:test@thread.tacv2"
       and t01[2]["tenantId"] == "tenant-id" == t01[2]["channelData"]["tenant"]["id"]
       and txt(t01[2]["activity"]["attachments"][0]["content"]["body"][0]) == f["Subject"])
    ok("teams: repeat and resolved are replies in that thread; resolved card has the no-data note",
       replies_to(one("02-repeat"), started(t01)) and replies_to(one("03-resolved-nodata"), started(t01))
       and "RESOLVED" in text(one("03-resolved-nodata")) and "Resolved because the query returned no data" in text(one("03-resolved-nodata")))
    ok("teams: new incident starts a new Teams thread", started(one("04-new-incident")) not in (None, started(t01)))
    ok("teams: flapped alert + relay restart: resolved replies in the same Teams thread",
       replies_to(one("07-flap-resolved-after-restart"), started(one("06-flap-firing"))))
    ok("teams: failed e-mail posts nothing; Grafana's retry starts the Teams thread, the resolved replies in it",
       teams["08-send-fails"] == [] and started(one("09-retry")) and replies_to(one("10-resolved-after-route-edit"), started(one("09-retry"))))
    ok("teams: resolved with no firing post: a new post", started(one("11-resolved-without-firing")))
    ok("teams: group_by changes (same alerts, split, merge): replies in the old Teams thread",
       replies_to(one("12b-groupby-resolved"), started(one("12a-groupby-firing")))
       and all(replies_to(one(k), started(one("13a-split-firing"))) for k in ("13b-split-x-firing", "13c-split-y-resolved", "13d-split-x-resolved"))
       and replies_to(one("14c-merged-resolved"), started(one("14a-merge-p-firing"))))
    saved = json.loads(state.read_text(encoding="utf-8")) if state.exists() else None
    ok("state file: only the still-open incident (04) left, with its Teams thread", saved is not None and len(saved) == 1
       and next(iter(saved.values()))["root"] == new["Message-ID"]
       and next(iter(saved.values())).get("teams") == started(one("04-new-incident")))
    # ConfigMapStore (what the pod uses) against a fake Kubernetes API: save, then load back.
    api_port = free_port()
    threading.Thread(target=http.server.ThreadingHTTPServer(("127.0.0.1", api_port), FakeKubeAPI).serve_forever, daemon=True).start()
    sa = out / "serviceaccount"
    sa.mkdir(exist_ok=True)
    (sa / "namespace").write_text("grafana", encoding="utf-8")
    (sa / "token").write_text("sa-token", encoding="utf-8")
    relay.ConfigMapStore.SA, relay.ConfigMapStore.API = str(sa), f"http://127.0.0.1:{api_port}"
    try:
        cms = relay.ConfigMapStore("grafana-relay-state")
        cms.save(saved or {})
        back = cms.load()
        get, patch = FakeKubeAPI.calls[-1], FakeKubeAPI.calls[-2]
        ok("ConfigMapStore: PATCH (merge-patch, SA token) + GET of grafana-relay-state, data round-trips",
           back == saved and patch[0] == "PATCH" and patch[3] == "application/merge-patch+json"
           and get[0] == "GET" and get[1] == patch[1] == "/api/v1/namespaces/grafana/configmaps/grafana-relay-state"
           and get[2] == patch[2] == "Bearer sa-token")
        FakeKubeAPI.data = {"threads": "{not json"}                 # edited by hand / truncated
        ok("ConfigMapStore: unreadable state = empty (not stuck retrying)", cms.load() == {})
        # 2026-12-16: the pod keeps the threads on its PVC (STATE_FILE) and moves them from the
        # ConfigMap once, on the first start with the disk.
        FakeKubeAPI.data = {"threads": json.dumps(saved or {})}
        disk = out / "pvc-threads.json"
        disk.unlink(missing_ok=True)
        fs = relay.FileStore(str(disk), cms)
        moved = fs.load()
        n = len(FakeKubeAPI.calls)
        again = relay.FileStore(str(disk), cms).load()          # a later restart: the file only
        ok("FileStore on the PVC: first start moves the ConfigMap's threads to the file, then empties the ConfigMap",
           moved == saved and json.loads(disk.read_text(encoding="utf-8")) == saved
           and json.loads(FakeKubeAPI.data["threads"]) == {})
        ok("FileStore on the PVC: later starts read the file, never the ConfigMap",
           again == saved and len(FakeKubeAPI.calls) == n)
        disk.write_text("{truncated", encoding="utf-8")
        ok("FileStore: unreadable file = empty (not stuck retrying)", relay.FileStore(str(disk), cms).load() == {})
        disk.unlink()
        cms.url = "http://127.0.0.1:1/api/v1/namespaces/grafana/configmaps/grafana-relay-state"   # API unreachable
        try:
            relay.FileStore(str(disk), cms).load()
            nothing = False
        except Exception:                                    # noqa: BLE001
            nothing = True
        ok("FileStore: ConfigMap unreachable at the move = error (retried), no empty file written",
           nothing and not disk.exists())
    except Exception as ex:                          # noqa: BLE001
        ok(f"ConfigMapStore: {type(ex).__name__}: {ex}", False)
    # The state can't be loaded at start (Kubernetes API down / Role wrong). relay.main's state worker
    # is running; reset() makes it start over with another store, like a fresh pod.
    def reset(st, wait):
        with relay.lock:
            relay.store, relay.state_ok, relay.STATE_WAIT, relay.RETRY = st, False, wait, 0.05
            relay.open_threads.clear()
            relay.gone.clear()
            relay.since = time.monotonic()
        relay.wake.set()

    def stored(p, root):                             # a stored open thread of payload p
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        return {relay.group_of(p): {"root": root, "start": p["alerts"][0]["startsAt"].replace("Z", "+00:00"),
                                    "last": now, "fps": relay.fps_of(p)}}
    ce = dict(service="web", name="Cert expiring")
    pa_fire = payload("firing", [alert("firing", "2026-12-10T06:00:00Z", **ce)])
    flaky = FlakyStore(stored(pa_fire, "<zorvi-stored-a@monitoring.zorvi.ai>"))
    reset(flaky, 300)
    time.sleep(0.2)
    blocked = (http_get(relay_port, "/readyz"), http_get(relay_port, "/healthz"), step("15a-not-ready", pa_fire))
    flaky.fail = False
    became_ready = until(lambda: http_get(relay_port, "/readyz") == 200)
    step("15b-resolved-after-late-load", payload("resolved", [alert("resolved", "2026-12-10T06:00:00Z", "2026-12-10T06:30:00Z", **ce)]))
    late = mails["15b-resolved-after-late-load"]
    ok("state not loaded: not ready (503, nothing sent), alive; once it loads, ready and threads continue",
       blocked == (503, 200, 503) and mails["15a-not-ready"] is None and teams["15a-not-ready"] == [] and became_ready
       and late is not None and late["In-Reply-To"] == "<zorvi-stored-a@monitoring.zorvi.ai>")
    # Still unavailable after STATE_WAIT: ready anyway, sends from memory; the late load is merged.
    keep = dict(service="api", name="Cert expiring")
    shut = dict(service="auth", name="Cert expiring")
    p_keep = payload("firing", [alert("firing", "2026-12-10T07:00:00Z", **keep)])
    p_shut = payload("firing", [alert("firing", "2026-12-10T07:05:00Z", **shut)])
    flaky = FlakyStore({**stored(p_keep, "<zorvi-stored-keep@monitoring.zorvi.ai>"), **stored(p_shut, "<zorvi-stored-shut@monitoring.zorvi.ai>")})
    reset(flaky, 0.3)
    fallback = until(lambda: http_get(relay_port, "/readyz") == 200)
    mh = dict(service="m", name="Memory high")
    p_mem = payload("firing", [alert("firing", "2026-12-10T07:10:00Z", **mh)])
    step("16a-from-memory", p_mem)
    step("16b-resolved-before-load", payload("resolved", [alert("resolved", "2026-12-10T07:05:00Z", "2026-12-10T07:20:00Z", **shut)]))
    flaky.fail = False
    want = {relay.group_of(p_keep), relay.group_of(p_mem)}
    merged = until(lambda: relay.state_ok and set(flaky.data) == want)
    ok("still not loaded after STATE_WAIT: sends from memory; late load merged, resolved group not revived",
       fallback and mails["16a-from-memory"] is not None and mails["16b-resolved-before-load"] is not None and merged
       and flaky.data[relay.group_of(p_keep)]["root"] == "<zorvi-stored-keep@monitoring.zorvi.ai>")
    # A broken stored entry is dropped (it would fail every webhook of its group), the good one kept.
    flaky = FlakyStore({**stored(p_keep, "<zorvi-stored-keep@monitoring.zorvi.ai>"), "broken": {"root": 1}})
    flaky.fail = False
    reset(flaky, 300)
    ok("broken stored entry dropped, good one loaded, state saved without it",
       until(lambda: relay.state_ok and set(flaky.data) == {relay.group_of(p_keep)}))
    # A save fails (API down for a moment): retried in the background.
    flaky.fail = True
    ds = dict(service="s", name="Disk slow")
    p_ds = payload("firing", [alert("firing", "2026-12-10T08:00:00Z", **ds)])
    sent_anyway = step("17-save-fails", p_ds)
    flaky.fail = False
    ok("failed save: e-mail still sent (200), save retried in the background",
       sent_anyway == 200 and mails["17-save-fails"] is not None and until(lambda: relay.group_of(p_ds) in flaky.data))

    # Teams down longer than the relay waits: the e-mail still goes (200, Grafana must not resend it),
    # nothing is posted; the resolved, once Teams is back, is a new post (no Teams thread to reply to).
    tw = dict(service="t", name="Teams down test")
    FakeTeams.fail_next = 100
    t18 = step("18a-teams-down-firing", payload("firing", [alert("firing", "2026-12-10T09:00:00Z", **tw)]))
    FakeTeams.fail_next = 0
    step("18b-teams-back-resolved", payload("resolved", [alert("resolved", "2026-12-10T09:00:00Z", "2026-12-10T09:30:00Z", **tw)]))
    ok("teams: Teams down: e-mail still sent (200), nothing posted; later e-mails still thread, next post is new",
       t18 == 200 and mails["18a-teams-down-firing"] is not None and teams["18a-teams-down-firing"] == []
       and is_reply_to(mails["18b-teams-back-resolved"], mails["18a-teams-down-firing"]) and started(one("18b-teams-back-resolved")))
    # A reply that keeps failing (thread deleted in Teams?): posted as a new thread, later replies go there.
    rf = dict(service="r", name="Reply fails test")
    step("19a-firing", payload("firing", [alert("firing", "2026-12-10T10:00:00Z", **rf)]))
    FakeTeams.fail_next = 2
    step("19b-repeat-reply-fails", payload("firing", [alert("firing", "2026-12-10T10:00:00Z", **rf)]))
    step("19c-resolved", payload("resolved", [alert("resolved", "2026-12-10T10:00:00Z", "2026-12-10T10:20:00Z", **rf)]))
    ok("teams: a reply that keeps failing is posted as a new thread; later replies go there",
       started(one("19a-firing")) and started(one("19b-repeat-reply-fails")) not in (None, started(one("19a-firing")))
       and replies_to(one("19c-resolved"), started(one("19b-repeat-reply-fails"))))
    posts = [c for c in FakeTeams.calls if c[0] == "post"]
    tokens = [c for c in FakeTeams.calls if c[0] == "token"]
    ok("teams: one token for every post (cached), client credentials for the Bot Framework, sent as Bearer",
       len(tokens) == 1 and tokens[0][1] == "/tenant-id/oauth2/v2.0/token" and tokens[0][2].get("client_id") == ["app-id"]
       and tokens[0][2].get("scope") == ["https://api.botframework.com/.default"] and posts
       and all(c[3] == "Bearer teams-token" for c in posts))
    many = payload("firing", [alert("firing", "2026-12-10T11:00:00Z", service=f"s{i}", name="Many") for i in range(12)])
    card = relay.teams_card(many, datetime.datetime.now(datetime.timezone.utc), "title")["attachments"][0]["content"]
    shown = sum(b["type"] == "Container" for b in card["body"])
    ok("teams: big group: as many alerts as fit (at most 10, at least 4), says how many more",
       4 <= shown <= 10 and f"{12 - shown} more alerts" in card["body"][-2]["text"]
       and relay.card_size(relay.teams_card(many, datetime.datetime.now(datetime.timezone.utc), "title")) < 28000)
    huge = payload("firing", [dict(alert("firing", "2026-12-10T11:00:00Z", service=f"s{i}", name="Huge"),
                                   annotations={"summary": "x" * 400, "description": "y" * 3000}) for i in range(12)])
    hc = relay.teams_card(huge, datetime.datetime.now(datetime.timezone.utc), "title")
    n = sum(b["type"] == "Container" for b in hc["attachments"][0]["content"]["body"])
    ok("teams: big alerts: fewer per card to stay under Teams' ~28 KB, says how many more",
       1 <= n < 10 and relay.card_size(hc) < 28000 and f"{12 - n} more alerts" in json.dumps(hc))
    det_now = datetime.datetime(2026, 12, 10, 12, 30, tzinfo=datetime.timezone.utc)
    fire = relay.teams_card(payload("firing", [alert("firing", "2026-12-10T12:00:00Z")]), det_now)["attachments"][0]["content"]
    res = relay.teams_card(payload("resolved", [alert("resolved", "2026-12-10T12:00:00Z", "2026-12-10T12:20:00Z",
                                                      name="Service down", service="email")]), det_now)
    res = res["attachments"][0]["content"]
    def walk(x):
        if isinstance(x, dict):
            yield x
            x = list(x.values())
        if isinstance(x, list):
            for y in x:
                yield from walk(y)
    facts = lambda c: {txt(x["cells"][0]["items"][0]): txt(x["cells"][1]["items"][0])
                       for x in walk(c) if x.get("type") == "TableRow"}
    acts = lambda c: {a["title"]: a["url"] for x in walk(c) if x.get("type") == "ActionSet" for a in x["actions"]}
    styles = lambda c: [x.get("style") for x in walk(c) if x.get("type") == "Container" and x.get("bleed")]
    ok("teams card looks like the e-mail: red / green header band, note band, tables with grid lines, counts in colour, footer",
       styles(fire) == ["attention"] and styles(res) == ["good", "good"]
       and all(x.get("showGridLines") for x in walk(fire) if x.get("type") == "Table")
       and sum(x.get("type") == "Table" for x in walk(fire)) == 2
       and [r["text"] for r in fire["body"][0]["inlines"][1:]] == ["1 firing"]
       and fire["body"][0]["inlines"][1]["color"] == "Attention" and res["body"][0]["inlines"][1]["color"] == "Good"
       and fire["body"][-1]["text"].startswith("Sent by the Zorvi alert relay") and fire["version"] == "1.5")
    no_tenant = dict(alert("firing", "2026-12-10T12:00:00Z", service=""), annotations={"summary": "x"})
    no_tenant["labels"] = {"alertname": "Gateway error rate high", "env": "prod", "severity": "critical"}
    other = relay.teams_card(payload("firing", [no_tenant]), det_now)["attachments"][0]["content"]
    ok("teams card details: firing for, all labels, Dashboard (Kafka / service / overview, time range), Runbook, Silence on firing only",
       facts(fire).get("Firing for") == "30m0s" and facts(fire).get("tenant") == "zorvi-kafka-nonprod"
       and facts(fire).get("grafana_folder") == "Zorvi alerts"
       and acts(fire).get("Dashboard", "").startswith("https://monitoring.zorvi.ai/d/zorvi-kafka-dev-overview?orgId=1&from=")
       and acts(fire)["Dashboard"].endswith("&to=now")
       and acts(fire).get("Runbook") == "https://github.com/DNAG-PlatformEngineering/Zorvi-Grafana/blob/main/runbooks/kafka-service-connection.md"
       and "Silence" in acts(fire) and "Silence" not in acts(res) and "Firing for" not in facts(res)
       and facts(res).get("Lasted") == "20m0s"
       and acts(res).get("Dashboard", "").startswith("https://monitoring.zorvi.ai/d/zorvi-kafka-dev-overview?")
       and "&to=1796906100000" in acts(res)["Dashboard"]
       and acts(other).get("Dashboard") == "https://monitoring.zorvi.ai/d/zorvi-prod-overview?orgId=1&from=1796902200000&to=now"
       and "Runbook" not in acts(other))
    svc = dict(alert("firing", "2026-12-10T12:00:00Z", service="email"))
    svc["labels"] = dict(svc["labels"], tenant="zorvi-prod", env="prod")
    sc = relay.teams_card(payload("firing", [svc]), det_now)["attachments"][0]["content"]
    ok("teams card: one service -> Service Drilldown for it",
       "/d/zorvi-prod-service?orgId=1&from=1796902200000&to=now&var-service=email" in acts(sc).get("Dashboard", ""))
    # 2026-12-16 review fixes.
    # A dev alert resolved during the 19:00-09:00 mute: Grafana drops the resolved e-mail, the thread
    # stays open. The next incident (alerts started over STALE after the last e-mail) is a new thread;
    # an alert that flapped (started a few minutes after the last e-mail) still replies.
    utcnow = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
    iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
    mu = dict(service="mute", name="Muted overnight")
    t0 = utcnow - datetime.timedelta(days=1)
    p_mu = lambda starts: payload("firing", [alert("firing", iso(starts), **mu)])
    def last_was(t):                                 # the thread's last e-mail was at t
        with relay.lock:
            relay.open_threads[relay.group_of(p_mu(t0))]["last"] = t.isoformat()
    step("20a-firing-yesterday", p_mu(t0))
    last_was(t0)
    step("20b-flapped-10m-later", p_mu(t0 + datetime.timedelta(minutes=10)))
    last_was(t0)
    step("20c-next-day-new-incident", p_mu(utcnow - datetime.timedelta(minutes=5)))
    step("20d-resolved", payload("resolved", [alert("resolved", iso(utcnow - datetime.timedelta(minutes=5)), iso(utcnow), **mu)]))
    m20 = [mails[k] for k in ("20a-firing-yesterday", "20b-flapped-10m-later", "20c-next-day-new-incident", "20d-resolved")]
    ok("resolved e-mail lost (muted): next incident is a new thread (e-mail + Teams); a flapped alert still replies",
       all(m is not None for m in m20) and is_reply_to(m20[1], m20[0]) and m20[2]["In-Reply-To"] is None
       and m20[2]["Message-ID"] != m20[0]["Message-ID"] and is_reply_to(m20[3], m20[2])
       and started(one("20c-next-day-new-incident")) not in (None, started(one("20a-firing-yesterday")))
       and replies_to(one("20d-resolved"), started(one("20c-next-day-new-incident"))))
    # The mail server accepts the e-mail, then answers QUIT with 421: sent once, 200, no Grafana retry.
    SMTPCatcher.quit_code = 421
    qc = step("21-quit-fails", payload("firing", [alert("firing", "2026-12-10T13:00:00Z", service="q", name="Quit test")]))
    SMTPCatcher.quit_code = 221
    ok("e-mail accepted, then a bad SMTP goodbye: 200 (no duplicate from a Grafana retry)",
       qc == 200 and mails["21-quit-fails"] is not None)
    # A line break in a label (alertname / service) must not fail the e-mail or add a header.
    nl = alert("firing", "2026-12-10T14:00:00Z", service="a\r\nb", name="Line\r\nBcc: x@example.com")
    nc = step("22-crlf-label", payload("firing", [nl]))
    m22 = mails["22-crlf-label"]
    ok("line break in a label: sent (200), subject on one line, no injected header",
       nc == 200 and m22 is not None and "\n" not in m22["Subject"] and "\r" not in m22["Subject"]
       and m22["Bcc"] is None and "Line Bcc: x@example.com" in m22["Subject"])
    # One alert alone too big for a Teams card: long description cut; very many / long labels: posted
    # without description and labels. Markdown in a label shows as typed (no link).
    now_ = datetime.datetime.now(datetime.timezone.utc)
    big1 = dict(alert("firing", "2026-12-10T15:00:00Z", service="big"), annotations={"summary": "s", "description": "d" * 40000})
    c1 = relay.teams_card(payload("firing", [big1]), now_, "title")
    wide = alert("firing", "2026-12-10T15:00:00Z", service="wide")
    wide["labels"] = dict(wide["labels"], **{f"label{i:03}": "v" * 1000 for i in range(120)})
    c2 = relay.teams_card(payload("firing", [wide]), now_, "title")
    ok("teams: one huge alert: description cut, too many labels -> card without them; both under 28 KB",
       relay.card_size(c1) < 28000 and "cut; the e-mail has all of it" in json.dumps(c1)
       and relay.card_size(c2) < 28000 and "too long for Teams" in json.dumps(c2) and "label000" not in json.dumps(c2))
    md = alert("firing", "2026-12-10T16:00:00Z", service="[click](https://example.com/x)", name="**Bold**")
    cm = relay.teams_card(payload("firing", [md]), now_, "title [t](https://example.com/t)")["attachments"][0]["content"]
    ok("teams: markdown in alert text is not rendered (plain TextRun, never in a TextBlock)",
       not any("example.com" in x.get("text", "") or "**Bold**" in x.get("text", "") for x in walk(cm) if x.get("type") == "TextBlock")
       and any("[click](https://example.com/x)" in x.get("text", "") for x in walk(cm) if x.get("type") == "TextRun"))
    chan = os.environ.pop("TEAMS_CHANNEL_ID")
    ok("teams: off unless all four TEAMS_* settings are set", not relay.teams_on())
    os.environ["TEAMS_CHANNEL_ID"] = chan

    for name, m in mails.items():
        if m is not None:
            (out / f"{name}.eml").write_bytes(m.as_bytes())
    width = max(len(n) for n, _ in checks)
    for n, good in checks:
        print(f"  {'PASS' if good else 'FAIL'}  {n:<{width}}")
    print(f"\n{len(caught)} e-mails saved in {out}")
    return 0 if all(g for _, g in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
