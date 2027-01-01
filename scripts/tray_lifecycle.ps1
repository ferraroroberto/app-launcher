#Requires -Version 5.1
<#
    Canonical tray lifecycle helper.

    The master of the shared tray helper, owned here (fleet-config).
    On a computer with fleet-config installed, every fleet tray.bat calls this
    exact file by path -- `%USERPROFILE%/.claude/tray/tray_lifecycle.ps1`,
    exposed by this repo's install.ps1 junction -- so a fix merged here is live
    for every tray at once. A computer with no fleet-config has no such path,
    so each app also carries a byte copy vendored from project-scaffolding
    (the `tray_lifecycle` component) and its tray.bat falls back to that copy
    when the shared one is missing. A fix lands here, is copied byte-for-byte
    to the scaffold (its tests/test_tray_lifecycle.py fails while the two
    differ), then reaches the apps through `/propagate-vendored
    tray_lifecycle`. Do **not** edit this file or an app's vendored copy per
    app: the app copies are propagated, never hand-edited. App-specific values
    (the .venv path, the tray-match regex, the owned ports, the tray launch
    command, and optional version URL) are passed in as arguments by each
    app's tray.bat, never hardcoded here -- that is what keeps one file correct
    for every tray. `app/tray/single_instance.py` is a separate vendored
    primitive (imported Python that ships with each app, not a shelled-to
    helper) and also stays in project-scaffolding.
    Full reasoning: project-scaffolding's docs/processes/windows-tray.md and its ADR on
    runtime dependencies of the fleet apps.

    Why a committed .ps1 instead of cmd-side lifecycle logic: the old batch shape first embedded CIM/port logic
    in `powershell.exe -Command "..."`, then moved that logic to `-File` but
    still captured detect output through `for /f usebackq`. That cmd capture
    could return empty under non-interactive callers even when the helper worked
    standalone. The `launch` action below removes that failure mode by owning
    the whole detect -> kill -> reclaim -> start -> verify sequence inside one
    PowerShell process, so tray.bat does not parse helper output at all.

    A separate outer-shell hazard happens before this file can run: Git Bash/MSYS rewrites `cmd.exe /c` to `cmd.exe C:/`.
    That opens an interactive cmd prompt that exits 0, so tray.bat and this helper are never
    entered and no verification here runs; an app that wants to catch that wraps the restart
    with its own before/after process check. Automation must invoke tray.bat through a real PowerShell caller
    (or use the MSYS-safe `cmd.exe //c` spelling); the fleet Bash hook and issue
    workflow skills enforce the PowerShell path.

    Keep this file ASCII-only: a stray non-ASCII char breaks Windows PowerShell
    5.1 parsing (scaffold docs/processes/windows-tray.md, "Platform gotcha").

    Usage (from tray.bat):
      detect  -> emits the matching tray PIDs, one per line (empty if none):
        powershell.exe -NoProfile -NonInteractive -File tray_lifecycle.ps1 `
          detect -VenvDir "<repo>\.venv" -TrayMatch "launcher\.py\s+tray"
      reclaim -> kills the owning PID of each listed port whose CommandLine is
                 under this repo's .venv, or is this repo's `launcher.py
                 session-host` at the root or under scripts\ (orphan-proof), printing each reclaim; exits 1
                 when an owned holder is still alive after the stop:
        powershell.exe -NoProfile -NonInteractive -File tray_lifecycle.ps1 `
          reclaim -VenvDir "<repo>\.venv" -Ports "8445,8446"
      launch  -> idempotent start, or restart with port reclaim and verification
                 that a NEW process serves HEAD: the version endpoint is read
                 before the restart, and afterwards the helper passes only when
                 the serving process changed (the reported `pid`, else the port
                 owner's pid and creation time) and `git_sha` matches HEAD. A
                 process whose identity cannot be read is "not confirmed"
                 (non-zero exit), never a pass. The serving process must also
                 run from this checkout. Before stopping anything, a restart
                 refuses when another checkout's process listens on an owned
                 port on a loopback or wildcard address; a listener bound only
                 to another specific address (Tailscale serving the tailnet) is
                 ignored. Port listeners are read from netstat, and a listener table
                 that cannot be read fails the restart or reclaim, never reads as a
                 free port. It cannot see a restart that never entered this script:
        powershell.exe -NoProfile -NonInteractive -File tray_lifecycle.ps1 `
          launch -AppName "my-app" -ScriptDir "<repo>" -VenvDir "<repo>\.venv" `
          -TrayMatch "launcher\.py\s+tray" -Ports "8445" `
          -TrayLaunch "launcher.py tray" -Restart
        A restart stops each tray's whole process tree. An app whose tray tree holds
        servers that must outlive a restart adds -SpareMatch "<regex>".
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory, Position = 0)]
    [ValidateSet('detect', 'reclaim', 'launch')]
    [string] $Action,

    [Parameter(Mandatory)]
    [string] $VenvDir,

    # detect: regex matching THIS app's tray invocation (e.g. 'launcher\.py\s+tray').
    [string] $TrayMatch,

    # reclaim: comma-separated owned ports (e.g. '8445,8446'). Parsed here rather
    # than bound as [int[]] so a single cmd token survives -File arg parsing.
    [string] $Ports,

    # launch: display name used in user-facing messages.
    [string] $AppName,

    # launch: repository root / tray working directory.
    [string] $ScriptDir,

    # launch: arguments passed to python/pythonw to start the tray.
    [string] $TrayLaunch,

    # launch: restart instead of idempotent start.
    [switch] $Restart,

    # launch: optional explicit version endpoint. Blank infers first owned port.
    [string] $VersionUrl,

    # launch: bounded stale-serve detection.
    [int] $VerifyTimeoutSeconds = 30,

    # launch: regex over a command line. A matching process in the tray's tree,
    # and everything it started, survives the restart. Blank stops the whole tree.
    [string] $SpareMatch
)

# Scope every match by the holder's CommandLine containing this repo's .venv path
# (case-insensitive) -- NEVER the process image path. On Python 3.14
# Windows venvs a venv-launched pythonw.exe re-execs the base interpreter, so the
# image path reports the shared base python while only the CommandLine still
# carries the .venv path; an image-path guard never matches the real process and
# the operation silently no-ops. (scaffold docs/processes/windows-tray.md)
# The venv launcher of a base Python before 3.14 goes one step further: it re-execs with the
# base exe as argv[0], so the re-exec'd process names no checkout at all and is recognised
# through its parent instead (Test-IsVenvReexec).
#
# The prefix is matched whatever its spelling: a fleet root is reachable under two
# drive letters (a junction onto another drive) and either slash style, a live
# process keeps the spelling it was started from, and the caller's -VenvDir is only
# its own `%~dp0` spelling. So the drive letter is not compared and either slash
# separates segments. Both ends stay anchored: the path must start a token (start,
# whitespace, quote or `=`, then an optional drive) so `C:\other\automation\<repo>`
# is not `<repo>`, and it must end at a separator so a sibling `<repo>-wt-N`
# checkout is not this repo.
function Get-PathPattern {
    param([string] $Path)
    if (-not $Path) { return $null }
    $segments = @(($Path -replace '^[A-Za-z]:', '') -split '[\\/]+' | Where-Object { $_ })
    if ($segments.Count -eq 0) { return $null }
    $body = ($segments | ForEach-Object { [regex]::Escape($_) }) -join '[\\/]+'
    return '(^|[\s"''=])([A-Za-z]:)?[\\/]+' + $body
}

function Test-PathPattern {
    param([string] $CommandLine, [string] $Pattern)
    if (-not $CommandLine -or -not $Pattern) { return $false }
    return [regex]::IsMatch($CommandLine, $Pattern, [System.Text.RegularExpressions.RegexOptions]::IgnoreCase)
}

function Test-UnderVenv {
    param([string] $CommandLine)
    $prefix = Get-PathPattern $VenvDir
    if (-not $prefix) { return $false }
    return Test-PathPattern $CommandLine ($prefix + '([\\/"''\s]|$)')
}

# A session-host re-execs from the base interpreter, so its CommandLine can carry the
# repo's launcher.py but no .venv path. Ownership is then the repo root plus the role
# (`launcher.py session-host`), never the port or image name alone. The launcher is
# accepted at the root and under `<root>\scripts\`, the two spellings a repo can use
# while its launchers move into scripts/; both stay anchored to the repo root, so
# another repo's same-named launcher is still foreign. Reclaim only ever
# looks at the caller's own -Ports, so a session-host is reached only by a caller that
# names its port; a tray restart that leaves that port out never touches it.
function Get-RepoRoot {
    if ($ScriptDir) { return $ScriptDir }
    return (Split-Path -Parent ($VenvDir -replace '[\\/]+$', ''))
}

function Test-IsRepoSessionHost {
    param([string] $CommandLine)
    $root = Get-PathPattern (Get-RepoRoot)
    if (-not $root) { return $false }
    return Test-PathPattern $CommandLine ($root + '[\\/]+(scripts[\\/]+)?launcher\.py["'']?\s+session-host(\s|$)')
}

function Test-OwnsProcess {
    param([string] $CommandLine)
    return (Test-UnderVenv $CommandLine) -or (Test-IsRepoSessionHost $CommandLine)
}

# A command line minus its argv[0], quoted or bare, trimmed. $null when there is none.
function Get-CommandLineArguments {
    param([string] $CommandLine)
    $m = [regex]::Match([string] $CommandLine, '^\s*("[^"]*"|\S+)(.*)$', 'Singleline')
    if (-not $m.Success) { return $null }
    return $m.Groups[2].Value.Trim()
}

# Whether $Process is its parent's venv re-exec, and so the parent's checkout's: the venv
# launcher of a base Python before 3.14 starts the base interpreter with its own arguments but
# the base exe as argv[0], so only the parent's command line names the checkout. It is one
# when the parent's command line is this checkout's, the parent started first (a reused parent
# PID belongs to a stranger) and the two carry the same arguments. Any other child keeps its
# own verdict.
function Test-IsVenvReexec {
    param($Process, $Parent)
    if (-not $Process -or -not $Parent -or -not $Parent.CommandLine) { return $false }
    if (-not (Test-OwnsProcess $Parent.CommandLine)) { return $false }
    if (-not $Process.CreationDate -or -not $Parent.CreationDate -or $Parent.CreationDate -gt $Process.CreationDate) { return $false }
    $own = Get-CommandLineArguments $Process.CommandLine
    return [bool] $own -and ($own -ceq (Get-CommandLineArguments $Parent.CommandLine))
}

function Get-ParentProcess {
    param($Process)
    if (-not $Process -or -not $Process.ParentProcessId) { return $null }
    return Get-CimInstance Win32_Process -Filter ("ProcessId = {0}" -f $Process.ParentProcessId) -ErrorAction SilentlyContinue
}

# Ownership of one Win32_Process record: its own command line, else, when that names no
# checkout, its parent's through the venv re-exec.
function Test-OwnsProcessRecord {
    param($Process)
    if (-not $Process -or -not $Process.CommandLine) { return $false }
    if (Test-OwnsProcess $Process.CommandLine) { return $true }
    if (Get-CommandLineRoot $Process.CommandLine) { return $false }
    return Test-IsVenvReexec -Process $Process -Parent (Get-ParentProcess $Process)
}

function Get-TrayProcessIds {
    if (-not $TrayMatch) { throw "detect/launch requires -TrayMatch" }
    return @(
        Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" |
            Where-Object { (Test-UnderVenv $_.CommandLine) -and $_.CommandLine -match $TrayMatch } |
            Select-Object -ExpandProperty ProcessId
    )
}

function Get-OwnedPorts {
    $result = @()
    if (-not $Ports) { return $result }
    foreach ($p in ($Ports -split '\s*,\s*')) {
        if (-not $p) { continue }
        $result += [int] $p
    }
    return $result
}

function Wait-ProcessGone {
    param([int] $ProcessId, [int] $TimeoutSeconds = 5)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    do {
        if (-not (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)) { return $true }
        Start-Sleep -Milliseconds 200
    } while ((Get-Date) -lt $deadline)
    return -not (Get-Process -Id $ProcessId -ErrorAction SilentlyContinue)
}

# A loopback or wildcard listener is the one a 127.0.0.1 probe reaches and the one that keeps the
# webapp from binding. A listener bound to one other specific address (Tailscale serving the same
# port number on the tailnet addresses) coexists with the webapp, so it never counts as a holder.
function Test-ProbeAddress {
    param([string] $Address)
    return @('0.0.0.0', '::', '127.0.0.1', '::1') -contains $Address
}

# The listener table comes from netstat, not Get-NetTCPConnection: that lookup goes through WMI,
# which can answer "no matching objects" for a live listener while other queries run, and that
# reads as a free port.
function Get-NetstatLines {
    $lines = @(& (Join-Path $env:SystemRoot 'System32\netstat.exe') -ano)
    if ($LASTEXITCODE -ne 0) { throw ("could not read the TCP listener table (netstat exited {0})" -f $LASTEXITCODE) }
    return $lines
}

# The listeners on $Port as Address and ProcessId. A listener is a row whose foreign address is
# the all-zero wildcard, because netstat localises the state word. Windows always has listeners,
# so a table with none is a failed read, never a free port.
function Get-PortListeners {
    param([int] $Port)
    $rows = 0
    $found = @()
    foreach ($line in (Get-NetstatLines)) {
        $parts = @(-split $line)
        if ($parts.Count -lt 4 -or $parts[0] -ne 'TCP' -or @('0.0.0.0:0', '[::]:0') -notcontains $parts[2]) { continue }
        $rows++
        $colon = $parts[1].LastIndexOf(':')
        if ([int] $parts[1].Substring($colon + 1) -ne $Port) { continue }
        $found += [pscustomobject]@{ Address = $parts[1].Substring(0, $colon).Trim('[', ']'); ProcessId = [int] $parts[-1] }
    }
    if ($rows -eq 0) { throw "could not read the TCP listener table (netstat listed no listener)" }
    return $found
}

function Get-ProbeListenerPids {
    param([int] $Port)
    return @(Get-PortListeners $Port |
        Where-Object { Test-ProbeAddress $_.Address } |
        Select-Object -ExpandProperty ProcessId -Unique)
}

# The checkout root a command line was started from: the folder holding its (scripts\)launcher.py,
# else the one holding its .venv. $null when it names neither (a tool that is not a checkout of any
# app). A path with a space is not read.
function Get-CommandLineRoot {
    param([string] $CommandLine)
    if (-not $CommandLine) { return $null }
    $m = [regex]::Match($CommandLine, '([A-Za-z]:[\\/][^"\s]*?)[\\/]+(scripts[\\/]+)?launcher\.py', 'IgnoreCase')
    if ($m.Success) { return $m.Groups[1].Value }
    $m = [regex]::Match($CommandLine, '([A-Za-z]:[\\/][^"\s]*?)[\\/]+\.venv[\\/]', 'IgnoreCase')
    if ($m.Success) { return $m.Groups[1].Value }
    return $null
}

# Which checkout a process runs from, judged by its command line like every other match here:
#   this     it is this repo's process
#   other    it runs from another checkout (Root names it)
#   foreign  its command line names no checkout at all, nor is it this checkout's venv re-exec
#   unknown  its command line could not be read
# CommandLine and ParentId ride along so a refusal can print what it judged.
function Get-ProcessCheckout {
    param([int] $ProcessId)
    $cim = Get-CimInstance Win32_Process -Filter ("ProcessId = {0}" -f $ProcessId) -ErrorAction SilentlyContinue
    if (-not $cim -or -not $cim.CommandLine) { return @{ Kind = 'unknown'; Root = $null; CommandLine = $null; ParentId = $null } }
    $seen = @{ CommandLine = [string] $cim.CommandLine; ParentId = $cim.ParentProcessId }
    if (Test-OwnsProcessRecord $cim) { return $seen + @{ Kind = 'this'; Root = (Get-RepoRoot) } }
    $root = Get-CommandLineRoot $cim.CommandLine
    if (-not $root) { return $seen + @{ Kind = 'foreign'; Root = $null } }
    $mine = Get-PathPattern (Get-RepoRoot)
    if ($mine -and (Test-PathPattern ('"' + $root) ($mine + '[\\/]*$'))) { return $seen + @{ Kind = 'this'; Root = $root } }
    return $seen + @{ Kind = 'other'; Root = $root }
}

# Runs before anything is stopped: with another checkout serving an owned port, this restart could
# only stop its own tray and then find the other copy still serving, so it refuses and names it.
function Assert-NoOtherCheckout {
    foreach ($port in (Get-OwnedPorts)) {
        foreach ($holderPid in (Get-ProbeListenerPids $port)) {
            $checkout = Get-ProcessCheckout -ProcessId $holderPid
            if ($checkout.Kind -eq 'other') {
                throw ("restart refused: owned port :{0} is held by PID {1} from another checkout {2}, not this checkout {3}. Nothing was stopped; stop that copy first." -f `
                    $port, $holderPid, $checkout.Root, (Get-RepoRoot))
            }
        }
    }
}

