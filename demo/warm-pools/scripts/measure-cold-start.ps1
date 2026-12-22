#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Measures session start latency for one agent: cold, then from the warm pool.

.DESCRIPTION
1. Sets the agent's pool to 0, deletes its sessions and waits until it has no sandbox pods.
2. Sends a request (cold start) and records the latency headers.
3. Sets the pool to 1, waits for a Running standby pod, sends the same request (pooled start).
4. Restores the original pool size and deletes the probe sessions.
Samples are printed and saved as JSON under ../results.

Each probe creates a new session, and the agent's existing sessions are
deleted, so don't run this while someone is using the agent. A failed probe
(for example session_creation_failed when the sandbox node is full) is
recorded as a sample with status "error" and the run continues.

For an orchestrator, pass the agents it calls in -CleanupAgents: their active
sessions are deleted after each probe so pods don't pile up on the node.

.EXAMPLE
./measure-cold-start.ps1 -Agent travel-city-guide -Rounds 3
./measure-cold-start.ps1 -Agent travel-concierge -Prompt "Plan a 1-day LA trip. Keep it short." `
    -CleanupAgents travel-city-guide,travel-itinerary-planner,travel-budget-advisor
#>
[CmdletBinding()]
param(
    [string]$Agent = "travel-city-guide",
    [string]$Prompt = "Name one landmark in Los Angeles in five words.",
    [ValidateRange(1, 10)]
    [int]$Rounds = 1,
    [string[]]$CleanupAgents = @(),
    [string]$Label,
    [string]$ProjectEndpoint,
    [string]$KubeContext,
    [int]$TimeoutSeconds = 300,
    # A standby pod can be Running before Foundry marks it claimable; wait this long after Running.
    [int]$SettleSeconds = 15
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")

$endpoint = Resolve-ProjectEndpoint $ProjectEndpoint
$headers = Get-FoundryHeaders
$originalSize = Get-PoolSize $endpoint $headers $Agent

function Wait-For([scriptblock]$Condition, [string]$What) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while (-not (& $Condition)) {
        if ((Get-Date) -gt $deadline) { throw "Timed out waiting for $What." }
        Start-Sleep -Seconds 5
    }
}

function Clear-AgentSessions {
    foreach ($s in Get-ActiveSessions $endpoint $headers $Agent) { Remove-Session $endpoint $headers $Agent $s.agent_session_id }
}

function Get-HeaderInt($Headers, [string]$Name) {
    $v = "$($Headers[$Name])"
    if ($v) { return [int]$v }
    return $null
}

function Invoke-Probe([string]$Mode) {
    $body = @{ input = $Prompt } | ConvertTo-Json
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $sample = [ordered]@{
        mode = $Mode; agent = $Agent; total_s = $null; session_start_type = ""; infra_setup_ms = $null
        container_readiness_ms = $null; container_response_ms = $null; status = ""; error = $null; session_id = ""
    }
    try {
        $r = Invoke-WebRequest -Method Post "$endpoint/agents/$Agent/endpoint/protocols/openai/responses?api-version=$ApiVersion" `
            -Headers $headers -ContentType "application/json" -Body $body -UseBasicParsing -TimeoutSec 600
        $h = $r.Headers
        $sample.session_start_type = "$($h['x-ms-debug-latency-session-start-type'])"
        $sample.infra_setup_ms = Get-HeaderInt $h 'x-ms-debug-latency-infra-setup-ms'
        $sample.container_readiness_ms = Get-HeaderInt $h 'x-ms-debug-latency-container-readiness-ms'
        $sample.container_response_ms = Get-HeaderInt $h 'x-ms-debug-latency-container-response-ms'
        $sample.status = ($r.Content | ConvertFrom-Json).status
        $sample.session_id = "$($h['x-agent-session-id'])"
    }
    catch {
        $sample.status = "error"
        $code = try { ($_.ErrorDetails.Message | ConvertFrom-Json).error.code } catch { $null }
        $sample.error = if ($code) { $code } else { $_.Exception.Message }
        Write-Warning "$Mode probe failed: $($sample.error)"
    }
    $sample.total_s = [math]::Round($sw.Elapsed.TotalSeconds, 1)
    return [pscustomobject]$sample
}

function Complete-Probe($Sample) {
    if ($Sample.session_id) { Remove-Session $endpoint $headers $Agent $Sample.session_id }
    foreach ($other in $CleanupAgents) {
        foreach ($s in Get-ActiveSessions $endpoint $headers $other) { Remove-Session $endpoint $headers $other $s.agent_session_id }
    }
}

$samples = @()
try {
    for ($round = 1; $round -le $Rounds; $round++) {
        Write-Host "Round $round/$Rounds - cold: pool 0, waiting for $Agent pods to drain..."
        Set-PoolSize $endpoint $headers $Agent 0
        Clear-AgentSessions
        Wait-For { @(Get-SandboxPods $KubeContext | Where-Object Agent -eq $Agent).Count -eq 0 } "$Agent pods to drain"
        $cold = Invoke-Probe "cold"
        $samples += $cold
        Complete-Probe $cold

        Write-Host "Round $round/$Rounds - pooled: pool 1, waiting for a standby pod..."
        Set-PoolSize $endpoint $headers $Agent 1
        Wait-For { @(Get-SandboxPods $KubeContext | Where-Object { $_.Agent -eq $Agent -and $_.Standby -and $_.Phase -eq "Running" }).Count -ge 1 } "a Running standby pod"
        Start-Sleep -Seconds $SettleSeconds
        $pooled = Invoke-Probe "pooled"
        $samples += $pooled
        Complete-Probe $pooled
    }
}
finally {
    Set-PoolSize $endpoint $headers $Agent $originalSize
    Write-Host "Restored $Agent standby_pool.size=$originalSize"

    if ($samples.Count -gt 0) {
        $samples | Format-Table mode, total_s, session_start_type, infra_setup_ms, container_readiness_ms, container_response_ms, status, error -AutoSize

        $resultsDir = Join-Path (Split-Path -Parent $PSScriptRoot) "results"
        New-Item -ItemType Directory -Force -Path $resultsDir | Out-Null
        $suffix = if ($Label) { "$Agent-$Label" } else { $Agent }
        $file = Join-Path $resultsDir ("{0}-{1}.json" -f (Get-Date -Format "yyyyMMdd-HHmmss"), $suffix)
        [pscustomobject]@{
            measured_at    = (Get-Date).ToString("o")
            agent          = $Agent
            label          = $Label
            prompt         = $Prompt
            cleanup_agents = $CleanupAgents
            samples        = @($samples | Select-Object * -ExcludeProperty session_id)
        } | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 $file
        Write-Host "Saved $file"
    }
}
