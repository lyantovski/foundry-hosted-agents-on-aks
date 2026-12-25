#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Deploys the order-assistant agent with the guardrail from MCP_RAI_POLICY_ID attached.

.DESCRIPTION
azd doesn't expand ${VAR} references inside a service's 'policies' list, and the
policy's full resource ID contains the subscription ID, which shouldn't be
committed. This wrapper puts the ID from the azd environment into azure.yaml
only for the duration of 'azd deploy', then restores the file. Each deploy
creates a new agent version; new sessions use it.
#>
[CmdletBinding()]
param(
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }
$placeholder = '${MCP_RAI_POLICY_ID}'

$policyId = azd env get-value MCP_RAI_POLICY_ID --cwd $projectDir @envArgs 2>$null
if ($LASTEXITCODE -ne 0 -or $policyId -notmatch "^/subscriptions/.+/raiPolicies/[^/]+$") {
    throw "MCP_RAI_POLICY_ID isn't set to an RAI policy resource ID. Run scripts/set-egress-policy.ps1 first."
}
$serverUrl = azd env get-value MCP_SERVER_URL --cwd $projectDir @envArgs 2>$null
if ($LASTEXITCODE -ne 0 -or -not $serverUrl) {
    throw "MCP_SERVER_URL isn't set. Run scripts/provision-private-tool.ps1 first."
}

$azureYaml = Join-Path $projectDir "azure.yaml"
$original = Get-Content $azureYaml -Raw
if (-not $original.Contains($placeholder)) { throw "azure.yaml has no $placeholder placeholder to fill in." }

Push-Location $projectDir
try {
    Set-Content $azureYaml $original.Replace($placeholder, $policyId) -NoNewline
    azd deploy order-assistant --no-prompt @envArgs
    if ($LASTEXITCODE -ne 0) { throw "azd deploy failed." }
} finally {
    Set-Content $azureYaml $original -NoNewline
    Pop-Location
}
Write-Host "Deployed order-assistant with RAI policy $($policyId.Split('/')[-1])."
