#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Shows the network egress decisions recorded for the egress-probe agent.

.DESCRIPTION
The foundry-egress-proxy writes one "Network egress decision" dependency to the
project's Application Insights for every outbound request it evaluates. This
lists them, newest first: the decision (Allow, Deny or AuditWouldDeny), the
matched rule and whether the policy was enforced or audited. Telemetry can
take a few minutes to arrive.
#>
[CmdletBinding()]
param(
    [int]$Minutes = 60,
    [switch]$IncludePlatform,
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }

$appInsights = azd env get-value APPLICATIONINSIGHTS_RESOURCE_ID --cwd $projectDir @envArgs 2>$null
if ($LASTEXITCODE -ne 0 -or -not $appInsights) {
    throw "The azd environment has no APPLICATIONINSIGHTS_RESOURCE_ID. Run scripts/init-env.ps1 again."
}

# Platform traffic (model calls, Foundry storage, telemetry) is allowed by built-in rules.
$platformFilter = if ($IncludePlatform) { "" } else {
    "| where host !endswith '.azure.com' and host !endswith '.azure.net' and host !endswith '.windows.net'"
}
$query = @"
dependencies
| where timestamp > ago($($Minutes)m)
| where type == 'NetworkEgressDecision' or tostring(customDimensions.dependencyType) == 'NetworkEgressDecision'
| extend d = customDimensions
| extend host = tostring(d.host), decision = tostring(d.effectiveDecision), rule = tostring(d.matchedRule),
         enforcement = tostring(d.enforcement), method = tostring(d.method), reason = tostring(d.decisionReason)
| where tostring(d['gen_ai.agent.name']) in ('', 'egress-probe')
$platformFilter
| project timestamp, decision, method, host, rule, enforcement, reason
| order by timestamp desc
| take 50
"@ -replace "\r?\n", " "

$result = az monitor app-insights query --ids $appInsights --analytics-query $query -o json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "The Application Insights query failed." }
$rows = $result.tables[0].rows
if (-not $rows) {
    Write-Host "No egress decisions in the last $Minutes minutes. Telemetry can take a few minutes; try again shortly."
    return
}
$rows | ForEach-Object {
    [pscustomobject]@{
        Time        = ([datetime]$_[0]).ToLocalTime().ToString("HH:mm:ss")
        Decision    = $_[1]
        Request     = "$($_[2]) $($_[3])"
        Rule        = $_[4]
        Enforcement = $_[5]
        Reason      = $_[6]
    }
} | Format-Table -AutoSize -Wrap