# Returns how many owned holders were still alive after the stop. A stop that was
# acknowledged but did not end the process is a failed reclaim, never a quiet success.
function Invoke-ReclaimPorts {
    $survivors = 0
    foreach ($port in (Get-OwnedPorts)) {
        $holders = @(Get-PortListeners $port | Select-Object -ExpandProperty ProcessId -Unique)
        foreach ($ownerProcessId in $holders) {
            $cim = Get-CimInstance Win32_Process -Filter ("ProcessId = {0}" -f $ownerProcessId) -ErrorAction SilentlyContinue
            if (-not $cim) { continue }
            if (Test-OwnsProcessRecord $cim) {
                Write-Host ("Reclaiming :{0} from PID {1}" -f $port, $ownerProcessId)
                Stop-Process -Id $ownerProcessId -Force -ErrorAction SilentlyContinue
                if (-not (Wait-ProcessGone -ProcessId $ownerProcessId)) {
                    Write-Host ("FAILED: old holder PID {0} is still running on :{1} after the stop; the restart did not replace it." -f $ownerProcessId, $port)
                    $survivors++
                }
            } else {
                Write-Host ("Leaving :{0}: held by PID {1}, which is not this repo's process." -f $port, $ownerProcessId)
            }
        }
    }
    return [int] $survivors
}

