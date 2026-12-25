#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Creates the private MCP tool: a tools virtual network peered with the AKS
cluster's network, and an MCP server on Azure Functions Flex Consumption that
is reachable only through a private endpoint.

.DESCRIPTION
Run after init-env.ps1. Every step checks what exists first, so the script can
be run again. In the root sample's resource group it creates:

1. Virtual network vnet-private-tools (10.100.0.0/24): subnet private-endpoints
   (10.100.0.0/26) and subnet function-integration (10.100.0.64/26, delegated
   to Microsoft.App/environments). It's peered both ways with the cluster's
   AKS-managed virtual network (in the node resource group).
2. Private DNS zone privatelink.azurewebsites.net, linked to both networks, so
   the sandboxes on AKS resolve the function's normal host name to its private
   IP address through the cluster's DNS.
3. A storage account with private endpoints for blob, queue and table (and
   their privatelink zones, linked to the tools network). Public network access
   and shared keys stay off: the function app uses its managed identity and
   reaches its storage through the tools network.
4. A Flex Consumption function app (Python 3.13), integrated with the
   function-integration subnet, tagged azd-service-name=private-mcp, and a
   private endpoint for it.
5. Access restrictions: the public site denies everything, so the tool is only
   reachable over the private endpoint; the deployment (SCM) site stays
   reachable so azd can deploy from outside the network.
6. 'azd deploy private-mcp' to publish tools/private-mcp, and a check that the
   public site refuses this machine.

It stores MCP_FUNCTION_NAME, MCP_TOOL_HOST and MCP_SERVER_URL in the azd
environment. Requires az and permission to create network, storage and web
resources and role assignments in the resource group, and to add a peering to
the cluster's network.
#>
[CmdletBinding()]
param(
    [string]$Environment,
    [string]$VnetName = "vnet-private-tools",
    [string]$AddressPrefix = "10.100.0.0/24",
    [string]$EndpointSubnetPrefix = "10.100.0.0/26",
    [string]$IntegrationSubnetPrefix = "10.100.0.64/26",
    [switch]$SkipCodeDeploy
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }
$sitesZone = "privatelink.azurewebsites.net"

function Get-EnvValue([string]$Name) {
    $value = azd env get-value $Name --cwd $projectDir @envArgs 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) { throw "The azd environment has no $Name. Run scripts/init-env.ps1 first." }
    return $value
}

function Invoke-Az {
    $output = az @args --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw "az $($args -join ' ') failed." }
    return $output
}

function Test-Az {
    az @args --only-show-errors --output none 2>$null
    return $LASTEXITCODE -eq 0
}

function Set-EnvValue([string]$Name, [string]$Value) {
    azd env set $Name $Value --cwd $projectDir @envArgs | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "azd env set $Name failed." }
}

