<#
.SYNOPSIS
Demo Day morning checks (docs/plan.md section 10): one PASS or FAIL line per check.

.DESCRIPTION
Checks the backend, the database through the backend, the ngrok tunnel, the Vercel
site, the demo GLBs in Supabase Storage, the replay recordings, the offline GLBs in
frontend/public/demo, and that the running backend was started without --reload.

The access code is a SecureString parameter: leave it out and the script asks for it
with masked input. It is never read from a file, never printed, and only sent as the
x-access-code header of the /health/db request. The script prints no response bodies
and no command lines. The exit code is the number of failed checks (0: all passed).

.EXAMPLE
cd C:\Users\User\Desktop\Projects\truescale
powershell -ExecutionPolicy Bypass -File scripts\preflight.ps1
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, HelpMessage = "The demo access code (DEMO_ACCESS_CODE); typed input is masked")]
    [Security.SecureString]$AccessCode,
    [string]$Backend = "http://127.0.0.1:8765",
    [string]$PublicUrl = "https://quotation-labrador-scolding.ngrok-free.dev",
    [string]$SiteUrl = "https://truescale-flax.vercel.app",
    [int]$TimeoutSec = 10
)

$ErrorActionPreference = "Stop"
# Windows PowerShell 5.1 may not offer TLS 1.2 by default; Supabase, Vercel and ngrok need it.
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$Root = Split-Path -Parent $PSScriptRoot
$UrlsFile = Join-Path $Root "demo\urls.yaml"
$RecordingsDir = Join-Path $Root "demo\recordings"
$GlbDir = Join-Path $Root "frontend\public\demo"
$script:Failures = 0

function Write-Check([string]$Name, [bool]$Ok, [string]$Detail = "") {
    # One line per check, written at once, so it stays one line when the output is captured too.
    if (-not $Ok) { $script:Failures++ }
    $line = "{0}  {1}" -f $(if ($Ok) { "PASS" } else { "FAIL" }), $Name
    if ($Detail) { $line += " - $Detail" }
    Write-Host $line -ForegroundColor $(if ($Ok) { "Green" } else { "Red" })
}

function Get-ErrorText($ErrorRecord) {
    # The HTTP status when there is one, else the exception's own message (never a body or a header).
    $response = $ErrorRecord.Exception.Response
    if ($null -ne $response -and $null -ne $response.StatusCode) {
        return "HTTP {0} ({1})" -f [int]$response.StatusCode, $response.StatusCode
    }
    return $ErrorRecord.Exception.Message
}

function Invoke-Check([string]$Uri, [hashtable]$Headers = @{}, [string]$Method = "Get") {
    Invoke-WebRequest -Uri $Uri -Method $Method -Headers $Headers -UseBasicParsing -TimeoutSec $TimeoutSec -MaximumRedirection 5
}

function Read-DemoUrls([string]$Path) {
    # The entries of demo/urls.yaml: "- slug: x" lines, each followed by "url: y". Comments are skipped.
    $entries = New-Object System.Collections.ArrayList
    $current = $null
    foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
        if ($line -match '^\s*#') { continue }
        $code = $line -replace '\s+#.*$', ''
        if ($code -match '^\s*-\s*slug:\s*["'']?([^"''\s]+)') {
            $current = @{ slug = $Matches[1]; url = $null }
            [void]$entries.Add($current)
        } elseif ($null -ne $current -and $code -match '^\s+url:\s*["'']?([^"''\s]+)') {
            $current.url = $Matches[1]
        }
    }
    return ,$entries
}

function Read-Recording([string]$Slug) {
    $path = Join-Path $RecordingsDir ("{0}.json" -f $Slug)
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    try {
        return (Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json)
    } catch {
        return $null
    }
}

$port = ([Uri]$Backend).Port

