#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Deletes the order-assistant agent's Foundry sessions, which removes their sandbox pods.

.DESCRIPTION
Each session runs in its own sbx-* pod in the project's sandbox namespace on
AKS. Idle sessions don't stop by themselves in this setup, so a session left
open (a portal playground chat or a run with -KeepSession) keeps its pod and a
slot on the sandbox node. Deleting the session through Foundry removes the pod;
don't delete sbx-* pods or deployments with kubectl while Foundry still has the
session.
#>
[CmdletBinding()]
param(
    [string]$AgentName = "order-assistant",
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }

$endpoint = azd env get-value FOUNDRY_PROJECT_ENDPOINT --cwd $projectDir @envArgs 2>$null
if ($LASTEXITCODE -ne 0 -or -not $endpoint) { throw "The azd environment has no FOUNDRY_PROJECT_ENDPOINT. Run scripts/init-env.ps1 first." }
$endpoint = $endpoint.TrimEnd("/")
$token = az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
if ($LASTEXITCODE -ne 0) { throw "Couldn't get a Foundry token. Run 'az login'." }
$headers = @{ Authorization = "Bearer $token" }

$list = Invoke-RestMethod "$endpoint/agents/$AgentName/endpoint/sessions?api-version=v1" -Headers $headers
$sessions = @($list.data)
if ($sessions.Count -eq 0) {
    Write-Host "$AgentName has no sessions."
    return
}
foreach ($session in $sessions) {
    $id = $session.agent_session_id ?? $session.id
    $response = Invoke-WebRequest -Method Delete -Uri "$endpoint/agents/$AgentName/endpoint/sessions/$($id)?api-version=v1" `
        -Headers $headers -SkipHttpErrorCheck
    Write-Host ("  {0} session {1} (HTTP {2})" -f ($response.StatusCode -lt 300 ? "deleted" : "FAILED to delete"), $id, $response.StatusCode)
}
Write-Host "Foundry removes the sandbox pods within a few seconds."
