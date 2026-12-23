#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Invokes the egress-probe agent and prints what each outbound request returned.

.DESCRIPTION
Sends one Responses request to the deployed egress-probe agent. Each run starts
a new session, so it always uses the latest agent version and RAI policy. The
script prints the agent's answer and the raw tool results (the evidence), then
deletes the session so its sandbox pod doesn't keep a slot on the sandbox node.
#>
[CmdletBinding()]
param(
    [string]$Prompt = "Run the egress test.",
    [string]$AgentName = "egress-probe",
    [switch]$KeepSession,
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

$agent = Invoke-RestMethod -Uri "$endpoint/agents/$($AgentName)?api-version=v1" -Headers $headers
$latest = $agent.versions.latest
Write-Host "Agent $AgentName v$($latest.version), RAI policy: $($latest.definition.rai_config.rai_policy_name ?? '<none>')"
Write-Host "Prompt: $Prompt"
Write-Host ""

$body = @{ input = $Prompt } | ConvertTo-Json
$response = Invoke-WebRequest -Method Post -Uri "$endpoint/agents/$AgentName/endpoint/protocols/openai/responses?api-version=v1" `
    -Headers $headers -ContentType "application/json" -Body $body -TimeoutSec 300 -SkipHttpErrorCheck
$payload = $response.Content | ConvertFrom-Json -ErrorAction SilentlyContinue
$sessionId = $payload.agent_session_id ?? ($response.Headers["x-agent-session-id"] | Select-Object -First 1)

try {
    if ($response.StatusCode -ge 400 -or $payload.status -eq "failed") {
        Write-Host "The agent call failed (HTTP $($response.StatusCode)):" -ForegroundColor Red
        Write-Host $response.Content
        exit 1
    }

    Write-Host "Tool results (raw evidence from the sandbox):" -ForegroundColor Cyan
    foreach ($item in $payload.output | Where-Object type -eq "function_call_output") {
        $results = $item.output | ConvertFrom-Json -ErrorAction SilentlyContinue
        if (-not $results) { Write-Host "  $($item.output)"; continue }
        foreach ($r in @($results)) {
            $detail = $r.error ?? $r.body_snippet ?? $r.headers.location ?? ""
            Write-Host ("  {0,-28} {1,-26} {2,-4} {3}" -f $r.url, $r.outcome, $r.status_code, $detail)
        }
    }

    Write-Host ""
    Write-Host "Agent answer:" -ForegroundColor Cyan
    $text = $payload.output | Where-Object type -eq "message" | ForEach-Object { $_.content } |
        Where-Object type -eq "output_text" | ForEach-Object { $_.text }
    Write-Host ($text -join "`n")
} finally {
    if ($sessionId -and -not $KeepSession) {
        Invoke-WebRequest -Method Delete -Uri "$endpoint/agents/$AgentName/endpoint/sessions/$($sessionId)?api-version=v1" `
            -Headers $headers -SkipHttpErrorCheck | Out-Null
        Write-Host ""
        Write-Host "Deleted session $sessionId."
    } elseif ($sessionId) {
        Write-Host ""
        Write-Host "Session: $sessionId"
    }
}
