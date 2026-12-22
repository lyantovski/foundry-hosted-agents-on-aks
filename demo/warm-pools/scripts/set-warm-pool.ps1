#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Shows or sets the warm-pool (standby pool) size of hosted agents.

.DESCRIPTION
Without -Size, prints each agent's current pool size and its sandbox pods.
With -Size, PATCHes agent_endpoint.standby_pool.size (0-50) on each agent.
Size 0 stops replenishing; existing standby pods are removed shortly after.
Pods that already serve a conversation (claimed sessions) are not affected by the
pool size; add -DeleteSessions to end those sessions too and reach 0 pods.
Defaults to the four demo agents.

.EXAMPLE
./set-warm-pool.ps1                       # status
./set-warm-pool.ps1 -Size 1 -Wait         # one standby session per demo agent
./set-warm-pool.ps1 -Size 1 -Agents travel-concierge
./set-warm-pool.ps1 -Size 0 -Wait         # turn the pools off (live conversations keep their pods)
./set-warm-pool.ps1 -Size 0 -DeleteSessions -Wait   # everything to 0 pods
#>
[CmdletBinding()]
param(
    [ValidateRange(0, 50)]
    [Nullable[int]]$Size,
    [string[]]$Agents,
    [string]$ProjectEndpoint,
    [string]$KubeContext,
    [switch]$Wait,
    # Also delete the agents' active sessions (ends their conversations) so in-use pods go away too.
    [switch]$DeleteSessions,
    [int]$TimeoutSeconds = 300
)

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "common.ps1")

if (-not $Agents) { $Agents = $DemoAgents }
$endpoint = Resolve-ProjectEndpoint $ProjectEndpoint
$headers = Get-FoundryHeaders

if ($null -ne $Size) {
    foreach ($agent in $Agents) {
        Set-PoolSize $endpoint $headers $agent $Size
        Write-Host "  [set] $agent standby_pool.size=$Size"
    }
}

if ($DeleteSessions) {
    foreach ($agent in $Agents) {
        foreach ($s in Get-ActiveSessions $endpoint $headers $agent) {
            Remove-Session $endpoint $headers $agent $s.agent_session_id
            Write-Host "  [deleted] $agent session $($s.agent_session_id.Substring(0, 12))…"
        }
    }
}

if ($Wait -and $null -ne $Size) {
    Write-Host "Waiting for the cluster to match (timeout ${TimeoutSeconds}s)..."
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        $pods = @(Get-SandboxPods $KubeContext)
        $done = $true
        foreach ($agent in $Agents) {
            $s = Get-AgentPodSummary $endpoint $headers $agent $pods
            if ($Size -eq 0 -and ($s.StandbyPods -gt 0 -or ($DeleteSessions -and $s.TotalPods -gt 0))) { $done = $false }
            if ($Size -gt 0 -and ($s.StandbyPods -lt $Size -or $s.RunningPods -lt $s.TotalPods)) { $done = $false }
        }
        if ($done) { break }
        Start-Sleep -Seconds 5
    } while ((Get-Date) -lt $deadline)
    if (-not $done) { Write-Warning "The pools didn't reach size $Size in ${TimeoutSeconds}s. Check node capacity." }
}

$pods = @(Get-SandboxPods $KubeContext)
$Agents | ForEach-Object {
    $s = Get-AgentPodSummary $endpoint $headers $_ $pods
    [pscustomobject]@{
        Agent       = $_
        PoolSize    = Get-PoolSize $endpoint $headers $_
        StandbyPods = $s.StandbyPods
        SessionPods = $s.SessionPods
        RunningPods = $s.RunningPods
    }
} | Format-Table -AutoSize