# --- 1. backend /health ----------------------------------------------------------------------
try {
    $r = Invoke-Check "$Backend/health"
    $ok = ($r.Content | ConvertFrom-Json).ok -eq $true
    Write-Check "backend /health ($Backend)" $ok ($(if ($ok) { "" } else { "unexpected answer" }))
} catch {
    Write-Check "backend /health ($Backend)" $false (Get-ErrorText $_)
}

# --- 2. /health/db with the access code --------------------------------------------------------
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($AccessCode)
try {
    $headers = @{ "x-access-code" = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr) }
    $r = Invoke-Check "$Backend/health/db" $headers
    $ok = ($r.Content | ConvertFrom-Json).db -eq $true
    Write-Check "backend /health/db (Supabase through the backend)" $ok ($(if ($ok) { "" } else { "the database check didn't pass" }))
} catch {
    $detail = Get-ErrorText $_
    if ($detail -like "HTTP 403*") { $detail = "HTTP 403: wrong access code" }
    Write-Check "backend /health/db (Supabase through the backend)" $false $detail
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    $headers = $null
}

# --- 3. the ngrok tunnel answers with JSON, not ngrok's HTML page -------------------------------
try {
    $r = Invoke-Check "$PublicUrl/health" @{ "ngrok-skip-browser-warning" = "true" }
    $type = [string]$r.Headers["Content-Type"]
    if ($type -notlike "application/json*") {
        Write-Check "ngrok public /health returns JSON" $false ("Content-Type is '{0}'" -f $type)
    } else {
        $ok = ($r.Content | ConvertFrom-Json).ok -eq $true
        Write-Check "ngrok public /health returns JSON" $ok ($(if ($ok) { "" } else { "unexpected answer" }))
    }
} catch {
    Write-Check "ngrok public /health returns JSON" $false (Get-ErrorText $_)
}

# --- 4. the Vercel site -------------------------------------------------------------------------
try {
    $r = Invoke-Check $SiteUrl
    Write-Check "Vercel site returns 200 ($SiteUrl)" ($r.StatusCode -eq 200) ("HTTP {0}" -f $r.StatusCode)
} catch {
    Write-Check "Vercel site returns 200 ($SiteUrl)" $false (Get-ErrorText $_)
}

# --- the demo URLs and their recordings (checks 5-7) --------------------------------------------
$entries = @()
$urlsError = ""
if (-not (Test-Path -LiteralPath $UrlsFile)) {
    $urlsError = "demo\urls.yaml is missing"
} else {
    $entries = Read-DemoUrls $UrlsFile
    if ($entries.Count -eq 0) { $urlsError = "demo\urls.yaml has no entries" }
}
$recordings = @{}
foreach ($entry in $entries) { $recordings[$entry.slug] = Read-Recording $entry.slug }

# --- 5. every demo GLB URL in Supabase Storage is served as model/gltf-binary ---------------------
if ($urlsError) {
    Write-Check "demo GLB URLs return model/gltf-binary" $false $urlsError
} else {
    $glbUrls = New-Object System.Collections.ArrayList
    $problems = New-Object System.Collections.ArrayList
    foreach ($entry in $entries) {
        $rec = $recordings[$entry.slug]
        if ($null -eq $rec) { [void]$problems.Add("$($entry.slug): no recording to read the URLs from"); continue }
        foreach ($field in @("fitbox_url", "model_url")) {
            $u = $rec.result.$field
            if ($u) { [void]$glbUrls.Add(@{ slug = $entry.slug; field = $field; url = [string]$u }) }
        }
    }
    foreach ($g in $glbUrls) {
        try {
            $r = Invoke-Check $g.url @{} "Head"
            $type = [string]$r.Headers["Content-Type"]
            if ($type -notlike "model/gltf-binary*") { [void]$problems.Add(("{0} {1}: '{2}'" -f $g.slug, $g.field, $type)) }
        } catch {
            [void]$problems.Add(("{0} {1}: {2}" -f $g.slug, $g.field, (Get-ErrorText $_)))
        }
    }
    $detail = if ($problems.Count) { $problems -join "; " } else { "{0} URLs" -f $glbUrls.Count }
    Write-Check "demo GLB URLs return model/gltf-binary" ($problems.Count -eq 0) $detail
}