# The trays and everything they started, parents first, minus each -SpareMatch
# process and its own children. A "child" created before its parent is a stranger
# holding a reused parent PID. `taskkill /T` cannot leave a branch out.
function Select-TreeProcessIds {
    param([int[]] $RootIds)
    $all = @(Get-CimInstance Win32_Process)
    $queue = New-Object System.Collections.Queue
    $seen = @{}
    foreach ($process in $all) {
        if ($RootIds -contains $process.ProcessId) { $queue.Enqueue($process) }
    }
    while ($queue.Count -gt 0) {
        $process = $queue.Dequeue()
        $id = [int] $process.ProcessId
        if ($seen.ContainsKey($id)) { continue }
        $seen[$id] = $true
        if ($SpareMatch -and $process.CommandLine -match $SpareMatch) {
            Write-Host ("Leaving {0} (PID {1}) running" -f $process.Name, $id)
            continue
        }
        $id
        foreach ($child in $all) {
            if ($child.ParentProcessId -eq $id -and $child.CreationDate -ge $process.CreationDate) {
                $queue.Enqueue($child)
            }
        }
    }
}

# A pattern that does not parse fails each -match without stopping the script, so
# every process it was meant to keep would be selected. Checked before any stop.
function Assert-SpareMatchParses {
    if (-not $SpareMatch) { return }
    try { [void] [regex]::new($SpareMatch) }
    catch { throw ("restart refused: -SpareMatch is not a valid regex. Nothing was stopped. {0}" -f $_.Exception.Message) }
}

