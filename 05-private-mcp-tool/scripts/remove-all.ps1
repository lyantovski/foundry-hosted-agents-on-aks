#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Removes everything use case 5 created: the dashboard, the order-assistant
agent, its RAI policy, the private MCP function app and the tools network.

.DESCRIPTION
Deletes, in order: the dashboard (namespace private-mcp, its ClusterRole and
the id-mcp-dashboard identity with its role assignments), the agent's sessions
and the agent, the RAI policy
private-mcp-egress, the private endpoint, the function app with its Flex plan
and storage account, the private DNS zone with its links, both peerings and
the tools virtual network. The root sample's resources and the other use
cases aren't touched. Asks for confirmation unless -Force is set.
#>
[CmdletBinding()]
param(
    [switch]$Force,
    [string]$VnetName = "vnet-private-tools",
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }
$zone = "privatelink.azurewebsites.net"

function Get-EnvValue([string]$Name) {
    $value = azd env get-value $Name --cwd $projectDir @envArgs 2>$null
    if ($LASTEXITCODE -ne 0) { return $null }
    return $value
}

function Remove-IfExists([string]$Label, [string[]]$Show, [string[]]$Delete) {
    az @Show --only-show-errors --output none 2>$null
    if ($LASTEXITCODE -ne 0) { Write-Host "  [absent]  $Label"; return }
    az @Delete --only-show-errors --output none
    if ($LASTEXITCODE -ne 0) { throw "Deleting $Label failed." }
    Write-Host "  [deleted] $Label"
}

$resourceGroup = Get-EnvValue AZURE_RESOURCE_GROUP
$aksId = Get-EnvValue AKS_RESOURCE_ID
$functionName = Get-EnvValue MCP_FUNCTION_NAME
$policyId = Get-EnvValue MCP_RAI_POLICY_ID
if (-not $resourceGroup -or -not $aksId) { throw "The azd environment isn't set up. Run scripts/init-env.ps1 first." }
if (-not $Force) {
    $answer = Read-Host "Delete the dashboard, the order-assistant agent, its RAI policy, $functionName and $VnetName? (y/N)"
    if ($answer -ne "y") { return }
}

Write-Host "Dashboard"
$aksName = $aksId.Split("/")[-1]
kubectl --context $aksName delete namespace private-mcp --ignore-not-found --wait=false 2>$null | Out-Null
kubectl --context $aksName delete clusterrolebinding,clusterrole mcp-dashboard-pod-reader --ignore-not-found 2>$null | Out-Null
Write-Host ("  {0} namespace private-mcp and the dashboard ClusterRole" -f $(if ($LASTEXITCODE -eq 0) { "[deleted]" } else { "[skipped: kubectl failed]" }))
$dashboardPrincipal = az identity show --resource-group $resourceGroup --name id-mcp-dashboard --query principalId --output tsv 2>$null
if ($LASTEXITCODE -eq 0 -and $dashboardPrincipal) {
    $assignments = az role assignment list --assignee $dashboardPrincipal --all --query "[].id" --output tsv 2>$null
    foreach ($assignment in @($assignments | Where-Object { $_ })) {
        az role assignment delete --ids $assignment --output none 2>$null
    }
}
Remove-IfExists "identity id-mcp-dashboard" `
    @("identity", "show", "--resource-group", $resourceGroup, "--name", "id-mcp-dashboard") `
    @("identity", "delete", "--resource-group", $resourceGroup, "--name", "id-mcp-dashboard")

Write-Host "Agent"
$deleteArgs = @{}
if ($Environment) { $deleteArgs.Environment = $Environment }
& (Join-Path $PSScriptRoot "delete-sessions.ps1") @deleteArgs
Push-Location $projectDir
try {
    azd ai agent delete order-assistant --no-prompt @envArgs 2>$null
    Write-Host ("  {0} order-assistant" -f $(if ($LASTEXITCODE -eq 0) { "[deleted]" } else { "[absent or failed]" }))
} finally {
    Pop-Location
}
if ($policyId) {
    az rest --method delete --url "https://management.azure.com$($policyId)?api-version=2026-09-01" --output none 2>$null
    Write-Host "  [deleted] RAI policy $($policyId.Split('/')[-1])"
}

Write-Host "Private MCP tool"
if ($functionName) {
    Remove-IfExists "private endpoint pe-$functionName" @("network", "private-endpoint", "show", "-g", $resourceGroup, "-n", "pe-$functionName") `
        @("network", "private-endpoint", "delete", "-g", $resourceGroup, "-n", "pe-$functionName")
    $plan = az functionapp show -g $resourceGroup -n $functionName --query appServicePlanId -o tsv 2>$null
    $storage = "stmcp" + $functionName.Substring("func-mcp-".Length)
    Remove-IfExists $functionName @("functionapp", "show", "-g", $resourceGroup, "-n", $functionName) `
        @("functionapp", "delete", "-g", $resourceGroup, "-n", $functionName)
    if ($plan) { Remove-IfExists "plan $($plan.Split('/')[-1])" @("resource", "show", "--ids", $plan) @("resource", "delete", "--ids", $plan) }
    Remove-IfExists "storage $storage" @("storage", "account", "show", "-g", $resourceGroup, "-n", $storage) `
        @("storage", "account", "delete", "-g", $resourceGroup, "-n", $storage, "--yes")
}

Write-Host "Network"
foreach ($link in "tools", "aks") {
    Remove-IfExists "DNS link $link" @("network", "private-dns", "link", "vnet", "show", "-g", $resourceGroup, "-z", $zone, "-n", $link) `
        @("network", "private-dns", "link", "vnet", "delete", "-g", $resourceGroup, "-z", $zone, "-n", $link, "--yes")
}
Remove-IfExists $zone @("network", "private-dns", "zone", "show", "-g", $resourceGroup, "-n", $zone) `
    @("network", "private-dns", "zone", "delete", "-g", $resourceGroup, "-n", $zone, "--yes")
$nodeGroup = az aks show -g $aksId.Split("/")[4] -n $aksId.Split("/")[-1] --query nodeResourceGroup -o tsv 2>$null
$aksVnet = az network vnet list -g $nodeGroup --query "[0].name" -o tsv 2>$null
if ($aksVnet) {
    Remove-IfExists "peering aks-to-tools" @("network", "vnet", "peering", "show", "-g", $nodeGroup, "--vnet-name", $aksVnet, "-n", "aks-to-tools") `
        @("network", "vnet", "peering", "delete", "-g", $nodeGroup, "--vnet-name", $aksVnet, "-n", "aks-to-tools")
}
Remove-IfExists "peering tools-to-aks" @("network", "vnet", "peering", "show", "-g", $resourceGroup, "--vnet-name", $VnetName, "-n", "tools-to-aks") `
    @("network", "vnet", "peering", "delete", "-g", $resourceGroup, "--vnet-name", $VnetName, "-n", "tools-to-aks")
Remove-IfExists $VnetName @("network", "vnet", "show", "-g", $resourceGroup, "-n", $VnetName) `
    @("network", "vnet", "delete", "-g", $resourceGroup, "-n", $VnetName)
Write-Host "Done."
