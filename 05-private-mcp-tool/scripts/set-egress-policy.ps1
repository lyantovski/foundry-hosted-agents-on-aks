#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Sets the egress allow-list (RAI policy) of the order-assistant agent, and
whether it may reach the private MCP tool.

.DESCRIPTION
Builds an egress policy with default action Deny (an allow-list) and these
rules, PUTs it as RAI policy private-mcp-egress on the Foundry account
(2026-09-01 API) and stores its ID as MCP_RAI_POLICY_ID:

- foundry-model: the Foundry account host, path /openai/* (Allow). Foundry's
  built-in rules only cover /api/projects/..., so without this rule the model
  call itself is denied. Leave it out with -NoModelRule to see that.
- telemetry-*: Application Insights ingestion and settings hosts (Allow), so
  the agent's own spans still reach Application Insights. -NoTelemetryRules
  leaves them out.
- private-mcp-tool: the function app's host (MCP_TOOL_HOST), Allow or Deny
  (-ToolAction).

-Mode Enforced blocks denied requests with HTTP 403, Audit only records
AuditWouldDeny, and Off detaches the policy from the agent (no egress proxy:
the sandbox reaches the private network directly).

A running sandbox keeps the policy it started with. Unless -SkipAgentUpdate is
set and if the agent exists, the script deletes the agent's sessions, so the
next request starts a sandbox that reads the new rules. Changing rules or mode
needs nothing else (verified); attaching or detaching the policy (-Mode Off and
back) changes the agent definition, so the script then also creates a new
agent version from the latest one (same image, no rebuild).
#>
[CmdletBinding()]
param(
    [ValidateSet("Enforced", "Audit", "Off")]
    [string]$Mode = "Enforced",
    [ValidateSet("Allow", "Deny")]
    [string]$ToolAction = "Allow",
    [switch]$NoModelRule,
    [switch]$NoTelemetryRules,
    [switch]$SkipAgentUpdate,
    [string]$PolicyName = "private-mcp-egress",
    [string]$AgentName = "order-assistant",
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }

function Get-EnvValue([string]$Name, [switch]$Optional) {
    $value = azd env get-value $Name --cwd $projectDir @envArgs 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) {
        if ($Optional) { return $null }
        throw "The azd environment has no $Name. Run init-env.ps1 and provision-private-tool.ps1 first."
    }
    return $value
}

function New-Rule([string]$Name, [string]$HostName, [string]$Action, [string]$Path) {
    $match = [ordered]@{ host = $HostName }
    if ($Path) { $match.path = $Path }
    return [ordered]@{ name = $Name; ruleType = "Fqdn"; match = $match; action = @{ actionType = $Action } }
}

$projectId = Get-EnvValue AZURE_AI_PROJECT_ID
$endpoint = (Get-EnvValue FOUNDRY_PROJECT_ENDPOINT).TrimEnd("/")
$toolHost = Get-EnvValue MCP_TOOL_HOST
$accountId = $projectId -replace "/projects/[^/]+$", ""
$policyId = "$accountId/raiPolicies/$PolicyName"
$policyUrl = "https://management.azure.com$($policyId)?api-version=2026-09-01"

$rules = @()
if (-not $NoModelRule) {
    $modelHosts = @(([uri]$endpoint).Host)
    $openAi = Get-EnvValue AZURE_OPENAI_ENDPOINT -Optional
    if ($openAi -and ([uri]$openAi).Host -notin $modelHosts) { $modelHosts += ([uri]$openAi).Host }
    $i = 0
    foreach ($hostName in $modelHosts) {
        $rules += New-Rule ("foundry-model" + ($(if ($i) { "-$i" } else { "" }))) $hostName "Allow" "/openai/*"
        $i++
    }
}
if (-not $NoTelemetryRules) {
    $rules += New-Rule "telemetry-ingestion" "*.in.applicationinsights.azure.com" "Allow"
    $rules += New-Rule "telemetry-live-metrics" "*.livediagnostics.monitor.azure.com" "Allow"
    $rules += New-Rule "telemetry-settings" "settings.sdk.monitor.azure.com" "Allow"
}
$rules += New-Rule "private-mcp-tool" $toolHost $ToolAction

$filters = foreach ($source in "Prompt", "Completion") {
    foreach ($name in "Hate", "Sexual", "Violence", "Selfharm") {
        @{ name = $name; severityThreshold = "Medium"; blocking = $true; enabled = $true; source = $source }
    }
}
$body = @{
    properties = @{
        basePolicyName = "Microsoft.DefaultV2"
        mode           = "Blocking"
        contentFilters = @($filters) + @(@{ name = "Jailbreak"; blocking = $true; enabled = $true; source = "Prompt" })
        egressPolicy   = [ordered]@{
            mode          = $(if ($Mode -eq "Off") { "Enforced" } else { $Mode })
            defaultAction = "Deny"
            rules         = $rules
        }
    }
}

$bodyFile = New-TemporaryFile
try {
    $body | ConvertTo-Json -Depth 20 | Set-Content $bodyFile -Encoding utf8
    az rest --method put --url $policyUrl --headers "Content-Type=application/json" --body "@$bodyFile" --output none
    if ($LASTEXITCODE -ne 0) { throw "Creating or updating RAI policy $PolicyName failed." }
} finally {
    Remove-Item $bodyFile -ErrorAction SilentlyContinue
}
azd env set MCP_RAI_POLICY_ID $policyId --cwd $projectDir @envArgs | Out-Null
if ($LASTEXITCODE -ne 0) { throw "azd env set MCP_RAI_POLICY_ID failed." }

$saved = (az rest --method get --url $policyUrl --output json | ConvertFrom-Json).properties.egressPolicy
Write-Host "RAI policy $PolicyName ($(if ($Mode -eq 'Off') { 'detached from the agent' } else { "egress mode $($saved.mode)" }), default action $($saved.defaultAction))"
foreach ($rule in $saved.rules) {
    $target = $rule.match.host + $(if ($rule.match.path) { $rule.match.path } else { "" })
    Write-Host ("  {0,-6} {1,-56} {2}" -f $rule.action.actionType, $target, $rule.name)
}

if ($SkipAgentUpdate) { return }
$token = az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
if ($LASTEXITCODE -ne 0) { throw "Couldn't get a Foundry token. Run 'az login'." }
$headers = @{ Authorization = "Bearer $token" }
$agent = Invoke-RestMethod "$endpoint/agents/$($AgentName)?api-version=v1" -Headers $headers -SkipHttpErrorCheck `
    -StatusCodeVariable status
if ($status -eq 404) {
    Write-Host "Agent $AgentName doesn't exist yet. Run ./scripts/deploy.ps1 to create it with this policy."
    return
}
if ($status -ge 300) { throw "Reading agent $AgentName failed: HTTP $status" }

# The policy's rules and mode are read when a session starts, so deleting the sessions is enough for them. Attaching
# or detaching the policy changes the agent definition: that needs a new version (same image, no rebuild).
$latest = $agent.versions.latest
$definition = $latest.definition
$attached = [bool]$definition.rai_config.rai_policy_name
$wantAttached = $Mode -ne "Off"
if ($attached -ne $wantAttached -or ($wantAttached -and $definition.rai_config.rai_policy_name -ne $policyId)) {
    if ($wantAttached) {
        $definition | Add-Member -NotePropertyName rai_config -NotePropertyValue @{ rai_policy_name = $policyId } -Force
    } else {
        $definition.PSObject.Properties.Remove("rai_config")
    }
    $metadata = @{}
    if ($latest.metadata) {
        foreach ($p in $latest.metadata.PSObject.Properties) { if ($p.Value -is [string]) { $metadata[$p.Name] = $p.Value } }
    }
    $versionBody = @{
        definition  = $definition
        description = $(if ($wantAttached) { "Egress policy $PolicyName attached" } else { "Egress policy detached (Off)" })
        metadata    = $metadata
    } | ConvertTo-Json -Depth 30
    $created = Invoke-RestMethod -Method Post "$endpoint/agents/$AgentName/versions?api-version=v1" -Headers $headers `
        -ContentType "application/json" -Body $versionBody
    Write-Host "Created $AgentName version $($created.version): $($created.description)"
} else {
    Write-Host "$AgentName version $($latest.version) already $(if ($wantAttached) { "uses $PolicyName" } else { 'has no egress policy' }); no new version needed."
}

$deleteArgs = @{ AgentName = $AgentName }
if ($Environment) { $deleteArgs.Environment = $Environment }
& (Join-Path $PSScriptRoot "delete-sessions.ps1") @deleteArgs
Write-Host "The next request starts a new sandbox with this egress configuration."