function Stop-TrayProcesses {
    param([int[]] $ProcessIds)
    if (-not $SpareMatch) {
        foreach ($trayProcessId in $ProcessIds) {
            & taskkill /T /F /PID $trayProcessId > $null 2>&1
        }
        return
    }
    foreach ($treeProcessId in @(Select-TreeProcessIds -RootIds $ProcessIds)) {
        & taskkill /F /PID $treeProcessId > $null 2>&1
    }
}

function Get-PythonLauncher {
    $venvScripts = Join-Path $VenvDir "Scripts"
    $venvPythonw = Join-Path $venvScripts "pythonw.exe"
    $venvPython = Join-Path $venvScripts "python.exe"
    if (Test-Path $venvPythonw) { return $venvPythonw }
    if (Test-Path $venvPython) { return $venvPython }
    return "pythonw"
}

function Start-TrayProcess {
    if (-not $ScriptDir) { throw "launch requires -ScriptDir" }
    if (-not $TrayLaunch) { throw "launch requires -TrayLaunch" }
    $python = Get-PythonLauncher
    Write-Host ("Starting {0} tray..." -f $AppName)
    Start-Process -FilePath $python -ArgumentList $TrayLaunch -WorkingDirectory $ScriptDir -WindowStyle Hidden
}

function Get-GitHead {
    if (-not $ScriptDir) { throw "version verification requires -ScriptDir" }
    $head = (& git -C $ScriptDir rev-parse HEAD 2>$null)
    if ($LASTEXITCODE -ne 0 -or -not $head) {
        throw "restart verification requires git and a valid repository HEAD"
    }
    return ([string] $head).Trim()
}

