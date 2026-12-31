"""Writes the generated boards (Menthra non-prod pattern; non-prod 2026-12-23, prod 2026-12-30):

  dashboards/nonprod/services/*.json  -> ConfigMap grafana-dashboards-nonprod-services, folder "Nonprod Services"
  dashboards/nonprod/devops/*.json    -> ConfigMap grafana-dashboards-nonprod-devops,   folder "Nonprod DevOps"
  dashboards/prod/services/*.json     -> ConfigMap grafana-dashboards-prod-services,    folder "Prod Services"
  dashboards/prod/devops/*.json       -> ConfigMap grafana-dashboards-prod-devops,      folder "Prod DevOps"

The prod boards are the non-prod ones converted by to_prod(): uids / links / titles / tags, datasources
"Mimir – Prod" / "Loki – Prod", tenant *-prod, the prod cluster names and the prod relay (grafana-relay-prod).
Text that differs by scope beyond that (where data exists) comes from common.scoped(). main() refuses to
write a prod board that still says "nonprod".

Run:  python dashboards-gen/generate.py   (then deploy.ps1). Edit services.py / devops.py, never the JSON.
"""
import json
import pathlib
import re
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import common  # noqa: E402
import devops  # noqa: E402
import services  # noqa: E402

OUT = HERE.parent / "dashboards"
FOLDERS = {
    "services": [services.services, services.alerts_overview, services.errors],
    "devops": [devops.cluster, devops.workloads, devops.ha, devops.rightsizing, devops.namespace, devops.datastores,
               devops.relay, devops.events, devops.jobs, devops.monitoring],
}
CM_LIMIT = 1_000_000  # a ConfigMap holds at most 1 MiB
WORDS = [("NON-PROD", "PROD"), ("Non-prod", "Prod"), ("non-prod", "prod"), ("Nonprod", "Prod"), ("nonprod", "prod")]


USED = set()  # PROD_TEXT entries that matched somewhere: main() rejects a stale one


def to_prod(body):
    """A non-prod board's JSON -> the prod board's JSON."""
    for a, b in common.PROD_TEXT:                      # scope-specific notes first (exact text)
        body = body.replace(json.dumps(a)[1:-1], json.dumps(b)[1:-1])
    body = re.sub(r"grafana-relay(?!-code)", "grafana-relay-prod", body)
    body = body.replace("Alert relay down", "Prod alert relay down").replace("Alert relay failing", "Prod alert relay failing")
    for a, b in WORDS:
        body = body.replace(a, b)
    left = re.findall(r".{40}non.?prod.{20}", body, re.I)
    if left:
        raise SystemExit(f"prod board still says nonprod: {left[:3]}")
    return body


def main():
    uids, problems = set(), []
    for scope in ("nonprod", "prod"):
        build(scope, uids, problems)
    if problems:
        print("\n".join(problems))
        sys.exit(1)


def build(scope, uids, problems):
    for folder, fns in FOLDERS.items():
        d = OUT / scope / folder
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("*.json"):
            old.unlink()
        total = 0
        for fn in fns:
            common.reset_ids()
            b = fn()
            if scope == "prod":
                b = json.loads(to_prod(json.dumps(b, ensure_ascii=False)))
                b["templating"]["list"] = [common.env_var("prod") if v["name"] == "env" else v
                                           for v in b["templating"]["list"]]
            if b["uid"] in uids:
                problems.append(f"duplicate uid {b['uid']}")
            uids.add(b["uid"])
            if len(b["uid"]) > 40:
                problems.append(f"uid too long: {b['uid']}")
            body = json.dumps(b, separators=(",", ":"), ensure_ascii=False)
            # Grafana expands $VAR in provisioned files only for alerting; still, a stray ${...} must be a variable.
            names = {v["name"] for v in b["templating"]["list"]} | {"__range", "__auto", "__interval",
                                                                     "__rate_interval", "__all", "__range_s"}
            for m in set(re.findall(r"\$\{?([A-Za-z_]\w*)", body)):
                if m not in names:
                    problems.append(f"{b['uid']}: unknown variable ${m}")
            name = fn.__name__.replace("_", "-") + ".json"
            (d / name).write_text(body, encoding="utf-8")
            total += len(body.encode())
            print(f"  {scope}/{folder}/{name:22} {len(b['panels']):3} panels  {len(body) // 1024:4} KiB  uid {b['uid']}")
        print(f"{scope}/{folder}: {len(fns)} boards, {total // 1024} KiB")
        if total > CM_LIMIT:
            problems.append(f"{scope}/{folder}: {total} bytes > ConfigMap limit")


if __name__ == "__main__":
    main()
