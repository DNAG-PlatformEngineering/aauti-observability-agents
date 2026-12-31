# Deploys standalone Grafana to aauti-hub-as1-obs-gke at https://grafana.aauti.ai
# Usage: ./deploy.ps1
#          (first time, or after the mailbox password changed: $env:SMTP_PASSWORD = '...' first,
#           or type it at the prompt; later runs reuse the stored password)
#        ./deploy.ps1 -AlertEmails "a@aauti.com;b@aauti.com" -SmtpUser alerts@aauti.com
#          (other recipients / sender than the defaults below)
param(
  [string] $Project = "aauti-hub",
  [string] $Cluster = "aauti-hub-as1-obs-gke",
  [string] $Zone = "asia-south1-a",
  [string] $Namespace = "grafana",
  # Recipients of the prod and hub alert emails, ";"-separated.
  # Default ops@aauti.com; -AlertEmails or $env:ALERT_EMAILS overrides it.
  [string] $AlertEmails = $(if ($env:ALERT_EMAILS) { $env:ALERT_EMAILS } else { "ops@aauti.com" }),
  # Recipients of the NON-PROD alerts (every tenant=*-nonprod alert, sent as threaded e-mail by the alert
  # relay, relay/relay.yaml; since 2026-12-23), ";"-separated. -NonprodEmails or $env:NONPROD_ALERT_EMAILS.
  [string] $NonprodEmails = $(if ($env:NONPROD_ALERT_EMAILS) { $env:NONPROD_ALERT_EMAILS } else {
    "dileep.adabala@aauti.com;manasa.kolla@aauti.com;rajendra.pokala@aauti.com;suryavaraprasad.bokka@aauti.com;sai.vidhyadhari@aauti.com" }),
  # Recipients of the PROD alerts (every tenant=*-prod alert, threaded e-mail by the prod relay
  # grafana-relay-prod; since 2026-12-30), ";"-separated. -ProdEmails or $env:PROD_ALERT_EMAILS.
  [string] $ProdEmails = $(if ($env:PROD_ALERT_EMAILS) { $env:PROD_ALERT_EMAILS } else {
    "ops@aauti.com;dileep.adabala@aauti.com;manasa.kolla@aauti.com;rajendra.pokala@aauti.com;suryavaraprasad.bokka@aauti.com;sai.vidhyadhari@aauti.com" }),
  # Teams (relay/README.md): the bot's app id, its Entra tenant, and one channel per relay. App id + tenant
  # + a channel AND key teams-app-password in Secret grafana-relay = that relay also posts to its channel.
  [string] $TeamsAppId = "",
  [string] $TeamsTenantId = "",
  [string] $TeamsChannelId = "",       # non-prod channel (relay grafana-relay)
  [string] $TeamsProdChannelId = "",   # prod channel (relay grafana-relay-prod)
  # Mailbox Grafana sends from (SMTP login and From address; host is
  # grafana.ini smtp.host in values.yaml). Default info@aauti.com.
  [string] $SmtpUser = $(if ($env:SMTP_USER) { $env:SMTP_USER } else { "info@aauti.com" }),
  # Never in the repo: $env:SMTP_PASSWORD, the prompt, or the copy already
  # stored in Secret grafana-smtp (reused for the same mailbox).
  [string] $SmtpPassword = $env:SMTP_PASSWORD
)
$ErrorActionPreference = "Stop"

gcloud container clusters get-credentials $Cluster --zone $Zone --project $Project
if ($LASTEXITCODE -ne 0) { throw "get-credentials for $Cluster failed (VPN / gcloud login?)" }
$ctx = kubectl config current-context
Write-Host "Using context $ctx"
$provisioningChanged = $false

# Pre-reserved global static IP used by the Ingress.
$ip = gcloud compute addresses describe aauti-hub-vpc-as1-grafana-ip --global --project $Project --format="value(address)"

kubectl --context $ctx create namespace $Namespace --dry-run=client -o yaml | kubectl --context $ctx apply -f -