function Resolve-VersionUrls {
    # Returns the ordered candidate URLs to probe. An explicit -VersionUrl is
    # taken verbatim (the app knows its scheme + path -- e.g. a non-standard
    # /admin/api/version). With none given, the app didn't declare a scheme, so
    # probe HTTPS *then* HTTP on the first owned port: fleet PWAs serve HTTPS
    # (Service Workers + Web Push are HTTPS-only), so http-first would fail every
    # PWA's verify leg unless it overrode -VersionUrl.
    # Both candidates stay on 127.0.0.1 so an auth-gated endpoint takes its
    # loopback auth-bypass and the leaf-cert name-mismatch is handled below.
    if ($VersionUrl) { return @($VersionUrl) }
    $ownedPorts = @(Get-OwnedPorts)
    if ($ownedPorts.Count -eq 0) {
        throw "restart verification requires -VersionUrl or at least one owned port"
    }
    return @(
        ("https://127.0.0.1:{0}/api/version" -f $ownedPorts[0]),
        ("http://127.0.0.1:{0}/api/version" -f $ownedPorts[0])
    )
}

function Install-LoopbackCertBypass {
    # A fleet PWA serves HTTPS under a leaf issued for its public name (a
    # Tailscale .ts.net host, or a self-signed CA), never for 127.0.0.1 -- so a
    # loopback verify probe fails certificate validation on name mismatch. We
    # must skip validation, but ONLY for loopback, and Windows PowerShell 5.1
    # has no -SkipCertificateCheck. A PowerShell *scriptblock* callback throws
    # "no Runspace available" on .NET's TLS validation thread; a *compiled*
    # delegate does not. So install a C# callback scoped to loopback hosts.
    # A 127.0.0.1 probe can never match a public-name
    # leaf and a MITM on loopback is out of the threat model; every other host
    # is still fully validated.
    if (-not ([System.Management.Automation.PSTypeName]'LoopbackCertBypass').Type) {
        Add-Type @"
using System;
using System.Net;
using System.Net.Security;
using System.Security.Cryptography.X509Certificates;
public static class LoopbackCertBypass {
    static bool IsLoopback(string h) { return h == "127.0.0.1" || h == "localhost" || h == "::1"; }
    static bool Validate(object s, X509Certificate c, X509Chain ch, SslPolicyErrors e) {
        HttpWebRequest r = s as HttpWebRequest;
        if (r != null && IsLoopback(r.RequestUri.Host)) return true;
        // Non-loopback: this callback REPLACES .NET's own chain validation, so a
        // bare `false` here would reject every valid remote cert too (#151). Defer
        // to the policy errors .NET already computed instead of hardcoding reject.
        return e == SslPolicyErrors.None;
    }
    public static RemoteCertificateValidationCallback Previous;
    public static void Install() {
        Previous = ServicePointManager.ServerCertificateValidationCallback;
        ServicePointManager.ServerCertificateValidationCallback = Validate;
    }
    public static void Restore() { ServicePointManager.ServerCertificateValidationCallback = Previous; }
}
"@
    }
    [System.Net.ServicePointManager]::SecurityProtocol =
        [System.Net.ServicePointManager]::SecurityProtocol -bor [System.Net.SecurityProtocolType]::Tls12
    [LoopbackCertBypass]::Install()
}

