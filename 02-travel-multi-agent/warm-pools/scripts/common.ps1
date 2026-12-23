# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

# Shared helpers for the warm-pool scripts. Dot-source this file.

$script:ApiVersion = "v1"
$script:DemoAgents = @("travel-concierge", "travel-city-guide", "travel-itinerary-planner", "travel-budget-advisor")

function Resolve-ProjectEndpoint([string]$ProjectEndpoint) {
    if ($ProjectEndpoint) { return $ProjectEndpoint.TrimEnd("/") }
    if ($env:FOUNDRY_PROJECT_ENDPOINT) { return $env:FOUNDRY_PROJECT_ENDPOINT.TrimEnd("/") }
    $demoDir = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
    $env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
    $value = azd env get-value FOUNDRY_PROJECT_ENDPOINT --cwd $demoDir 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) {
        throw "No project endpoint. Pass -ProjectEndpoint, set FOUNDRY_PROJECT_ENDPOINT, or run init-demo-env first."
    }
    return $value.TrimEnd("/")
}

function Get-FoundryHeaders {
    $token = az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
    if ($LASTEXITCODE -ne 0 -or -not $token) { throw "Couldn't get a Foundry token. Run 'az login'." }
    return @{ Authorization = "Bearer $token" }
}

function Get-PoolSize([string]$Endpoint, [hashtable]$Headers, [string]$Agent) {
    $agentObj = Invoke-RestMethod "$Endpoint/agents/$Agent`?api-version=$ApiVersion" -Headers $Headers
    $pool = $agentObj.agent_endpoint.standby_pool
    if ($null -eq $pool -or $null -eq $pool.size) { return 0 }
    return [int]$pool.size
}

function Set-PoolSize([string]$Endpoint, [hashtable]$Headers, [string]$Agent, [int]$Size) {
    $body = @{ agent_endpoint = @{ standby_pool = @{ size = $Size } } } | ConvertTo-Json -Depth 5 -Compress
    $null = Invoke-RestMethod -Method Patch "$Endpoint/agents/$Agent`?api-version=$ApiVersion" -Headers $Headers `
        -ContentType "application/merge-patch+json" -Body $body
}

function Get-ActiveSessions([string]$Endpoint, [hashtable]$Headers, [string]$Agent) {
    $sessions = Invoke-RestMethod "$Endpoint/agents/$Agent/endpoint/sessions?api-version=$ApiVersion" -Headers $Headers
    return @($sessions.data | Where-Object { $_.status -eq "active" })
}

function Remove-Session([string]$Endpoint, [hashtable]$Headers, [string]$Agent, [string]$SessionId) {
    $null = Invoke-RestMethod -Method Delete "$Endpoint/agents/$Agent/endpoint/sessions/$SessionId`?api-version=$ApiVersion" -Headers $Headers
}

# Returns one object per sandbox pod: agent, session, phase and whether it was created as a standby (warm-pool) pod.
# A claimed standby pod keeps its wp- annotation, so use Get-AgentPodSummary to tell standby from in-use pods.
function Get-SandboxPods([string]$KubeContext) {
    $ctx = if ($KubeContext) { @("--context", $KubeContext) } else { @() }
    $json = kubectl @ctx get pods -A -l app.kubernetes.io/component=sandbox -o json 2>$null
    if ($LASTEXITCODE -ne 0) { throw "kubectl couldn't list sandbox pods. Check the context and that the cluster is running." }
    foreach ($pod in (($json | Out-String) | ConvertFrom-Json).items) {
        $raw = $pod.metadata.annotations.'agents.ai.azure.com/labels'
        $labels = if ($raw) { $raw | ConvertFrom-Json } else { $null }
        [pscustomobject]@{
            Agent   = $labels.agent_name
            Version = $labels.agent_version
            Session = $labels.session_id
            Standby = [bool]($labels.session_id -like "wp-*")
            Phase   = $pod.status.phase
            Pod     = $pod.metadata.name
            Created = $pod.metadata.creationTimestamp
        }
    }
}

# Pods of one agent split into in-use (one per active Foundry session) and unclaimed standby pods.
# Foundry doesn't relabel a standby pod when a request claims it, so the wp- prefix alone overcounts standby.
function Get-AgentPodSummary([string]$Endpoint, [hashtable]$Headers, [string]$Agent, $Pods) {
    $mine = @($Pods | Where-Object Agent -eq $Agent)
    $active = @(Get-ActiveSessions $Endpoint $Headers $Agent).Count
    $sessionPods = [math]::Min($active, $mine.Count)
    [pscustomobject]@{
        Agent       = $Agent
        StandbyPods = $mine.Count - $sessionPods
        SessionPods = $sessionPods
        RunningPods = @($mine | Where-Object Phase -eq "Running").Count
        TotalPods   = $mine.Count
    }
}