function Add-DnsZone([string]$Zone, [hashtable]$Links) {
    if (Test-Az network private-dns zone show -g $resourceGroup -n $Zone) {
        Write-Host "  [exists]  $Zone"
    } else {
        Invoke-Az network private-dns zone create -g $resourceGroup -n $Zone --output none | Out-Null
        Write-Host "  [created] $Zone"
    }
    foreach ($link in $Links.GetEnumerator()) {
        if (-not (Test-Az network private-dns link vnet show -g $resourceGroup -z $Zone -n $link.Key)) {
            Invoke-Az network private-dns link vnet create -g $resourceGroup -z $Zone -n $link.Key -v $link.Value `
                -e false --output none | Out-Null
            Write-Host "  [created] $Zone link $($link.Key)"
        }
    }
}

function Add-PrivateEndpoint([string]$Name, [string]$ResourceId, [string]$GroupId, [string]$Zone) {
    if (Test-Az network private-endpoint show -g $resourceGroup -n $Name) {
        Write-Host "  [exists]  $Name"
    } else {
        Invoke-Az network private-endpoint create -g $resourceGroup -n $Name -l $location --vnet-name $VnetName `
            --subnet private-endpoints --private-connection-resource-id $ResourceId --group-id $GroupId `
            --connection-name $GroupId --output none | Out-Null
        Write-Host "  [created] $Name"
    }
    $groups = Invoke-Az network private-endpoint dns-zone-group list -g $resourceGroup --endpoint-name $Name `
        --query "[?name=='default'] | length(@)" --output tsv
    if ($groups -eq "0") {
        Invoke-Az network private-endpoint dns-zone-group create -g $resourceGroup --endpoint-name $Name -n default `
            --private-dns-zone $Zone --zone-name $GroupId --output none | Out-Null
    }
}

function Grant-Role([string]$PrincipalId, [string]$RoleId, [string]$RoleName, [string]$Scope) {
    $existing = Invoke-Az role assignment list --assignee $PrincipalId --role $RoleId --scope $Scope --output json | ConvertFrom-Json
    if (@($existing).Count -gt 0) { Write-Host "  [exists]  $RoleName"; return }
    Invoke-Az role assignment create --assignee-object-id $PrincipalId --assignee-principal-type ServicePrincipal `
        --role $RoleId --scope $Scope --output none | Out-Null
    Write-Host "  [granted] $RoleName"
}

$subscription = Get-EnvValue AZURE_SUBSCRIPTION_ID
$resourceGroup = Get-EnvValue AZURE_RESOURCE_GROUP
$location = Get-EnvValue AZURE_LOCATION
$aksId = Get-EnvValue AKS_RESOURCE_ID
Invoke-Az account set --subscription $subscription | Out-Null

# Stable, globally unique names derived from the subscription and resource group.
$hash = [Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes("$subscription/$resourceGroup"))
$token = -join ($hash[0..3] | ForEach-Object { $_.ToString("x2") })
$functionName = "func-mcp-$token"
$storageName = "stmcp$token"

Write-Host "Cluster network"
$aks = Invoke-Az aks show -g $aksId.Split("/")[4] -n $aksId.Split("/")[-1] --output json | ConvertFrom-Json
$aksVnet = Invoke-Az network vnet list -g $aks.nodeResourceGroup --output json | ConvertFrom-Json | Select-Object -First 1
if (-not $aksVnet) { throw "No virtual network in $($aks.nodeResourceGroup). This script expects an AKS-managed network." }
Write-Host "  $($aksVnet.name) $($aksVnet.addressSpace.addressPrefixes -join ', ') (node resource group)"

Write-Host "Tools network"
if (Test-Az network vnet show -g $resourceGroup -n $VnetName) {
    Write-Host "  [exists]  $VnetName"
} else {
    Invoke-Az network vnet create -g $resourceGroup -n $VnetName -l $location --address-prefixes $AddressPrefix `
        --subnet-name private-endpoints --subnet-prefixes $EndpointSubnetPrefix --output none | Out-Null
    Write-Host "  [created] $VnetName $AddressPrefix"
}
if (-not (Test-Az network vnet subnet show -g $resourceGroup --vnet-name $VnetName -n function-integration)) {
    Invoke-Az network vnet subnet create -g $resourceGroup --vnet-name $VnetName -n function-integration `
        --address-prefixes $IntegrationSubnetPrefix --delegations Microsoft.App/environments --output none | Out-Null
    Write-Host "  [created] subnet function-integration $IntegrationSubnetPrefix"
}
$toolsVnetId = Invoke-Az network vnet show -g $resourceGroup -n $VnetName --query id --output tsv
foreach ($peering in @(
        @{ Group = $resourceGroup; Vnet = $VnetName; Name = "tools-to-aks"; Remote = $aksVnet.id },
        @{ Group = $aks.nodeResourceGroup; Vnet = $aksVnet.name; Name = "aks-to-tools"; Remote = $toolsVnetId })) {
    if (Test-Az network vnet peering show -g $peering.Group --vnet-name $peering.Vnet -n $peering.Name) {
        Write-Host "  [exists]  peering $($peering.Name)"
    } else {
        Invoke-Az network vnet peering create -g $peering.Group --vnet-name $peering.Vnet -n $peering.Name `
            --remote-vnet $peering.Remote --allow-vnet-access --output none | Out-Null
        Write-Host "  [created] peering $($peering.Name)"
    }
}

Write-Host "Private DNS"
Add-DnsZone $sitesZone @{ tools = $toolsVnetId; aks = $aksVnet.id }
foreach ($service in "blob", "queue", "table") {
    Add-DnsZone "privatelink.$service.core.windows.net" @{ tools = $toolsVnetId }
}

Write-Host "Storage (private, identity access only)"
if (Test-Az storage account show -g $resourceGroup -n $storageName) {
    Write-Host "  [exists]  $storageName"
} else {
    Invoke-Az storage account create -g $resourceGroup -n $storageName -l $location --sku Standard_LRS `
        --min-tls-version TLS1_2 --allow-blob-public-access false --allow-shared-key-access false `
        --public-network-access Disabled --output none | Out-Null
    Write-Host "  [created] $storageName"
}
$storageId = Invoke-Az storage account show -g $resourceGroup -n $storageName --query id --output tsv
foreach ($service in "blob", "queue", "table") {
    Add-PrivateEndpoint "pe-$storageName-$service" $storageId $service "privatelink.$service.core.windows.net"
}

Write-Host "Function app"
if (Test-Az functionapp show -g $resourceGroup -n $functionName) {
    Write-Host "  [exists]  $functionName"
} else {
    Invoke-Az functionapp create -g $resourceGroup -n $functionName --storage-account $storageName `
        --flexconsumption-location $location --runtime python --runtime-version 3.13 --instance-memory 512 `
        --deployment-storage-auth-type SystemAssignedIdentity --vnet $VnetName --subnet function-integration `
        --disable-app-insights --tags azd-service-name=private-mcp --output none | Out-Null
    Write-Host "  [created] $functionName (Flex Consumption, Python 3.13, VNet-integrated)"
}
$function = Invoke-Az functionapp show -g $resourceGroup -n $functionName --output json | ConvertFrom-Json
# For Flex Consumption apps, 'functionapp show' doesn't return the host name at the top level.
$hostName = Invoke-Az resource show --ids $function.id --query properties.defaultHostName --output tsv
$principalId = $function.identity.principalId
if (-not $principalId) {
    $principalId = Invoke-Az functionapp identity assign -g $resourceGroup -n $functionName --query principalId --output tsv
}
Grant-Role $principalId "b7e6dc6d-f1e8-4753-8033-0f276bb0955b" "Storage Blob Data Owner (function identity)" $storageId
Grant-Role $principalId "974c5e8b-45b9-4653-ba55-5f855dd0fb88" "Storage Queue Data Contributor (function identity)" $storageId
Grant-Role $principalId "0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3" "Storage Table Data Contributor (function identity)" $storageId

# Identity-based host storage instead of a connection string (shared keys are off). The remote build installs
# requirements.txt into .python_packages; the custom handler's plain `python` doesn't add it to the path.
$settings = Invoke-Az functionapp config appsettings list -g $resourceGroup -n $functionName --output json | ConvertFrom-Json
if ($settings.name -contains "AzureWebJobsStorage") {
    Invoke-Az functionapp config appsettings delete -g $resourceGroup -n $functionName --setting-names AzureWebJobsStorage `
        --output none | Out-Null
}
Invoke-Az functionapp config appsettings set -g $resourceGroup -n $functionName --settings `
    "AzureWebJobsStorage__accountName=$storageName" "PYTHONPATH=/home/site/wwwroot/.python_packages/lib/site-packages" `
    --output none | Out-Null

Write-Host "Private endpoint for the function"
Add-PrivateEndpoint "pe-$functionName" $function.id "sites" $sitesZone
$nicId = Invoke-Az network private-endpoint show -g $resourceGroup -n "pe-$functionName" --query "networkInterfaces[0].id" --output tsv
$privateIp = Invoke-Az network nic show --ids $nicId --query "ipConfigurations[0].privateIPAddress" --output tsv
Write-Host "  $hostName -> $privateIp (inside the peered networks)"

Write-Host "Access restrictions"
# Adding a private endpoint turns public network access off, which also blocks the SCM site that azd deploys
# through. Turn it back on and filter instead: the app denies everything, the SCM site allows deployments.
Invoke-Az functionapp config access-restriction set -g $resourceGroup -n $functionName --default-action Deny `
    --scm-default-action Allow --use-same-restrictions-for-scm-site false --output none | Out-Null
Invoke-Az resource update --ids $function.id --set properties.publicNetworkAccess=Enabled --output none | Out-Null
Write-Host "  public site: deny all; deployment (SCM) site: allow"

$serverUrl = "https://$hostName/mcp"
Set-EnvValue MCP_FUNCTION_NAME $functionName
Set-EnvValue MCP_TOOL_HOST $hostName
Set-EnvValue MCP_SERVER_URL $serverUrl

if (-not $SkipCodeDeploy) {
    Write-Host "Deploying tools/private-mcp"
    Push-Location $projectDir
    try {
        azd deploy private-mcp --no-prompt @envArgs
        if ($LASTEXITCODE -ne 0) { throw "azd deploy private-mcp failed." }
    } finally {
        Pop-Location
    }
}

Write-Host "Checking that the tool isn't reachable from this machine"
$response = Invoke-WebRequest -Method Post -Uri $serverUrl -SkipHttpErrorCheck -TimeoutSec 30 `
    -Headers @{ Accept = "application/json, text/event-stream" } -ContentType "application/json" -Body "{}"
Write-Host ("  HTTP {0} from the public endpoint (expected 403 Ip Forbidden)" -f $response.StatusCode)

Write-Host ""
Write-Host "MCP server: $serverUrl (private endpoint $privateIp)"
Write-Host "Next: ./scripts/set-egress-policy.ps1; ./scripts/deploy.ps1; ./scripts/grant-agent-roles.ps1; ./scripts/run-mcp-test.ps1"
