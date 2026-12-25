#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Builds the private MCP tool dashboard image and runs it as a pod in the AKS
cluster, in its own namespace (private-mcp).

.DESCRIPTION
1. Creates the user-assigned managed identity id-mcp-dashboard with a
   federated credential for the private-mcp/mcp-dashboard service account
   (AKS workload identity).
2. Grants it what the dashboard does, and nothing more:
   - Foundry User on the Foundry project: read the agent, create agent
     versions, invoke the agent, list and delete sessions.
   - Cognitive Services Contributor on the RAI policy resource only (not the
     whole account): change the egress allow-list's rules and mode.
   - Reader on the AKS cluster and on Application Insights (decisions).
   Pod listing uses a read-only ClusterRole in k8s/dashboard.yaml.
3. Builds the image in Azure Container Registry with 'az acr build'.
4. Applies k8s/dashboard.yaml. The Service is ClusterIP only.

Run after init-env, provision-private-tool, set-egress-policy and deploy. Requires az, kubectl and
permission to create identities and role assignments in the resource group.
#>
[CmdletBinding()]
param(
    [string]$Environment,
    [string]$IdentityName = "id-mcp-dashboard",
    [string]$KubeContext,
    [string]$ImageTag = (Get-Date -Format "yyyyMMddHHmmss")
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }
$namespace = "private-mcp"
$serviceAccount = "mcp-dashboard"

function Get-EnvValue([string]$Name) {
    $value = azd env get-value $Name --cwd $projectDir @envArgs 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) {
        throw "The private-mcp azd environment has no $Name. Run init-env.ps1, provision-private-tool.ps1 and set-egress-policy.ps1 first."
    }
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

$subscription = Get-EnvValue AZURE_SUBSCRIPTION_ID
$tenant = Get-EnvValue AZURE_TENANT_ID
$resourceGroup = Get-EnvValue AZURE_RESOURCE_GROUP
$location = Get-EnvValue AZURE_LOCATION
$projectId = Get-EnvValue AZURE_AI_PROJECT_ID
$aksId = Get-EnvValue AKS_RESOURCE_ID
$policyId = Get-EnvValue MCP_RAI_POLICY_ID
$appInsightsId = Get-EnvValue APPLICATIONINSIGHTS_RESOURCE_ID
$registryId = Get-EnvValue AZURE_CONTAINER_REGISTRY_RESOURCE_ID
$registryEndpoint = Get-EnvValue AZURE_CONTAINER_REGISTRY_ENDPOINT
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
Grant-Role $identity.principalId "25fbc0a9-bd7c-42a3-aa1a-3b75d497ee68" "Cognitive Services Contributor (RAI policy only)" $policyId
Grant-Role $identity.principalId "acdd72a7-3385-48ef-bd42-f606fba81ae7" "Reader (AKS cluster)" $aksId
Grant-Role $identity.principalId "acdd72a7-3385-48ef-bd42-f606fba81ae7" "Reader (Application Insights)" $appInsightsId

Write-Host "Building image in $registryName"
$image = "$registryEndpoint/mcp-dashboard:$ImageTag"
Invoke-Az acr build --subscription $subscription --registry $registryName --image "mcp-dashboard:$ImageTag" `
    --file (Join-Path $projectDir "dashboard/Dockerfile") (Join-Path $projectDir "dashboard") --no-logs --output none | Out-Null
Write-Host "  [built]   $image"

Write-Host "Deploying to $aksName"
$replacements = [ordered]@{
    "__CLIENT_ID__" = $identity.clientId
    "__TENANT_ID__" = $tenant
    "__IMAGE__" = $image
    "__FOUNDRY_PROJECT_ENDPOINT__" = (Get-EnvValue FOUNDRY_PROJECT_ENDPOINT)
    "__MCP_RAI_POLICY_ID__" = $policyId
    "__MCP_TOOL_HOST__" = (Get-EnvValue MCP_TOOL_HOST)
    "__APPLICATIONINSIGHTS_RESOURCE_ID__" = $appInsightsId
    "__AKS_RESOURCE_ID__" = $aksId
}
$manifest = Get-Content (Join-Path $projectDir "k8s/dashboard.yaml") -Raw
foreach ($entry in $replacements.GetEnumerator()) { $manifest = $manifest.Replace($entry.Key, $entry.Value) }
$manifest | kubectl --context $KubeContext apply -f -
if ($LASTEXITCODE -ne 0) {
    throw "kubectl apply failed. Run 'az aks get-credentials -g $aksGroup -n $aksName' and retry."
}
kubectl --context $KubeContext -n $namespace rollout status deployment/mcp-dashboard --timeout=180s
if ($LASTEXITCODE -ne 0) { throw "The dashboard didn't become ready. Check: kubectl -n $namespace describe pod" }

Write-Host ""
Write-Host "Dashboard is running in namespace $namespace. Open it with:"
Write-Host "  kubectl --context $KubeContext -n $namespace port-forward svc/mcp-dashboard 8092:80"
Write-Host "  then browse to http://localhost:8092"
Write-Host "New role assignments can take a few minutes to apply; until then the dashboard shows HTTP 403 errors."
