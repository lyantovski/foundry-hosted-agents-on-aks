#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Shows the network egress decisions for the order-assistant agent: the private
MCP tool, the model path and everything else its sandbox tried to reach.

.DESCRIPTION
The foundry-egress-proxy writes one "Network egress decision" dependency to the
project's Application Insights for every outbound request it evaluates. This
lists them, newest first: the decision (Allow, Deny or AuditWouldDeny), the
request, the matched rule and the mode. Foundry's own calls to the project's
storage APIs (rule foundry-token-injection) are hidden unless -IncludePlatform
is set. Telemetry takes 1-3 minutes to arrive. Uses the Application Insights
query API through 'az rest'.
#>
[CmdletBinding()]
param(
    [int]$Minutes = 60,
    [switch]$IncludePlatform,
    [string]$AgentName = "order-assistant",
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
$appId = az resource show --ids $appInsights --query properties.AppId -o tsv
if ($LASTEXITCODE -ne 0 -or -not $appId) { throw "Couldn't read the Application Insights resource." }

$query = @"
dependencies
| where timestamp > ago($($Minutes)m)
| where tostring(customDimensions.dependencyType) == 'NetworkEgressDecision'
| extend d = customDimensions
| where tostring(d['gen_ai.agent.name']) in ('', '$AgentName')
| extend host = tostring(d.host), path = tostring(d.path), rule = tostring(d.matchedRule)
$(if ($IncludePlatform) { "" } else { "| where rule != 'foundry-token-injection'" })
| project timestamp, decision = tostring(d.effectiveDecision), method = tostring(d.method), host, path,
          rule, enforcement = tostring(d.enforcement)
| order by timestamp desc
| take 50
"@
$bodyFile = New-TemporaryFile
try {
    @{ query = $query; timespan = "PT$($Minutes)M" } | ConvertTo-Json | Set-Content $bodyFile -Encoding utf8
    $result = az rest --method post --url "https://api.applicationinsights.io/v1/apps/$appId/query" `
        --resource https://api.applicationinsights.io --headers "Content-Type=application/json" --body "@$bodyFile" `
        --output json | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "The Application Insights query failed." }
} finally {
    Remove-Item $bodyFile -ErrorAction SilentlyContinue
}
$rows = $result.tables[0].rows
if (-not $rows) {
    Write-Host "No egress decisions in the last $Minutes minutes. Telemetry takes 1-3 minutes; try again shortly."
    return
}
$rows | ForEach-Object {
    $path = if ($_[4].Length -gt 32) { $_[4].Substring(0, 32) + "..." } else { $_[4] }
    [pscustomobject]@{
        Time        = ([datetime]$_[0]).ToLocalTime().ToString("HH:mm:ss")
        Decision    = $_[1]
        Request     = "$($_[2]) $($_[3])$path"
        Rule        = $_[5]
        Enforcement = $_[6]
    }
} | Format-Table -AutoSize