# Admin secret: created once, never rotated by re-running this script.
kubectl --context $ctx -n $Namespace get secret grafana-admin *> $null
if ($LASTEXITCODE -ne 0) {
  $pw = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 24 | ForEach-Object { [char]$_ })
  kubectl --context $ctx -n $Namespace create secret generic grafana-admin --from-literal=admin-user=admin --from-literal=admin-password=$pw
}

# Gateway users whose password the datasources need: the read-only federated
# users of "Loki" / "Mimir" (all tenants) and of the per-tier pairs
# ("Loki – Prod" / "Mimir – Prod", "Loki – Nonprod" / "Mimir – Nonprod").
$tenants = @("grafana-reader", "grafana-reader-prod", "grafana-reader-nonprod")

# Datasource credentials: copy the reader password + the gateway CA from the
# observability namespace (Secrets can't be read across namespaces). Re-running
# picks up rotations.
$b64 = { param($s, $k) kubectl --context $ctx -n observability get secret $s -o jsonpath="{.data.$k}" }
$caB64 = & $b64 observability-hub-ca 'ca\.crt'
if (-not $caB64) { throw "observability release not found - deploy ../observability first" }
$data = "  ca.crt: $caB64"
foreach ($t in $tenants) {
  $pwB64 = & $b64 observability-tenant-credentials $t
  if (-not $pwB64) { throw "'$t' has no password yet - add it to ../observability/values.yaml (tenants / gateway.reader) and deploy that first" }
  $data += "`n  ${t}: $pwB64"
}
@"
apiVersion: v1
kind: Secret
metadata: { name: grafana-hub-datasource, namespace: $Namespace }
type: Opaque
data:
$data
"@ | kubectl --context $ctx apply -f -
if ($LASTEXITCODE -ne 0) { throw "creating grafana-hub-datasource failed" }

