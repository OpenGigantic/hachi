# Hachi one-liner installer (Windows / PowerShell)
#
#   irm https://raw.githubusercontent.com/OpenGigantic/hachi/main/install.ps1 | iex
#
# Bootstraps uv (which manages Python 3.11+), installs Hachi (via PyPI when
# published or from source as an automatic fallback), puts `hachi` on User PATH,
# and launches the interactive inline guided setup (`hachi quickstart`).
#
# Environment overrides:
#   HACHI_REPO        Source git repo URL (default: https://github.com/OpenGigantic/hachi)
#   HACHI_REF         Git branch/tag to pin for source installs (e.g. v0.1.0)
#   HACHI_VERSION     PyPI version to pin (e.g. 0.1.0)
#   HACHI_HOME        Source checkout directory (default: %USERPROFILE%\.hachi-src)
#   HACHI_FROM_SOURCE Set to 1 to force a source install instead of PyPI
#   HACHI_NO_SETUP    Set to 1 to skip launching the interactive setup wizard
#Requires -Version 5
$OriginalErrorActionPreference = $ErrorActionPreference
$OriginalGitTerminalPrompt = $env:GIT_TERMINAL_PROMPT
$OriginalGitAskpass = $env:GIT_ASKPASS
$ErrorActionPreference = "Stop"

$RepoUrl = if ($env:HACHI_REPO) { $env:HACHI_REPO } else { "https://github.com/OpenGigantic/hachi" }
# Pin what you install. Empty means the default branch, so re-running later
# silently upgrades. Set HACHI_REF=v0.1.0 for a reproducible install.
$HachiRef = $env:HACHI_REF
$HachiVersion = $env:HACHI_VERSION
$FromSource = ($env:HACHI_FROM_SOURCE -eq "1")
$NoSetup = ($env:HACHI_NO_SETUP -eq "1")
$InstallDir = if ($env:HACHI_HOME) { $env:HACHI_HOME } else { "$env:USERPROFILE\.hachi-src" }
# Capture the caller's PATH before Step 2 (uv's own installer edits the
# registry User PATH, which would otherwise make Step 4 think every open
# terminal already had $BinDir on PATH).
$ProcessPathAtStart = $env:Path

function Step($num, $message) { Write-Host "[$num/4] $message" -ForegroundColor Cyan }
function Ok($message) { Write-Host "      [ok] $message" -ForegroundColor Green }
function Info($message) { Write-Host "==> $message" -ForegroundColor Cyan }
function Warn($message) { Write-Host "      [!] $message" -ForegroundColor Yellow }

# Never let git block on a credential prompt (fails fast instead of hanging).
# GIT_TERMINAL_PROMPT only covers *terminal* prompts - Git Credential Manager
# (Git for Windows' default helper) pops a GUI dialog instead, which still blocks
# a headless install. Blank the askpass helper too.
$env:GIT_TERMINAL_PROMPT = "0"
$env:GIT_ASKPASS = ""

# ASCII only: PowerShell 5.1 decodes a BOM-less script as ANSI, which turns
# box-drawing characters into mojibake.
Write-Host ""
Write-Host "+------------------------------------------------------+" -ForegroundColor Cyan
Write-Host "|  Hachi Installer  - Autonomous Agent Engine (.og)    |" -ForegroundColor Cyan
Write-Host "+------------------------------------------------------+" -ForegroundColor Cyan
Write-Host ""

function Restore-Session {
    $script:ErrorActionPreference = $OriginalErrorActionPreference
    $env:GIT_TERMINAL_PROMPT = $OriginalGitTerminalPrompt
    $env:GIT_ASKPASS = $OriginalGitAskpass
}

function Fail($message) {
    Write-Host "Error: $message" -ForegroundColor Red
    Restore-Session
    # Throw instead of calling `exit 1`: under `irm ... | iex`, `exit` closes
    # the user's PowerShell window before they can read the error message.
    throw $message
}

function Expand-SafePath($value) {
    if ([string]::IsNullOrWhiteSpace($value)) { return "" }
    return [System.Environment]::ExpandEnvironmentVariables($value)
}