function Test-GitShaMatches {
    param(
        [string] $ServedSha,
        [string] $HeadSha
    )
    if (-not $ServedSha) { return $false }
    return $HeadSha.StartsWith($ServedSha, [System.StringComparison]::OrdinalIgnoreCase) -or
        $ServedSha.StartsWith($HeadSha, [System.StringComparison]::OrdinalIgnoreCase)
}

function Get-PortOwnerIdentity {
    # The listening process on a port, for an app whose /api/version carries no
    # pid. Creation time rides along because a pid alone can be reused. $null
    # when nothing listens or the owner cannot be read.
    param([int] $Port)
    $ownerPid = @(Get-ProbeListenerPids $Port) | Select-Object -First 1
    if ($null -eq $ownerPid) { return $null }
    $cim = Get-CimInstance Win32_Process -Filter ("ProcessId = {0}" -f $ownerPid) -ErrorAction SilentlyContinue
    $started = $null
    if ($cim -and $cim.CreationDate) { $started = [string] $cim.CreationDate.ToUniversalTime().Ticks }
    return @{ Pid = [int] $ownerPid; Started = $started }
}

function Get-ServedState {
    # One look at what answers the version endpoint: the git_sha it serves, the
    # pid it reports (if any), the port owner's identity, and which checkout the
    # serving process runs from. Answered is false when no candidate URL answered.
    $state = @{ Answered = $false; Url = $null; Sha = ''; ReportedPid = $null; OwnerPid = $null; OwnerStarted = $null; ServingPid = $null; Checkout = $null; AssetHash = $null; Error = $null }
    foreach ($url in @(Resolve-VersionUrls)) {
        try {
            $response = Invoke-RestMethod -Uri $url -Method Get -TimeoutSec 3
        } catch {
            $state.Error = "$url : $($_.Exception.Message)"
            continue
        }
        $sha = $response.git_sha
        if (-not $sha) { $sha = $response.gitSha }
        $state.Answered = $true
        $state.Url = $url
        $state.Sha = [string] $sha
        $state.AssetHash = if ($response.asset_hash) { $response.asset_hash } else { $response.assetHash }
        $parsedPid = 0
        if ($null -ne $response.pid -and [int]::TryParse([string] $response.pid, [ref] $parsedPid)) {
            $state.ReportedPid = $parsedPid
        }
        $owner = $null
        try { $owner = Get-PortOwnerIdentity -Port ([System.Uri] $url).Port } catch { $owner = $null }
        if ($owner) {
            $state.OwnerPid = $owner.Pid
            $state.OwnerStarted = $owner.Started
        }
        $state.ServingPid = if ($null -ne $state.ReportedPid) { $state.ReportedPid } else { $state.OwnerPid }
        if ($null -ne $state.ServingPid) {
            $state.Checkout = Get-ProcessCheckout -ProcessId $state.ServingPid
        } else {
            $state.Checkout = @{ Kind = 'unknown'; Root = $null }
        }
        return $state
    }
    return $state
}

