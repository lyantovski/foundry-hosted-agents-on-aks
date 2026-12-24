#!/usr/bin/env pwsh
# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Starts the agent governance dashboard on http://localhost:8090.

.DESCRIPTION
The dashboard runs locally with your Azure CLI sign-in (no extra packages:
Python standard library only). It reads the agent-governance azd environment,
manages the governed-ops agent's guardrails (by updating the RAI policy and
creating agent versions), runs the scenarios and shows the decisions.
Prerequisites: az login, kubectl context for the cluster, Python 3.10+.
#>
[CmdletBinding()]
param(
    [int]$Port = 8090,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python -ErrorAction SilentlyContinue) ?? (Get-Command python3 -ErrorAction SilentlyContinue)
if (-not $python) { throw "Python 3.10 or later is required." }
if (-not $NoBrowser) {
    Start-Job -ScriptBlock { param($p) Start-Sleep 2; Start-Process "http://localhost:$p" } -ArgumentList $Port | Out-Null
}
& $python.Source (Join-Path $projectDir "dashboard/server.py") --port $Port --project-dir $projectDir