function Normalize-PathEntry($entry) {
    if ([string]::IsNullOrWhiteSpace($entry)) { return "" }
    $expanded = [System.Environment]::ExpandEnvironmentVariables($entry.Trim())
    try {
        return [System.IO.Path]::GetFullPath($expanded).TrimEnd("\")
    }
    catch {
        return $expanded.TrimEnd("\")
    }
}

# 1. Preconditions first - no point bootstrapping a Python toolchain only to
#    discover git is missing afterwards (required for source fallback).
Step 1 "Checking prerequisites"
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail "git is required but not installed. Install git and re-run."
}
Ok "git found"

# 2. Ensure uv (it provisions a suitable Python 3.11+ automatically).
Step 2 "Setting up uv (Python toolchain manager)"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Info "Installing uv..."
    Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression

    # The upstream installer only edits the *registry* PATH; it does not refresh
    # this process. Without re-reading the user PATH here, `Get-Command uv`
    # still fails and the `uv sync` below aborts under $ErrorActionPreference=Stop.
    #
    # Prepend rather than replace: assigning machine;user discards directories
    # injected into this session (conda, scoop, wrapper shims), and the registry
    # values can still contain unexpanded %VAR% entries or be null on a fresh user.
    $machinePath = Expand-SafePath ([System.Environment]::GetEnvironmentVariable("Path", "Machine"))
    $userPath = Expand-SafePath ([System.Environment]::GetEnvironmentVariable("Path", "User"))
    $env:Path = "$env:Path;" + $machinePath + ";" + $userPath

    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        Write-Host "Close and reopen PowerShell, then re-run this installer." -ForegroundColor Red
        Fail "uv was installed but is not on PATH for this session."
    }
}
Ok "uv ready"

