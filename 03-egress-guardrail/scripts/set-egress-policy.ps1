#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Creates or updates the network egress guardrail (RAI policy) for the egress-probe agent.

.DESCRIPTION
Reads the egress rules from policy/egress-policy.json, wraps them in an RAI
policy with the default content filters (an RAI policy requires them), and
PUTs it on the Foundry account with the 2026-09-01 API. Then stores the
policy's resource ID in the azd environment as EGRESS_RAI_POLICY_ID, which
azure.yaml attaches to the agent.

A sandbox reads the policy when its session starts and keeps it. After changing
the mode or rules, use a new session (the test scripts start one; delete old
sessions with delete-sessions.ps1). Run deploy.ps1 only to attach the policy
the first time or to attach a different one.
#>
[CmdletBinding()]
param(
    [ValidateSet("Audit", "Enforced")]
    [string]$Mode,
    [string]$PolicyName = "egress-test-fox-allow-cnn-deny",
    [string]$RulesFile,
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }
if (-not $RulesFile) { $RulesFile = Join-Path $projectDir "policy/egress-policy.json" }

function Get-EnvValue([string]$Name) {
    $value = azd env get-value $Name --cwd $projectDir @envArgs 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) { throw "The azd environment has no $Name. Run scripts/init-env.ps1 first." }
    return $value
}

$projectId = Get-EnvValue AZURE_AI_PROJECT_ID
$accountId = $projectId -replace "/projects/[^/]+$", ""
$policyId = "$accountId/raiPolicies/$PolicyName"
$url = "https://management.azure.com$($policyId)?api-version=2026-09-01"

$egressPolicy = Get-Content $RulesFile -Raw | ConvertFrom-Json
if ($Mode) { $egressPolicy.mode = $Mode }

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
        egressPolicy   = $egressPolicy
    }
}

$bodyFile = New-TemporaryFile
try {
    $body | ConvertTo-Json -Depth 20 | Set-Content $bodyFile -Encoding utf8
    az rest --method put --url $url --headers "Content-Type=application/json" --body "@$bodyFile" --output none
    if ($LASTEXITCODE -ne 0) { throw "Creating or updating RAI policy $PolicyName failed." }
} finally {
    Remove-Item $bodyFile -ErrorAction SilentlyContinue
}

$saved = az rest --method get --url $url --output json | ConvertFrom-Json
$saved = $saved.properties.egressPolicy
Write-Host "RAI policy: $PolicyName"
Write-Host "  egress mode: $($saved.mode), default action: $($saved.defaultAction)"
foreach ($rule in $saved.rules) {
    Write-Host ("  {0,-6} {1,-12} ({2})" -f $rule.action.actionType, $rule.match.host, $rule.name)
}

azd env set EGRESS_RAI_POLICY_ID $policyId --cwd $projectDir @envArgs | Out-Null
if ($LASTEXITCODE -ne 0) { throw "azd env set EGRESS_RAI_POLICY_ID failed." }
Write-Host "Set EGRESS_RAI_POLICY_ID. First time: run ./scripts/deploy.ps1 to attach it. After that, changes apply to new sessions."
