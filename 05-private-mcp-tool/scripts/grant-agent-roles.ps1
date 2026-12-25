#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Grants the order-assistant agent the role it needs to call the model.

.DESCRIPTION
The hosted agent runs with its own Entra agent identity. It needs Cognitive
Services OpenAI User on the Foundry account to call the gpt-oss model
deployment. An existing assignment is left unchanged. Run after 'azd deploy';
a new assignment can take a few minutes to take effect.
#>
[CmdletBinding()]
param(
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }

function Get-EnvValue([string]$Name) {
    $value = azd env get-value $Name --cwd $projectDir @envArgs 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) { throw "The azd environment has no $Name. Run init-env and 'azd deploy' first." }
    return $value
}

$openAiUser = "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd" # Cognitive Services OpenAI User
$accountId = (Get-EnvValue AZURE_AI_PROJECT_ID) -replace "/projects/[^/]+$", ""
$principal = Get-EnvValue AGENT_ORDER_ASSISTANT_INSTANCE_IDENTITY_PRINCIPAL_ID

$existing = az role assignment list --assignee $principal --role $openAiUser --scope $accountId --output json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "Couldn't read role assignments for order-assistant." }
if (@($existing).Count -gt 0) {
    Write-Host "[exists]  Cognitive Services OpenAI User -> order-assistant ($principal)"
    return
}
az role assignment create --assignee-object-id $principal --assignee-principal-type ServicePrincipal `
    --role $openAiUser --scope $accountId --output none
if ($LASTEXITCODE -ne 0) { throw "Couldn't assign Cognitive Services OpenAI User to order-assistant." }
Write-Host "[granted] Cognitive Services OpenAI User -> order-assistant ($principal)"
