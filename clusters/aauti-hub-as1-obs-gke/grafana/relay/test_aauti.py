"""Checks the aauti settings of relay.py (WHERE_LABELS, DASHBOARD_VARS, RUNBOOK_TITLES, EMAIL_LINKS).

    python -I test_aauti.py        (no network; test_relay.py checks the threading / SMTP / Teams behaviour)

Exit 0 = all checks passed.
"""
import datetime as dt
import json
import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
os.environ.update(
    RELAY_BRAND="aauti", RELAY_DOMAIN="grafana.aauti.ai", GRAFANA_URL="https://grafana.aauti.ai",
    WHERE_LABELS="cluster,environment,namespace",
    DASHBOARD_UID="nonprod-services", DASHBOARD_VARS="cluster=cluster,env=environment,namespace=namespace",
    RUNBOOK_BASE="https://github.com/org/repo/blob/main/grafana/",
    RUNBOOK_TITLES=json.dumps({"Pod crash looping": "pod-crash-looping"}), EMAIL_LINKS="1")
import relay  # noqa: E402

fails = 0


def check(name, ok):
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}")
    fails += not ok


lab = {"alertname": "Pod crash looping", "cluster": "aauti-media-nonprod-as1-gke", "environment": "dev",
       "namespace": "aauti-media-dev", "severity": "warning", "tenant": "media-nonprod"}
check("where: cluster / environment / namespace", relay.where(lab) == "aauti-media-nonprod-as1-gke / dev / aauti-media-dev")
check("where: missing labels skipped", relay.where({"cluster": "c"}) == "c")
check("runbook: from the title when no annotation",
      relay.runbook_url({}, lab) == "https://github.com/org/repo/blob/main/grafana/runbooks/pod-crash-looping.md")
check("runbook: the annotation wins",
      relay.runbook_url({"runbook": "runbooks/pod-not-ready.md in the repo"}, lab).endswith("runbooks/pod-not-ready.md"))
check("runbook: unknown title -> none", relay.runbook_url({}, {"alertname": "Other"}) is None)
start = dt.datetime(2026, 12, 23, 10, 0, tzinfo=dt.timezone.utc)
url = relay.dashboard_url(lab, start, None)
check("dashboard: board uid + cluster / env / namespace vars",
      url.startswith("https://grafana.aauti.ai/d/nonprod-services?orgId=1&from=")
      and "&var-cluster=aauti-media-nonprod-as1-gke&var-env=dev&var-namespace=aauti-media-dev" in url)
payload = {"status": "firing", "groupLabels": {"alertname": "Pod crash looping"}, "commonLabels": lab,
           "alerts": [{"status": "firing", "labels": lab, "annotations": {"summary": "s"},
                       "startsAt": "2026-12-23T10:00:00Z", "endsAt": "0001-01-01T00:00:00Z",
                       "generatorURL": "https://grafana.aauti.ai/alerting/x", "fingerprint": "f1"}]}
now = dt.datetime(2026, 12, 23, 10, 20, tzinfo=dt.timezone.utc)
html, text = relay.html_body(payload, now), relay.text_body(payload, now)
check("e-mail html: Dashboard + Runbook buttons", ">Dashboard</a>" in html and ">Runbook</a>" in html)
check("e-mail text: Dashboard + Runbook lines", "\nDashboard: https://grafana.aauti.ai/d/nonprod-services" in text
      and "\nRunbook: https://github.com/org/repo/blob/main/grafana/runbooks/pod-crash-looping.md" in text)
check("e-mail: Where line", "aauti-media-nonprod-as1-gke / dev / aauti-media-dev" in text)
card = relay.teams_alert(payload["alerts"][0], now)
titles = [a["title"] for i in card["items"] if i.get("type") == "ActionSet" for a in i["actions"]]
check("teams card: View alert, Dashboard, Runbook", titles[:3] == ["View alert", "Dashboard", "Runbook"])
check("subject: one alert -> its cluster / environment / namespace",
      relay.subject(payload, now) == "aauti alert: Pod crash looping \u2014 aauti-media-nonprod-as1-gke / dev / aauti-media-dev (started 23 Dec)")
two = {"commonLabels": {"alertname": "X", "cluster": "c"},
       "alerts": [{"labels": {"alertname": "X", "cluster": "c", "namespace": "a"}},
                  {"labels": {"alertname": "X", "cluster": "c", "namespace": "b"}}]}
check("subject: several alerts -> only the shared labels", relay.subject(two, now) == "aauti alert: X \u2014 c (started 23 Dec)")
check("subject: nothing shared -> no dash",
      relay.subject({"commonLabels": {"alertname": "X"}, "alerts": [{"labels": {}}, {"labels": {}}]}, now)
      == "aauti alert: X (started 23 Dec)")
relay.SUBJECT = "aauti PROD alert"                  # RELAY_SUBJECT of grafana-relay-prod
check("subject: RELAY_SUBJECT prefix (prod relay)", relay.subject(two, now) == "aauti PROD alert: X \u2014 c (started 23 Dec)")
check("prod: Message-ID has no space", " " not in relay.thread_of(two)[0])
relay.SUBJECT = "aauti alert"
os.environ["EMAIL_LINKS"] = ""
check("EMAIL_LINKS off: no Runbook button in the e-mail", ">Runbook</a>" not in relay.html_body(payload, now))
print("all passed" if not fails else f"{fails} failed")
sys.exit(1 if fails else 0)
