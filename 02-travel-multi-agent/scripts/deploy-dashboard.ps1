# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Builds the demo dashboard image and runs it as a pod in the BYO AKS cluster.

.DESCRIPTION
1. Creates the user-assigned managed identity id-travel-demo-dashboard with a
   federated credential for the travel-demo/travel-demo-dashboard service
   account (AKS workload identity).
2. Grants it Foundry User on the Foundry project, to list agents and
   sessions and invoke agents, and Reader on the AKS cluster resource.
3. Builds the image in Azure Container Registry with 'az acr build'.
4. Applies 02-travel-multi-agent/k8s/dashboard.yaml. The Service is ClusterIP only.

Run after init-demo-env. Requires az, kubectl and permission to create
identities and role assignments in the resource group.
#>
[CmdletBinding()]
param(
    [string]$Environment,
    [string]$IdentityName = "id-travel-demo-dashboard",
    [string]$KubeContext,
    [string]$ImageTag = (Get-Date -Format "yyyyMMddHHmmss")
)

$ErrorActionPreference = "Stop"
$demoDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }
$namespace = "travel-demo"
$serviceAccount = "travel-demo-dashboard"

function Get-DemoValue([string]$Name) {
    $value = azd env get-value $Name --cwd $demoDir @envArgs 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) { throw "The demo azd environment has no $Name. Run init-demo-env first." }
    return $value
}

function Invoke-Az {
    $output = az @args
    if ($LASTEXITCODE -ne 0) { throw "az $($args -join ' ') failed." }
    return $output
}

function Grant-Role([string]$PrincipalId, [string]$RoleId, [string]$RoleName, [string]$Scope) {
    $existing = Invoke-Az role assignment list --assignee $PrincipalId --role $RoleId --scope $Scope --output json | ConvertFrom-Json
    if (@($existing).Count -gt 0) { Write-Host "  [exists]  $RoleName"; return }
    Invoke-Az role assignment create --assignee-object-id $PrincipalId --assignee-principal-type ServicePrincipal `
        --role $RoleId --scope $Scope --output none | Out-Null
    Write-Host "  [granted] $RoleName"
}

$subscription = Get-DemoValue AZURE_SUBSCRIPTION_ID
$tenant = Get-DemoValue AZURE_TENANT_ID
$resourceGroup = Get-DemoValue AZURE_RESOURCE_GROUP
$location = Get-DemoValue AZURE_LOCATION
$projectId = Get-DemoValue AZURE_AI_PROJECT_ID
$aksId = Get-DemoValue AKS_RESOURCE_ID
$registryId = Get-DemoValue AZURE_CONTAINER_REGISTRY_RESOURCE_ID
$registryEndpoint = Get-DemoValue AZURE_CONTAINER_REGISTRY_ENDPOINT
$aksName = $aksId.Split("/")[-1]
$aksGroup = $aksId.Split("/")[4]
$registryName = $registryId.Split("/")[-1]
if (-not $KubeContext) { $KubeContext = $aksName }

Write-Host "Workload identity"
$identity = Invoke-Az identity create --subscription $subscription --resource-group $resourceGroup `
    --name $IdentityName --location $location --output json | ConvertFrom-Json
$issuer = Invoke-Az aks show --subscription $subscription --resource-group $aksGroup --name $aksName `
    --query oidcIssuerProfile.issuerUrl --output tsv
$subject = "system:serviceaccount:${namespace}:${serviceAccount}"
$credentials = Invoke-Az identity federated-credential list --subscription $subscription --resource-group $resourceGroup `
    --identity-name $IdentityName --output json | ConvertFrom-Json
if (-not ($credentials | Where-Object { $_.issuer -eq $issuer -and $_.subject -eq $subject })) {
    Invoke-Az identity federated-credential create --subscription $subscription --resource-group $resourceGroup `
        --identity-name $IdentityName --name "aks-$namespace-dashboard" --issuer $issuer --subject $subject `
        --audiences api://AzureADTokenExchange --output none | Out-Null
    Write-Host "  [created] federated credential for $subject"
} else {
    Write-Host "  [exists]  federated credential for $subject"
}

Write-Host "Role assignments for $IdentityName"
Grant-Role $identity.principalId "53ca6127-db72-4b80-b1b0-d745d6d5456d" "Foundry User (project)" $projectId
Grant-Role $identity.principalId "acdd72a7-3385-48ef-bd42-f606fba81ae7" "Reader (AKS cluster)" $aksId

Write-Host "Building image in $registryName"
$image = "$registryEndpoint/travel-demo-dashboard:$ImageTag"
Invoke-Az acr build --subscription $subscription --registry $registryName --image "travel-demo-dashboard:$ImageTag" `
    --file (Join-Path $demoDir "dashboard/Dockerfile") (Join-Path $demoDir "dashboard") --no-logs --output none | Out-Null
Write-Host "  [built]   $image"

Write-Host "Deploying to $aksName"
$replacements = [ordered]@{
    "__CLIENT_ID__" = $identity.clientId
    "__TENANT_ID__" = $tenant
    "__IMAGE__" = $image
    "__FOUNDRY_PROJECT_ENDPOINT__" = (Get-DemoValue FOUNDRY_PROJECT_ENDPOINT)
    "__AZURE_SUBSCRIPTION_ID__" = $subscription
    "__AZURE_RESOURCE_GROUP__" = $resourceGroup
    "__AZURE_AI_ACCOUNT_NAME__" = (Get-DemoValue AZURE_AI_ACCOUNT_NAME)
    "__AZURE_AI_PROJECT_NAME__" = (Get-DemoValue AZURE_AI_PROJECT_NAME)
    "__AZURE_LOCATION__" = $location
    "__AKS_RESOURCE_ID__" = $aksId
}
$manifest = Get-Content (Join-Path $demoDir "k8s/dashboard.yaml") -Raw
foreach ($entry in $replacements.GetEnumerator()) { $manifest = $manifest.Replace($entry.Key, $entry.Value) }
$manifest | kubectl --context $KubeContext apply -f -
if ($LASTEXITCODE -ne 0) {
    throw "kubectl apply failed. Run 'az aks get-credentials -g $aksGroup -n $aksName' and retry."
}
kubectl --context $KubeContext -n $namespace rollout status deployment/travel-demo-dashboard --timeout=180s
if ($LASTEXITCODE -ne 0) { throw "The dashboard didn't become ready. Check: kubectl -n $namespace describe pod" }

Write-Host ""
Write-Host "Dashboard is running. Open it with:"
Write-Host "  kubectl --context $KubeContext -n $namespace port-forward svc/travel-demo-dashboard 8080:80"
Write-Host "  then browse to http://localhost:8080"
Write-Host "New role assignments can take a few minutes to apply; the dashboard shows an error banner until then."
