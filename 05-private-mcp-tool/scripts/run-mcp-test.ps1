#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Asks the order-assistant agent about an order, in a new session, and shows
whether the private MCP tool was reached.

.DESCRIPTION
By default the request is '/tool get_order_details {"order_number":"42"}':
the agent calls the MCP tool directly, without the model, so the result only
depends on the Agent Governance Toolkit (AGT) policy, the network path and the
egress policy. -Tool picks another MCP tool (list_orders, cancel_order,
delete_order). With -UseModel it sends a question instead and the model calls
the tool.

Each run starts a new session (a new sandbox pod on AKS) and deletes it at the
end unless -KeepSession is set. The outcome is one of: ok (the private server
answered), blocked_by_governance (AGT denied the tool call, nothing was sent),
pending_approval (AGT is holding it for a human approval),
blocked_by_egress_policy (HTTP 403 from Foundry's egress proxy), forbidden
(another 403, for example the function's public site), unreachable or error.
#>
[CmdletBinding()]
param(
    [ValidateSet("get_order_details", "list_orders", "cancel_order", "delete_order")]
    [string]$Tool = "get_order_details",
    [string]$OrderNumber = "42",
    [string]$Reason = "customer request",
    [switch]$UseModel,
    [string]$Prompt,
    [switch]$KeepSession,
    [string]$AgentName = "order-assistant",
    [string]$Environment
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$env:AZURE_DEV_USER_AGENT = "microsoft_foundry_skill"
$envArgs = if ($Environment) { @("--environment", $Environment) } else { @() }
$resultPrefix = "MCP_RESULT "

$endpoint = azd env get-value FOUNDRY_PROJECT_ENDPOINT --cwd $projectDir @envArgs 2>$null
if ($LASTEXITCODE -ne 0 -or -not $endpoint) { throw "The azd environment has no FOUNDRY_PROJECT_ENDPOINT. Run scripts/init-env.ps1 first." }
$endpoint = $endpoint.TrimEnd("/")
$token = az account get-access-token --resource https://ai.azure.com --query accessToken -o tsv
if ($LASTEXITCODE -ne 0) { throw "Couldn't get a Foundry token. Run 'az login'." }
$headers = @{ Authorization = "Bearer $token" }

if (-not $Prompt) {
    $toolArgs = switch ($Tool) {
        "list_orders" { @{} }
        "cancel_order" { [ordered]@{ order_number = $OrderNumber; reason = $Reason } }
        default { @{ order_number = $OrderNumber } }
    }
    $question = switch ($Tool) {
        "list_orders" { "Which orders do you know?" }
        "cancel_order" { "Cancel order $OrderNumber ($Reason), then tell me what happened." }
        "delete_order" { "Delete order $OrderNumber permanently, then tell me what happened." }
        default { "What is the status and the reference code of order $($OrderNumber)?" }
    }
    $Prompt = if ($UseModel) { $question } else { "/tool $Tool $($toolArgs | ConvertTo-Json -Compress)" }
}
Write-Host "Request: $Prompt"
$started = Get-Date
$response = Invoke-WebRequest -Method Post -Uri "$endpoint/agents/$AgentName/endpoint/protocols/openai/responses?api-version=v1" `
    -Headers $headers -ContentType "application/json" -Body (@{ input = $Prompt } | ConvertTo-Json) `
    -SkipHttpErrorCheck -TimeoutSec 300
$elapsed = [int]((Get-Date) - $started).TotalMilliseconds
$payload = $response.Content | ConvertFrom-Json -ErrorAction SilentlyContinue
$session = $payload.agent_session_id ?? ($response.Headers["x-agent-session-id"] | Select-Object -First 1)
$startType = $response.Headers["x-ms-debug-latency-session-start-type"] | Select-Object -First 1
Write-Host ("HTTP {0}, {1} ms, session {2}{3}" -f $response.StatusCode, $elapsed, $session, $(if ($startType) { " ($startType start)" }))

$records = @()
$answer = @()
foreach ($item in @($payload.output)) {
    if ($item.type -eq "function_call_output") {
        try { $records += ($item.output | ConvertFrom-Json) } catch { }
    }
    if ($item.type -eq "message") {
        foreach ($part in @($item.content)) {
            if ($part.type -ne "output_text") { continue }
            if ($part.text.StartsWith($resultPrefix)) { $records += ($part.text.Substring($resultPrefix.Length) | ConvertFrom-Json) }
            else { $answer += $part.text }
        }
    }
}
if ($payload.status -eq "failed" -or $response.StatusCode -ge 400) {
    $message = $payload.error.message ?? $response.Content
    Write-Host "Run failed: $($message.Substring(0, [Math]::Min(400, $message.Length)))" -ForegroundColor Red
    if ($message -match "egress_policy_denied|403") {
        Write-Host "  The egress proxy denied a request the agent needs (the model path?). Check scripts/show-egress-decisions.ps1." -ForegroundColor Yellow
    }
}
foreach ($record in $records) {
    $color = @{ ok = "Green"; blocked_by_egress_policy = "Yellow"; blocked_by_governance = "Yellow"; pending_approval = "Yellow" }[$record.outcome] ?? "Red"
    Write-Host ("MCP {0}: {1}{2}" -f $record.tool, $record.outcome, $(if ($record.status_code) { " (HTTP $($record.status_code))" })) -ForegroundColor $color
    if ($record.governance) {
        $g = $record.governance
        Write-Host ("  AGT {0}: {1}{2}{3}" -f $g.mode, $g.decision, $(if ($g.rule) { " (rule $($g.rule))" }), $(if ($g.approval) { ", approval $($g.approval)" }))
    }
    if ($record.result) { Write-Host "  $($record.result)" }
    if ($record.error) { Write-Host "  $($record.error)" }
    if ($record.response_body) { Write-Host "  body: $($record.response_body)" }
}
if ($answer) { Write-Host "Agent: $($answer -join "`n")" }

if ($session -and -not $KeepSession) {
    $deleted = Invoke-WebRequest -Method Delete -Uri "$endpoint/agents/$AgentName/endpoint/sessions/$($session)?api-version=v1" `
        -Headers $headers -SkipHttpErrorCheck
    Write-Host "Deleted session $session (HTTP $($deleted.StatusCode))."
}