# A new process serving HEAD is a pass only when it is this checkout's: a second clone at the same
# commit gives the same answer. A state with no Checkout (the pure-table callers) skips the check;
# Get-ServedState always sets one.
function Confirm-ServingCheckout {
    param($After, [string] $Reason)
    if ($After.Checkout -and $After.Checkout.Kind -eq 'other') {
        return @{ Status = 'other-checkout'; Reason = ("{0} is served by PID {1} from another checkout {2}, not this one" -f $After.Url, $After.ServingPid, $After.Checkout.Root) }
    }
    if ($After.Checkout -and $After.Checkout.Kind -ne 'this') {
        if ($After.Checkout.Kind -eq 'foreign') {
            return @{ Status = 'not-confirmed'; Reason = ("{0} is served by PID {1}, whose command line names no checkout and is not a venv re-exec of this checkout's process, so it is not confirmed as this checkout's process. Command line judged: {2} (parent PID {3})" -f `
                $After.Url, $After.ServingPid, $After.Checkout.CommandLine, $After.Checkout.ParentId) }
        }
        return @{ Status = 'not-confirmed'; Reason = ("{0} is served by PID {1}, whose command line could not be read, so it is not confirmed as this checkout's process" -f $After.Url, $After.ServingPid) }
    }
    return @{ Status = 'confirmed'; Reason = $Reason }
}

function Get-RestartVerdict {
    # Pure decision: is $After a different process than $Before, serving $Head?
    # A matching git_sha alone proves nothing -- a restart that never ran leaves
    # the old process serving, and when it already loaded HEAD the sha matches
    # anyway. Status is one of:
    #   confirmed      new process, serving HEAD
    #   stale          nothing answering, or serving another sha: keep polling
    #   unchanged      the same process is still serving: keep polling
    #   other-checkout another checkout's process serves HEAD: keep polling, then fail
    #   not-confirmed  the identity (or the baseline, or the serving checkout)
    #                  could not be read: never a pass
    param($Before, $After, [string] $Head)
    if (-not $Before.Known) {
        return @{ Status = 'not-confirmed'; Reason = 'the version endpoint could not be read before the restart, so no baseline process exists to compare' }
    }
    if (-not $After.Answered) {
        $why = 'nothing is answering the version endpoint'
        if ($After.Error) { $why = $After.Error }
        return @{ Status = 'stale'; Reason = $why }
    }
    if (-not (Test-GitShaMatches -ServedSha $After.Sha -HeadSha $Head)) {
        return @{ Status = 'stale'; Reason = ("{0} served git_sha '{1}', expected HEAD '{2}'" -f $After.Url, $After.Sha, $Head) }
    }
    if (-not $Before.Answered) {
        return (Confirm-ServingCheckout -After $After -Reason 'no process was serving before the restart')
    }
    if ($null -ne $Before.ReportedPid -and $null -ne $After.ReportedPid) {
        if ($Before.ReportedPid -eq $After.ReportedPid) {
            return @{ Status = 'unchanged'; Reason = ("the same process (pid {0}) is still serving: the restart did not replace it" -f $After.ReportedPid) }
        }
        return (Confirm-ServingCheckout -After $After -Reason ("pid {0} -> {1}" -f $Before.ReportedPid, $After.ReportedPid))
    }
    if ($null -ne $Before.OwnerPid -and $null -ne $After.OwnerPid) {
        if ($Before.OwnerPid -eq $After.OwnerPid -and $Before.OwnerStarted -eq $After.OwnerStarted) {
            return @{ Status = 'unchanged'; Reason = ("the same process (port owner pid {0}) is still serving: the restart did not replace it" -f $After.OwnerPid) }
        }
        return (Confirm-ServingCheckout -After $After -Reason ("port owner pid {0} -> {1}" -f $Before.OwnerPid, $After.OwnerPid))
    }
    return @{ Status = 'not-confirmed'; Reason = 'the serving process has no readable identity (no pid in the version answer, no port owner), so a restart cannot be confirmed' }
}

function Get-RestartBaseline {
    # What served before the restart. Known is false when the probe could not
    # even be attempted, which the verdict reports as not confirmed.
    Install-LoopbackCertBypass
    try {
        $state = Get-ServedState
        $state.Known = $true
        return $state
    } catch {
        return @{ Known = $false; Answered = $false }
    } finally {
        if (([System.Management.Automation.PSTypeName]'LoopbackCertBypass').Type) {
            [LoopbackCertBypass]::Restore()
        }
    }
}

function Wait-RestartedAndServingHead {
    param($Before)
    $head = Get-GitHead
    Install-LoopbackCertBypass
    try {
        $deadline = (Get-Date).AddSeconds($VerifyTimeoutSeconds)
        $verdict = $null

        do {
            $after = Get-ServedState
            $verdict = Get-RestartVerdict -Before $Before -After $after -Head $head
            if ($verdict.Status -eq 'confirmed') {
                $assetNote = ''
                if ($after.AssetHash) { $assetNote = (" (asset_hash {0})" -f $after.AssetHash) }
                Write-Host ("Verified {0} serves git_sha {1} from a new process ({2}){3}." -f $after.Url, $after.Sha, $verdict.Reason, $assetNote)
                return
            }
            Start-Sleep -Seconds 1
        } while ((Get-Date) -lt $deadline)

        if ($verdict.Status -eq 'not-confirmed') {
            throw ("restart not confirmed: {0}" -f $verdict.Reason)
        }
        throw ("restart verification failed: {0}" -f $verdict.Reason)
    } finally {
        if (([System.Management.Automation.PSTypeName]'LoopbackCertBypass').Type) {
            [LoopbackCertBypass]::Restore()
        }
    }
}

switch ($Action) {
    'detect' {
        Get-TrayProcessIds
    }
    'reclaim' {
        if ((Invoke-ReclaimPorts) -gt 0) { exit 1 }
    }
    'launch' {
        if (-not $AppName) { throw "launch requires -AppName" }
        $trayPids = @(Get-TrayProcessIds)
        if ($trayPids.Count -gt 0 -and -not $Restart) {
            Write-Host ("{0} tray is already running (PID: {1})." -f $AppName, ($trayPids -join " "))
            Write-Host 'Run "tray.bat --restart" to stop it and start fresh.'
            exit 0
        }

        $before = $null
        if ($Restart) {
            Assert-SpareMatchParses
            Assert-NoOtherCheckout
            $before = Get-RestartBaseline
            if ($trayPids.Count -gt 0) {
                Write-Host ("Stopping previous {0} tray (PID: {1})..." -f $AppName, ($trayPids -join " "))
                Stop-TrayProcesses -ProcessIds $trayPids
            }
            if ((Invoke-ReclaimPorts) -gt 0) {
                throw "restart failed: an old process still holds an owned port"
            }
            # Reclaimed port holders are confirmed gone, but the old tray's taskkill is not waited
            # on: margin for it to exit and release what it held before the new tray starts. Not measured.
            Start-Sleep -Seconds 2
        }

        Start-TrayProcess
        if ($Restart) {
            Wait-RestartedAndServingHead -Before $before
        }
    }
}
