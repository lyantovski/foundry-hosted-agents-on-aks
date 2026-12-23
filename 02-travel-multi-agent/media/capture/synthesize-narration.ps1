# Copyright (c) Microsoft Corporation.
# Licensed under the MIT License.

<#
.SYNOPSIS
Synthesizes walkthrough narration into one WAV file per step.

.DESCRIPTION
Reads a narration file (an array of { id, speech } entries) and writes
<OutDir>/<id>.wav plus <OutDir>/durations.json, which the recorder uses to
hold each caption for the length of its narration. Entries with empty speech
are skipped.

Engines:
- azure (default): Azure AI Speech neural voices, including the natural
  "Dragon HD" voices. Uses your Azure CLI sign-in (Entra ID) against the
  Foundry account's endpoint; you need the Cognitive Services Speech User
  role on that account.
- windows: the offline Windows speech engine. No Azure access needed.
#>
[CmdletBinding()]
param(
    [string]$Narration = (Join-Path $PSScriptRoot "narration.json"),
    [string]$OutDir = (Join-Path $PSScriptRoot ".narration"),
    [ValidateSet("azure", "windows")]
    [string]$Engine = "azure",
    [string]$Voice,
    [string]$SpeechEndpoint,
    [string[]]$Only
)

$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force $OutDir | Out-Null
$entries = Get-Content $Narration -Raw | ConvertFrom-Json
if ($Only) { $entries = $entries | Where-Object { $Only -contains $_.id } }
$entries = $entries | Where-Object { $_.speech }

function Get-WavDurationMs([string]$Path) {
    $bytes = [IO.File]::ReadAllBytes($Path)
    $byteRate = [BitConverter]::ToUInt32($bytes, 28)
    $offset = 12
    while ($offset -lt $bytes.Length - 8) {
        $id = [Text.Encoding]::ASCII.GetString($bytes, $offset, 4)
        $size = [BitConverter]::ToUInt32($bytes, $offset + 4)
        if ($id -eq "data") { return [int]($size / $byteRate * 1000) }
        $offset += 8 + $size
    }
    throw "No audio data in $Path"
}

$durationsFile = Join-Path $OutDir "durations.json"
$durations = [ordered]@{}
if (Test-Path $durationsFile) {
    (Get-Content $durationsFile -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $durations[$_.Name] = $_.Value }
}

if ($Engine -eq "windows") {
    Add-Type -AssemblyName System.Speech
    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    if ($Voice) { $synth.SelectVoice($Voice) }
    $format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(24000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
    foreach ($entry in $entries) {
        $file = Join-Path $OutDir "$($entry.id).wav"
        $synth.SetOutputToWaveFile($file, $format)
        $synth.Speak($entry.speech)
        $synth.SetOutputToNull()
        $durations[$entry.id] = Get-WavDurationMs $file
        Write-Host ("  {0,-18} {1,6} ms" -f $entry.id, $durations[$entry.id])
    }
    $synth.Dispose()
} else {
    if (-not $Voice) { $Voice = "en-US-Andrew:DragonHDLatestNeural" }
    if (-not $SpeechEndpoint) {
        $account = azd env get-value AZURE_AI_ACCOUNT_NAME --cwd (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)) 2>$null
        if (-not $account) { throw "Pass -SpeechEndpoint, for example https://<account>.cognitiveservices.azure.com" }
        $SpeechEndpoint = "https://$account.cognitiveservices.azure.com"
    }
    $token = az account get-access-token --resource https://cognitiveservices.azure.com --query accessToken -o tsv
    if (-not $token) { throw "Couldn't get an Azure access token. Run 'az login'." }
    $uri = "$($SpeechEndpoint.TrimEnd('/'))/tts/cognitiveservices/v1"
    $headers = @{
        Authorization = "Bearer $token"
        "X-Microsoft-OutputFormat" = "riff-24khz-16bit-mono-pcm"
        "User-Agent" = "travel-demo-media"
    }
    foreach ($entry in $entries) {
        $text = [Security.SecurityElement]::Escape($entry.speech)
        $ssml = "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='en-US'><voice name='$Voice'>$text</voice></speak>"
        $file = Join-Path $OutDir "$($entry.id).wav"
        Invoke-WebRequest -Method Post -Uri $uri -Headers $headers -ContentType "application/ssml+xml" `
            -Body ([Text.Encoding]::UTF8.GetBytes($ssml)) -OutFile $file -UseBasicParsing | Out-Null
        $durations[$entry.id] = Get-WavDurationMs $file
        Write-Host ("  {0,-18} {1,6} ms" -f $entry.id, $durations[$entry.id])
    }
}
$durations | ConvertTo-Json | Set-Content $durationsFile -Encoding utf8
