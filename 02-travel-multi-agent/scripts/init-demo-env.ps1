# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Creates the demo azd environment from the root sample's environment.

.DESCRIPTION
The demo deploys agents into the Foundry project and BYO AKS cluster that the
root sample already provisioned. This copies the required, non-secret values
from the root azd environment into a new environment for the demo project.
Run it from any directory.
#>
[CmdletBinding()]
param(
    [string]$RootEnvironment,
    [string]$DemoEnvironment = "travel-demo"
)

$ErrorActionPreference = "Stop"
$demoDir = Split-Path -Parent $PSScriptRoot
$rootDir = Split-Path -Parent $demoDir
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"

if (-not $RootEnvironment) {
    $configPath = Join-Path $rootDir ".azure/config.json"
    if (-not (Test-Path $configPath)) {
        throw "No azd environment found in $rootDir. Provision the root sample first, or pass -RootEnvironment."
    }
    $RootEnvironment = (Get-Content $configPath -Raw | ConvertFrom-Json).defaultEnvironment
}

function Get-RootValue([string]$Name) {
    $value = azd env get-value $Name --cwd $rootDir --environment $RootEnvironment 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return $value
}

$required = @(
    "AZURE_SUBSCRIPTION_ID", "AZURE_LOCATION", "AZURE_TENANT_ID", "AZURE_RESOURCE_GROUP",
    "AZURE_AI_ACCOUNT_NAME", "AZURE_AI_PROJECT_NAME", "AZURE_AI_PROJECT_ID", "FOUNDRY_PROJECT_ENDPOINT",
    "AZURE_AI_MODEL_DEPLOYMENT_NAME", "AZURE_CONTAINER_REGISTRY_ENDPOINT",
    "AZURE_CONTAINER_REGISTRY_RESOURCE_ID", "AKS_RESOURCE_ID"
)
$optional = @("AZURE_AI_PROJECT_ACR_CONNECTION_NAME", "AZURE_OPENAI_ENDPOINT", "ENABLE_HOSTED_AGENTS")

$values = [ordered]@{}
foreach ($name in $required + $optional) {
    $value = Get-RootValue $name
    if ($value) { $values[$name] = $value }
    elseif ($required -contains $name) {
        throw "The root environment '$RootEnvironment' has no $name. Run 'azd provision' and 'azd deploy' for the root sample first."
    }
}

Push-Location $demoDir
try {
    $existing = azd env list --output json | ConvertFrom-Json
    if ($existing.Name -contains $DemoEnvironment) {
        azd env select $DemoEnvironment | Out-Null
    } else {
        azd env new $DemoEnvironment --subscription $values.AZURE_SUBSCRIPTION_ID --location $values.AZURE_LOCATION --no-prompt | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "azd env new failed." }
    }
    foreach ($entry in $values.GetEnumerator()) {
        azd env set $entry.Key $entry.Value --environment $DemoEnvironment | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "azd env set $($entry.Key) failed." }
    }
    azd env set AZURE_AI_PROJECT_ENDPOINT $values.FOUNDRY_PROJECT_ENDPOINT --environment $DemoEnvironment | Out-Null
} finally {
    Pop-Location
}

Write-Host "Demo environment '$DemoEnvironment' now targets project $($values.AZURE_AI_PROJECT_NAME) and cluster $($values.AKS_RESOURCE_ID.Split('/')[-1])."
Write-Host "Next: cd 02-travel-multi-agent; azd deploy; ./scripts/grant-agent-roles.ps1"