# Dashboards: ConfigMap grafana-dashboards-<tenant> per provider in values.yaml,
# rendered from the chart's dashboard templates on the "Loki" / "Mimir"
# datasources (all tenants). Each folder's Cluster variable lists only its own
# tenant's clusters (__tenant_id__), and "All" means exactly those clusters
# (no ".+" all-value), so every panel stays within the folder's tenant.
$dashDir = Resolve-Path "$PSScriptRoot/../../../charts/observability-stack/dashboards"
$dashboards = @{
  "jitsi-nonprod" = @{ title = "Jitsi-nonprod"; environments = "dev,qa,demo,sandbox,shared"; shared = @("workloads-logs") }   # cluster-health / resource-usage: Jitsi variants in dashboards/tenants/jitsi-nonprod (+ per-environment rows)
  # extras: tenant-specific dashboards from dashboards/tenants/<extras> (default: the tenant itself)
  "jitsi-prod" = @{ title = "Jitsi-prod"; environments = "prod"; shared = @("workloads-logs"); extras = "jitsi-nonprod" }
  "media-nonprod" = @{ title = "Media-nonprod"; environments = "dev,qa,demo,sandbox,shared"; shared = @("cluster-health", "resource-usage", "workloads-logs") }
  "media-prod" = @{ title = "Media-prod"; environments = "prod"; shared = @("cluster-health", "resource-usage", "workloads-logs") }
  "platform-nonprod" = @{ title = "Platform-nonprod"; environments = "dev,qa,demo,sandbox,shared"; shared = @("cluster-health", "resource-usage", "workloads-logs") }
  "platform-prod" = @{ title = "Platform-prod"; environments = "prod"; shared = @("cluster-health", "resource-usage", "workloads-logs") }
}
foreach ($t in $dashboards.Keys) {
  $tmp = Join-Path ([IO.Path]::GetTempPath()) "grafana-dashboards-$t"
  Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue
  New-Item -ItemType Directory $tmp | Out-Null
  $files = @($dashboards[$t].shared | ForEach-Object { Get-Item "$dashDir/$_.json" })
  $extras = if ($dashboards[$t].extras) { $dashboards[$t].extras } else { $t }
  $files += @(Get-ChildItem "$dashDir/tenants/$extras" -Filter *.json -ErrorAction SilentlyContinue)
  foreach ($f in $files) {
    $json = [IO.File]::ReadAllText($f.FullName).
      Replace("__METRICS_DS__", "mimir").Replace("__LOGS_DS__", "loki").
      Replace("__TENANT_TITLE__", $dashboards[$t].title).Replace("__TENANT__", $t).
      Replace("__ENVIRONMENTS__", $dashboards[$t].environments).
      Replace('label_values(up, cluster)', "label_values(up{__tenant_id__=\`"$t\`"}, cluster)")
    $json = [regex]::Replace($json, '(?s)(label_values\(up\{__tenant_id__=[^}]*\}, cluster\)".*?)"allValue": "\.\+",\s*', '$1')
    if ($json -match 'label_values\(up, cluster\)') { throw "$($f.Name): Cluster variable not restricted to tenant $t" }
    [IO.File]::WriteAllText((Join-Path $tmp "$t-$($f.Name)"), $json)
  }
  # Server-side apply: dashboards exceed the client-side last-applied annotation limit.
  $before = kubectl --context $ctx -n $Namespace get configmap "grafana-dashboards-$t" -o jsonpath="{.metadata.resourceVersion}" 2>$null
  kubectl --context $ctx -n $Namespace create configmap "grafana-dashboards-$t" --from-file=$tmp --dry-run=client -o yaml |
    kubectl --context $ctx apply --server-side --force-conflicts -f -
  if ($LASTEXITCODE -ne 0) { throw "creating grafana-dashboards-$t failed" }
  $after = kubectl --context $ctx -n $Namespace get configmap "grafana-dashboards-$t" -o jsonpath="{.metadata.resourceVersion}"
  if ($before -and $before -ne $after) { $provisioningChanged = $true }
  Remove-Item -Recurse -Force $tmp
}

# Explore dashboard (folder Explore): dashboards/*.json as is (already on the
# "Loki" / "Mimir" datasources, all products). --from-file takes only the files
# directly in the folder, not dashboards/alerts/.
$before = kubectl --context $ctx -n $Namespace get configmap grafana-dashboards-explore -o jsonpath="{.metadata.resourceVersion}" 2>$null
kubectl --context $ctx -n $Namespace create configmap grafana-dashboards-explore --from-file="$PSScriptRoot/dashboards" --dry-run=client -o yaml |
  kubectl --context $ctx apply --server-side --force-conflicts -f -
if ($LASTEXITCODE -ne 0) { throw "creating grafana-dashboards-explore failed" }
$after = kubectl --context $ctx -n $Namespace get configmap grafana-dashboards-explore -o jsonpath="{.metadata.resourceVersion}"
if ($before -and $before -ne $after) { $provisioningChanged = $true }

# Alerts overview (folder Alerts, next to the alert rules): dashboards/alerts/*.json.
# Must exist before helm upgrade (values.yaml mounts it).
$before = kubectl --context $ctx -n $Namespace get configmap grafana-dashboards-alerts -o jsonpath="{.metadata.resourceVersion}" 2>$null
kubectl --context $ctx -n $Namespace create configmap grafana-dashboards-alerts --from-file="$PSScriptRoot/dashboards/alerts" --dry-run=client -o yaml |
  kubectl --context $ctx apply --server-side --force-conflicts -f -
if ($LASTEXITCODE -ne 0) { throw "creating grafana-dashboards-alerts failed" }
$after = kubectl --context $ctx -n $Namespace get configmap grafana-dashboards-alerts -o jsonpath="{.metadata.resourceVersion}"
if (-not $before -or $before -ne $after) { $provisioningChanged = $true }

# Generated boards (folders Nonprod Services / Nonprod DevOps, and since 2026-12-30 Prod Services /
# Prod DevOps): regenerated from dashboards-gen/*.py, then dashboards/<scope>/<folder>/*.json.
# Must exist before helm upgrade.
python "$PSScriptRoot/dashboards-gen/generate.py"
if ($LASTEXITCODE -ne 0) { throw "dashboards-gen/generate.py failed" }
foreach ($f in @("nonprod/services", "nonprod/devops", "prod/services", "prod/devops")) {
  $cm = "grafana-dashboards-$($f.Replace('/', '-'))"
  $before = kubectl --context $ctx -n $Namespace get configmap $cm -o jsonpath="{.metadata.resourceVersion}" 2>$null
  kubectl --context $ctx -n $Namespace create configmap $cm --from-file="$PSScriptRoot/dashboards/$f" --dry-run=client -o yaml |
    kubectl --context $ctx apply --server-side --force-conflicts -f -
  if ($LASTEXITCODE -ne 0) { throw "creating $cm failed" }
  $after = kubectl --context $ctx -n $Namespace get configmap $cm -o jsonpath="{.metadata.resourceVersion}"
  if (-not $before -or $before -ne $after) { $provisioningChanged = $true }
}

# Alert rules: ConfigMap grafana-alerting-rules from alerting/*.yaml.
$before = kubectl --context $ctx -n $Namespace get configmap grafana-alerting-rules -o jsonpath="{.metadata.resourceVersion}" 2>$null
kubectl --context $ctx -n $Namespace create configmap grafana-alerting-rules --from-file="$PSScriptRoot/alerting" --dry-run=client -o yaml |
  kubectl --context $ctx apply --server-side --force-conflicts -f -
if ($LASTEXITCODE -ne 0) { throw "creating grafana-alerting-rules failed" }
$after = kubectl --context $ctx -n $Namespace get configmap grafana-alerting-rules -o jsonpath="{.metadata.resourceVersion}"
if ($before -and $before -ne $after) { $provisioningChanged = $true }

# Email contact point + notification policy: Secret grafana-alerting-notify. Only
# notify.yaml is mounted; the recipients are also kept as their own key so
# re-running without -AlertEmails keeps them.
$stored = { param($secret, $key)
  $v = kubectl --context $ctx -n $Namespace get secret $secret -o jsonpath="{.data.$key}" 2>$null
  if ($v) { [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($v)) } }
if (-not $AlertEmails) { $AlertEmails = & $stored grafana-alerting-notify alert-emails }
$AlertEmails = (($AlertEmails -split '[;,\s]+') | Where-Object { $_ }) -join ';'
if ($AlertEmails -match '\$') { throw "alert email list must not contain '$'" }
$NonprodEmails = (($NonprodEmails -split '[;,\s]+') | Where-Object { $_ }) -join ';'
if ($NonprodEmails -notmatch '^[^$"\s]+@[^$"\s]+$') { throw "-NonprodEmails must be ';'-separated addresses (no '$' or quotes)" }
$ProdEmails = (($ProdEmails -split '[;,\s]+') | Where-Object { $_ }) -join ';'
if ($ProdEmails -notmatch '^[^$"\s]+@[^$"\s]+$') { throw "-ProdEmails must be ';'-separated addresses (no '$' or quotes)" }
if ($AlertEmails) {
  # Contact point email-nonprod (name kept from before 2026-12-23) now gets only what no route below takes
  # (the hub's own alerts): every tenant=*-nonprod alert goes to relay grafana-relay (nonprod-relay:
  # threaded e-mail to -NonprodEmails, + Teams), every tenant=*-prod alert to relay grafana-relay-prod
  # (prod-relay: -ProdEmails, + Teams; since 2026-12-30). Each relay's own two alerts go by Grafana's
  # e-mail (nonprod-direct / prod-direct), never through a relay.
  # `$RELAY_TOKEN is expanded by Grafana's provisioning from its env (values.yaml envValueFrom), not here.
  $notify = @"
apiVersion: 1
contactPoints:
  - orgId: 1
    name: email-nonprod
    receivers:
      - uid: email-nonprod
        type: email
        settings:
          addresses: "$AlertEmails"
          singleEmail: true
  - orgId: 1
    name: nonprod-relay
    receivers:
      - uid: nonprod-relay
        type: webhook
        settings:
          url: http://grafana-relay.$Namespace.svc.cluster.local/alert
          httpMethod: POST
          authorization_scheme: Bearer
          authorization_credentials: `$RELAY_TOKEN
          maxAlerts: 50
        disableResolveMessage: false
  - orgId: 1
    name: nonprod-direct
    receivers:
      - uid: nonprod-direct
        type: email
        settings:
          addresses: "$NonprodEmails"
          singleEmail: true
  - orgId: 1
    name: prod-relay
    receivers:
      - uid: prod-relay
        type: webhook
        settings:
          url: http://grafana-relay-prod.$Namespace.svc.cluster.local/alert
          httpMethod: POST
          authorization_scheme: Bearer
          authorization_credentials: `$RELAY_TOKEN
          maxAlerts: 50
        disableResolveMessage: false
  - orgId: 1
    name: prod-direct
    receivers:
      - uid: prod-direct
        type: email
        settings:
          addresses: "$ProdEmails"
          singleEmail: true
policies:
  - orgId: 1
    receiver: email-nonprod
    group_by: [grafana_folder, alertname, cluster, environment, namespace]
    group_wait: 30s
    group_interval: 5m
    repeat_interval: 4h
    routes:
      - receiver: prod-direct
        object_matchers: [[alertname, "=~", "Prod alert relay down|Prod alert relay failing"]]
        group_by: [alertname]
        repeat_interval: 12h
        continue: false
      - receiver: nonprod-direct
        object_matchers: [[alertname, "=~", "Alert relay down|Alert relay failing"]]
        group_by: [alertname]
        repeat_interval: 12h
        continue: false
      - receiver: nonprod-relay
        object_matchers: [[tenant, "=~", ".+-nonprod"]]
        group_by: [grafana_folder, alertname, cluster, environment, namespace]
        group_wait: 30s
        group_interval: 5m
        repeat_interval: 12h
        continue: false
      - receiver: prod-relay
        object_matchers: [[tenant, "=~", ".+-prod"]]
        group_by: [grafana_folder, alertname, cluster, environment, namespace]
        group_wait: 30s
        group_interval: 5m
        repeat_interval: 4h
        continue: false
"@
} else {
  Write-Warning "No alert recipients (-AlertEmails or ALERT_EMAILS): alert rules are loaded but notifications go nowhere."
  $notify = "apiVersion: 1`n"
}

# SMTP login: Secret grafana-smtp, read by Grafana as GF_SMTP_USER /
# GF_SMTP_PASSWORD / GF_SMTP_FROM_ADDRESS (values.yaml envValueFrom).
$storedSmtpUser = & $stored grafana-smtp user
if (-not $SmtpUser) { $SmtpUser = $storedSmtpUser }
if ($SmtpUser -and -not $AlertEmails) { throw "-SmtpUser needs -AlertEmails: without recipients Grafana sends alerts to its built-in default contact point (example@email.com)" }
# Reuse the stored password only for the same mailbox; a new mailbox prompts below.
if ($SmtpUser -and -not $SmtpPassword -and $SmtpUser -eq $storedSmtpUser) { $SmtpPassword = & $stored grafana-smtp password }
if ($SmtpUser -and -not $SmtpPassword) {
  if (-not [Environment]::UserInteractive) { throw "No SMTP password for $SmtpUser stored yet: set `$env:SMTP_PASSWORD and re-run" }
  $sec = Read-Host "SMTP password for $SmtpUser" -AsSecureString
  $SmtpPassword = [Net.NetworkCredential]::new("", $sec).Password
}
if ($AlertEmails -and -not $SmtpUser) { Write-Warning "No SMTP mailbox (-SmtpUser): Grafana can't send the alert emails yet." }

$tmp = Join-Path ([IO.Path]::GetTempPath()) "grafana-alerting-$([guid]::NewGuid())"
New-Item -ItemType Directory $tmp | Out-Null
try {
  [IO.File]::WriteAllText("$tmp/notify.yaml", $notify)
  [IO.File]::WriteAllText("$tmp/alert-emails", $AlertEmails)
  $before = kubectl --context $ctx -n $Namespace get secret grafana-alerting-notify -o jsonpath="{.metadata.resourceVersion}" 2>$null
  kubectl --context $ctx -n $Namespace create secret generic grafana-alerting-notify --from-file="$tmp/notify.yaml" `
    --from-file="$tmp/alert-emails" --dry-run=client -o yaml | kubectl --context $ctx apply -f -
  if ($LASTEXITCODE -ne 0) { throw "creating grafana-alerting-notify failed" }
  $after = kubectl --context $ctx -n $Namespace get secret grafana-alerting-notify -o jsonpath="{.metadata.resourceVersion}"
  if ($before -and $before -ne $after) { $provisioningChanged = $true }

  if ($SmtpUser) {
    [IO.File]::WriteAllText("$tmp/user", $SmtpUser)
    [IO.File]::WriteAllText("$tmp/password", $SmtpPassword)
    $before = kubectl --context $ctx -n $Namespace get secret grafana-smtp -o jsonpath="{.metadata.resourceVersion}" 2>$null
    kubectl --context $ctx -n $Namespace create secret generic grafana-smtp --from-file="$tmp/user" --from-file="$tmp/password" `
      --dry-run=client -o yaml | kubectl --context $ctx apply -f -
    if ($LASTEXITCODE -ne 0) { throw "creating grafana-smtp failed" }
    $after = kubectl --context $ctx -n $Namespace get secret grafana-smtp -o jsonpath="{.metadata.resourceVersion}"
    # env vars are only read at start-up: restart on a change and on first creation
    if ($before -ne $after) { $provisioningChanged = $true }
  }
} finally {
  Remove-Item -Recurse -Force $tmp
}

# Alert relays: grafana-relay for the non-prod alerts (2026-12-23), grafana-relay-prod for the prod alerts
# (2026-12-30); template relay/relay.yaml, code relay/relay.py.
# Token: created once (Secret grafana-relay, key token), kept on re-runs like grafana-admin; Grafana gets
# it as $RELAY_TOKEN (values.yaml envValueFrom), so it must exist before the helm upgrade below.
if (-not (& $stored grafana-relay token)) {
  $relayToken = -join ((48..57) + (65..90) + (97..122) | Get-Random -Count 40 | ForEach-Object { [char]$_ })
  kubectl --context $ctx -n $Namespace create secret generic grafana-relay --from-literal=token=$relayToken
  if ($LASTEXITCODE -ne 0) { throw "creating grafana-relay failed" }
  $provisioningChanged = $true
}
kubectl --context $ctx -n $Namespace create configmap grafana-relay-code --from-file="relay.py=$PSScriptRoot/relay/relay.py" `
  --dry-run=client -o yaml | kubectl --context $ctx apply --server-side --force-conflicts -f -
if ($LASTEXITCODE -ne 0) { throw "creating grafana-relay-code failed" }
$titles = (Get-Content "$PSScriptRoot/runbooks/titles.json" -Raw | ConvertFrom-Json | ConvertTo-Json -Compress)
if ($titles -match "['$]") { throw "runbooks/titles.json must not contain a quote or a dollar sign" }
$teamsPassword = & $stored grafana-relay teams-app-password
$code = [IO.File]::ReadAllText("$PSScriptRoot/relay/relay.py")
# One relay per scope, from the same template (relay/relay.yaml): its own Deployment, Service, state disk,
# recipients, sender name, subject, Services board and Teams channel.
$relays = @(
  @{ name = "grafana-relay"; emails = $NonprodEmails; from = "aauti Non-prod Alerts"; subject = "aauti alert"
     board = "nonprod-services"; channel = $TeamsChannelId; channelParam = "-TeamsChannelId" },
  @{ name = "grafana-relay-prod"; emails = $ProdEmails; from = "aauti PROD Alerts"; subject = "aauti PROD alert"
     board = "prod-services"; channel = $TeamsProdChannelId; channelParam = "-TeamsProdChannelId" }
)
foreach ($r in $relays) {
  $teamsOn = $TeamsAppId -and $TeamsTenantId -and $r.channel -and $teamsPassword
  if (($TeamsAppId -or $r.channel) -and -not $teamsOn) {
    Write-Warning "$($r.name): Teams not switched on: needs -TeamsAppId, -TeamsTenantId, $($r.channelParam) and key teams-app-password in Secret grafana-relay (relay/README.md)."
  }
  $teamsEnv = if ($teamsOn) {
    @"
            - { name: TEAMS_APP_ID, value: "$TeamsAppId" }
            - { name: TEAMS_TENANT_ID, value: "$TeamsTenantId" }
            - { name: TEAMS_CHANNEL_ID, value: "$($r.channel)" }
            - { name: TEAMS_APP_PASSWORD, valueFrom: { secretKeyRef: { name: grafana-relay, key: teams-app-password } } }
"@ + "`n"   # the here-string drops its last line break; the placeholder's line is replaced whole
  } else { "" }
  $sumIn = [Text.Encoding]::UTF8.GetBytes("$code|$($r.emails)|$($r.from)|$($r.subject)|$($r.board)|$titles|$teamsEnv|$teamsPassword")
  $sum = -join ([Security.Cryptography.SHA256]::Create().ComputeHash($sumIn)[0..7] | ForEach-Object { $_.ToString("x2") })
  $relayYaml = [IO.File]::ReadAllText("$PSScriptRoot/relay/relay.yaml").
    Replace("__NAME__", $r.name).Replace("__FROM_NAME__", $r.from).Replace("__SUBJECT__", $r.subject).
    Replace("__DASHBOARD_UID__", $r.board).
    Replace("__CONFIG_SUM__", $sum).Replace("__ALERT_EMAILS__", $r.emails).
    Replace("__RUNBOOK_TITLES__", $titles).Replace("__TEAMS_ENV__`n", $teamsEnv).Replace("__TEAMS_ENV__`r`n", $teamsEnv)
  if ($relayYaml -match '__[A-Z_]+__') { throw "relay/relay.yaml: placeholder $($Matches[0]) not replaced" }
  $relayYaml | kubectl --context $ctx apply -f -
  if ($LASTEXITCODE -ne 0) { throw "applying the alert relay $($r.name) failed" }
}
foreach ($r in $relays) {
  kubectl --context $ctx -n $Namespace rollout status "deploy/$($r.name)" --timeout 5m
  if ($LASTEXITCODE -ne 0) { throw "$($r.name) rollout did not finish within 5m" }
}

# Chart is vendored next to this script (github.com is not reachable over the office VPN).
helm upgrade --install grafana "$PSScriptRoot/grafana-10.5.15.tgz" --kube-context $ctx `
  -n $Namespace -f "$PSScriptRoot/values.yaml" --wait --timeout 10m
if ($LASTEXITCODE -ne 0) { throw "helm install failed" }

# Mounted ConfigMap updates reach the pod only after the kubelet sync (~1-2 min),
# and alerting provisioning is only read at start-up: restart so changed
# dashboards / alert rules / contact points take effect immediately.
if ($provisioningChanged) {
  kubectl --context $ctx -n $Namespace rollout restart deploy/grafana
  if ($LASTEXITCODE -ne 0) { throw "restarting grafana failed" }
  kubectl --context $ctx -n $Namespace rollout status deploy/grafana --timeout 5m
  if ($LASTEXITCODE -ne 0) { throw "grafana rollout did not finish within 5m" }
}

Write-Host ""
Write-Host "Static IP: $ip  -> create Cloudflare A record 'grafana' -> $ip (DNS only / grey cloud)"
Write-Host "Cert status: kubectl --context $ctx -n $Namespace get managedcertificate grafana-cert"
