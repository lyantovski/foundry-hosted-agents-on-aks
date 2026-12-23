# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Grants the deployed demo agents the roles they need.

.DESCRIPTION
Each hosted agent runs with its own Entra agent identity.
- Every agent gets Cognitive Services OpenAI User on the Foundry account so
  it can call the gpt-oss model deployment.
- The travel-concierge orchestrator also gets Foundry Agent Consumer on the
  Foundry project so it can invoke the specialist agents.
Existing assignments are left unchanged. Run after 'azd deploy'. A new
assignment can take a few minutes to take effect.
#>
[CmdletBinding()]
param(
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$demoDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }

function Get-DemoValue([string]$Name, [switch]$Required) {
    $value = azd env get-value $Name --cwd $demoDir @envArgs 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) {
        if ($Required) { throw "The demo azd environment has no $Name. Run init-demo-env and 'azd deploy' first." }
        return $null
    }
    return $value
}

function Grant-Role([string]$PrincipalId, [string]$RoleId, [string]$RoleName, [string]$Scope, [string]$Label) {
    $existing = az role assignment list --assignee $PrincipalId --role $RoleId --scope $Scope --output json | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0) { throw "Couldn't read role assignments for $Label." }
    if (@($existing).Count -gt 0) {
        Write-Host "  [exists]  $RoleName -> $Label"
        return
    }
    az role assignment create --assignee-object-id $PrincipalId --assignee-principal-type ServicePrincipal `
        --role $RoleId --scope $Scope --output none
    if ($LASTEXITCODE -ne 0) { throw "Couldn't assign $RoleName to $Label." }
    Write-Host "  [granted] $RoleName -> $Label"
}

# Built-in role definition IDs; names can change, IDs don't.
$openAiUser = "5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"    # Cognitive Services OpenAI User
$agentConsumer = "eed3b665-ab3a-47b6-8f48-c9382fb1dad6" # Foundry Agent Consumer

$projectId = Get-DemoValue AZURE_AI_PROJECT_ID -Required
$accountId = $projectId -replace "/projects/[^/]+$", ""

$agents = @(
    @{ Service = "travel-city-guide"; Orchestrator = $false },
    @{ Service = "travel-itinerary-planner"; Orchestrator = $false },
    @{ Service = "travel-budget-advisor"; Orchestrator = $false },
    @{ Service = "travel-concierge"; Orchestrator = $true }
)

foreach ($agent in $agents) {
    $key = "AGENT_" + ($agent.Service.ToUpperInvariant() -replace "[^A-Z0-9]", "_") + "_INSTANCE_IDENTITY_PRINCIPAL_ID"
    $principal = Get-DemoValue $key
    if (-not $principal) {
        Write-Warning "$($agent.Service) has no agent identity in the azd environment. Deploy it first."
        continue
    }
    Write-Host "$($agent.Service) ($principal)"
    Grant-Role $principal $openAiUser "Cognitive Services OpenAI User" $accountId $agent.Service
    if ($agent.Orchestrator) {
        Grant-Role $principal $agentConsumer "Foundry Agent Consumer" $projectId $agent.Service
    }
}