# --- 6. a replay recording for every demo URL -----------------------------------------------------
if ($urlsError) {
    Write-Check "a replay recording for every demo URL" $false $urlsError
} else {
    $problems = New-Object System.Collections.ArrayList
    foreach ($entry in $entries) {
        $rec = $recordings[$entry.slug]
        if ($null -eq $rec) {
            [void]$problems.Add("$($entry.slug): demo\recordings\$($entry.slug).json missing or not valid JSON")
        } elseif ($rec.url -ne $entry.url) {
            [void]$problems.Add("$($entry.slug): recorded for another URL (record it again)")
        } elseif ($rec.result.status -ne "done" -or -not $rec.confirm) {
            [void]$problems.Add("$($entry.slug): the recording isn't complete")
        }
    }
    $detail = if ($problems.Count) { $problems -join "; " } else { "{0} recordings" -f $entries.Count }
    Write-Check "a replay recording for every demo URL" ($problems.Count -eq 0) $detail
}

# --- 7. frontend/public/demo holds every demo GLB (the offline fallback) ---------------------------
if ($urlsError) {
    Write-Check "frontend\public\demo has every demo GLB" $false $urlsError
} else {
    $missing = New-Object System.Collections.ArrayList
    $count = 0
    foreach ($entry in $entries) {
        $names = @("{0}.glb" -f $entry.slug)
        $rec = $recordings[$entry.slug]
        if ($null -ne $rec -and $rec.result.model_url) { $names += ("{0}.model.glb" -f $entry.slug) }
        foreach ($name in $names) {
            $path = Join-Path $GlbDir $name
            $count++
            if (-not (Test-Path -LiteralPath $path) -or (Get-Item -LiteralPath $path).Length -eq 0) { [void]$missing.Add($name) }
        }
    }
    $detail = if ($missing.Count) { "missing: " + ($missing -join ", ") } else { "{0} files" -f $count }
    Write-Check "frontend\public\demo has every demo GLB" ($missing.Count -eq 0) $detail
}

# --- 8. the backend on the port was started without --reload --------------------------------------
# With --reload the listening process is uvicorn's reload watcher; without it, the server itself.
# The command lines of the listener and its parents (uv, the shell) are searched; none is printed.
$name = "backend started without --reload (port $port)"
try {
    $listener = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $listener) {
        Write-Check $name $false "nothing is listening on port $port"
    } else {
        $reload = $false
        $seen = 0
        $processId = [int]$listener.OwningProcess
        for ($depth = 0; $depth -lt 4 -and $processId -gt 0; $depth++) {
            $proc = Get-CimInstance Win32_Process -Filter ("ProcessId = {0}" -f $processId)
            if ($null -eq $proc) { break }
            if ($proc.CommandLine) {
                $seen++
                if ($proc.CommandLine -match '(^|\s)--reload(\s|=|$)') { $reload = $true }
            }
            if ($proc.Name -notmatch '^(python|pythonw|uv|uvicorn)\.exe$') { break }
            $processId = [int]$proc.ParentProcessId
        }
        if ($seen -eq 0) {
            Write-Check $name $false "can't read the process command line (run PowerShell as the same user)"
        } elseif ($reload) {
            Write-Check $name $false "it runs with --reload: restart it with the Demo Day command (README, CLAUDE.md)"
        } else {
            Write-Check $name $true ("process {0}" -f $listener.OwningProcess)
        }
    }
} catch {
    Write-Check $name $false $_.Exception.Message
}

Write-Host ""
if ($script:Failures -eq 0) {
    Write-Host "All checks passed." -ForegroundColor Green
} else {
    Write-Host ("{0} check(s) failed." -f $script:Failures) -ForegroundColor Red
}
exit $script:Failures