# uv writes `hachi.exe` into its tool executable directory. Ask uv where that
# is instead of assuming ~/.local/bin: UV_TOOL_BIN_DIR and XDG overrides move it.
$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$ToolBinLines = @(uv tool dir --bin 2>$null | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
$toolBinCode = $LASTEXITCODE
$ErrorActionPreference = $prevPref
$ToolBinLine = $ToolBinLines | Select-Object -Last 1
$BinDir = if ($toolBinCode -eq 0 -and $ToolBinLine) {
    [System.IO.Path]::GetFullPath($ToolBinLine.Trim())
} else {
    [System.IO.Path]::GetFullPath("$env:USERPROFILE\.local\bin")
}

# 3. Install Hachi - prefer published PyPI wheel via `uv tool install` unless
#    HACHI_FROM_SOURCE=1, HACHI_REF, or HACHI_REPO is set. Fall back to a git
#    source install automatically if PyPI isn't reachable yet.
Step 3 "Installing Hachi"
$InstalledVia = "source"
$HachiExe = $null

$TryPyPI = (-not $FromSource) -and (-not $HachiRef) -and (-not $env:HACHI_REPO)
if ($TryPyPI) {
    $pkgSpec = if ($HachiVersion) { "hachi-og==$HachiVersion" } else { "hachi-og" }
    Info "Installing $pkgSpec from PyPI via uv tool..."
    # Pass --force so a stale source-install hachi.cmd or hachi.exe in $BinDir
    # never causes uv to refuse the install and trigger a git clone fallback.
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    uv tool install --upgrade --force --python ">=3.11" $pkgSpec
    $pypiCode = $LASTEXITCODE
    $ErrorActionPreference = $prevPref

    if ($pypiCode -eq 0) {
        # `uv tool install` creates its launcher on disk but does not refresh
        # this process's PATH. Get-Command therefore failed even though PyPI
        # succeeded, and the installer cloned the repository for nothing.
        # Check the file directly instead of searching a stale PATH.
        $HachiExe = Get-Command "$BinDir\hachi.exe" -ErrorAction SilentlyContinue
        if (-not $HachiExe) {
            $HachiExe = Get-Command "$BinDir\hachi.cmd" -ErrorAction SilentlyContinue
        }
        if ($HachiExe) {
            $HachiExe = $HachiExe.Source
            $InstalledVia = "pypi"
            # Remove any leftover source shim so PowerShell/cmd resolves hachi.exe.
            $staleShim = Join-Path $BinDir "hachi.cmd"
            if ($HachiExe -ine $staleShim -and (Test-Path $staleShim)) {
                Remove-Item -Force -ErrorAction SilentlyContinue $staleShim
            }
        }
        else {
            Warn "hachi was installed but no launcher was found in $BinDir."
        }
    }
    if ($InstalledVia -ne "pypi") {
        Warn "PyPI release unavailable - falling back to source install."
    }
}

if ($InstalledVia -ne "pypi") {
    # Fetch (or update) the source. $env:GIT_TERMINAL_PROMPT=0 and GIT_ASKPASS=""
    # turn a credential prompt into a clean failure rather than an indefinite hang.
    # Run native commands under Continue because PS 5.1 turns stderr progress
    # lines into terminating errors under Stop, then check $LASTEXITCODE.
    if (Test-Path "$InstallDir\.git") {
        Info "Updating Hachi in $InstallDir..."
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        git -C $InstallDir pull --ff-only
        $gitCode = $LASTEXITCODE
        $ErrorActionPreference = $prevPref
        if ($gitCode -ne 0) {
            Write-Host "Remove that directory and re-run, or set HACHI_HOME to a fresh path." -ForegroundColor Red
            Fail "could not update $InstallDir (local changes or rewritten history)."
        }
    }
    else {
        Info "Cloning Hachi into $InstallDir..."
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        if ($HachiRef) {
            git clone --depth 1 --branch $HachiRef $RepoUrl $InstallDir
        }
        else {
            git clone --depth 1 $RepoUrl $InstallDir
        }
        $gitCode = $LASTEXITCODE
        $ErrorActionPreference = $prevPref
        if ($gitCode -ne 0) {
            Fail "git clone failed. If the repository is private, this installer cannot fetch it."
        }
    }

    # Install dependencies. Restore the caller's working directory afterwards
    # because `irm ... | iex` runs in the user's live PowerShell session.
    Push-Location $InstallDir
    try {
        Info "Installing dependencies (this can take a minute)..."
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        uv sync
        $syncCode = $LASTEXITCODE
        $ErrorActionPreference = $prevPref
        if ($syncCode -ne 0) {
            Fail "dependency install failed. Run 'uv sync' in $InstallDir to see the full error."
        }
    }
    finally {
        Pop-Location
    }

    # Drop a global hachi.cmd launcher into the same bin directory used by a
    # PyPI install, so both paths give new shells one discoverable `hachi`.
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
    $shimPath = Join-Path $BinDir "hachi.cmd"
    $shimBody = "@echo off`r`nuv run --project `"$InstallDir`" hachi %*`r`n"
    [System.IO.File]::WriteAllText($shimPath, $shimBody, [System.Text.Encoding]::ASCII)
    $HachiExe = $shimPath
}
Ok "Hachi installed ($InstalledVia) at $HachiExe"

# 4. Ensure the directory that holds `hachi` is on the persistent User PATH.
Step 4 "Configuring User PATH"
$normalizedBinDir = Normalize-PathEntry $BinDir
$startParts = if ($ProcessPathAtStart) { $ProcessPathAtStart -split ";" | Where-Object { $_ } } else { @() }
$wasOnStartPath = [bool]($startParts | Where-Object { (Normalize-PathEntry $_) -ieq $normalizedBinDir })
$currentUserPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
$userParts = if ($currentUserPath) { $currentUserPath -split ";" | Where-Object { $_ } } else { @() }
$pathUpdated = $false
if (-not ($userParts | Where-Object { (Normalize-PathEntry $_) -ieq $normalizedBinDir })) {
    $trimmedUserPath = if ($currentUserPath) { $currentUserPath.TrimEnd(";") } else { "" }
    $newUserPath = if ($trimmedUserPath) { "$trimmedUserPath;$BinDir" } else { $BinDir }
    [System.Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
    $pathUpdated = $true
    Ok "Added $BinDir to your User PATH (reopen terminal for new shells)"
}
else {
    Ok "$BinDir is already on your User PATH"
}
if (-not ($env:Path -split ";" | Where-Object { (Normalize-PathEntry $_) -ieq $normalizedBinDir })) {
    $env:Path = "$BinDir;$env:Path"
}

# 5. Launch the interactive inline guided setup - only when a human is present.
if ($NoSetup) {
    Info "Skipping guided setup (HACHI_NO_SETUP=1). Run 'hachi quickstart' when ready."
}
elseif ([Environment]::UserInteractive -and -not [Console]::IsInputRedirected) {
    Write-Host ""
    Info "Launching interactive setup guide..."
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    & $HachiExe quickstart
    $setupCode = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    if ($setupCode -ne 0) {
        Info "Setup exited early. Run 'hachi quickstart' whenever you're ready."
    }
}
else {
    Info "Installed (non-interactive session - skipping guided setup)."
}

# Restore caller session settings (`irm ... | iex` runs in the live shell).
Restore-Session

Write-Host ""
Write-Host "--------------------------------------------------------" -ForegroundColor DarkGray
Write-Host "Hachi is installed! Quick commands:" -ForegroundColor Green
if ($pathUpdated -or -not $wasOnStartPath) {
    Write-Host "  (If 'hachi' is not recognized in a terminal, open a new PowerShell window.)" -ForegroundColor Yellow
}
Write-Host "  hachi                  Start the terminal chat TUI"
Write-Host "  hachi quickstart       Re-run the interactive setup guide"
Write-Host "  hachi serve            Launch gateway + web UI"
Write-Host "  hachi doctor           Run environment diagnostics"
Write-Host "--------------------------------------------------------" -ForegroundColor DarkGray
