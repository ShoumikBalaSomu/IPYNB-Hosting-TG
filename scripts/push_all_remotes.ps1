<#
.SYNOPSIS
    Run secret scan and push branch + tags to all configured multi-platform remotes.
.DESCRIPTION
    Verifies working tree status, ensures no .env files are tracked, runs
    scripts/secret_scan.py, validates remote URLs have zero embedded tokens,
    and pushes the target branch and tags to configured remotes.
#>
[CmdletBinding()]
param(
    [string]$Branch = "",
    [string[]]$Remotes = @(),
    [switch]$NoTags,
    [switch]$AllowDirty,
    [switch]$DryRun,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

if ($Help) {
    Get-Help -Detailed $PSCommandPath
    exit 0
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Push-Location $RepoRoot

function Test-GitOk {
    param([string[]]$GitArgs)
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & git @GitArgs 1>$null 2>$null
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $prevPref
    }
}

function Get-GitOutputOrEmpty {
    param([string[]]$GitArgs)
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & git @GitArgs 2>$null
        if ($LASTEXITCODE -eq 0 -and $null -ne $out) {
            return ($out -join "`n").Trim()
        }
        return ""
    } finally {
        $ErrorActionPreference = $prevPref
    }
}

try {
    if (-not (Test-GitOk -GitArgs @("rev-parse", "--is-inside-work-tree"))) {
        throw "Not inside a Git repository."
    }

    if ([string]::IsNullOrWhiteSpace($Branch)) {
        $Branch = Get-GitOutputOrEmpty -GitArgs @("symbolic-ref", "--quiet", "--short", "HEAD")
        if ([string]::IsNullOrWhiteSpace($Branch)) {
            throw "Detached HEAD detected; pass -Branch explicitly."
        }
    }

    if (-not $AllowDirty) {
        $status = & git status --porcelain
        if ($status) {
            throw "Working tree has uncommitted changes. Commit/stash first or pass -AllowDirty."
        }
    }

    $trackedEnvs = & git ls-files | Where-Object {
        ($_ -match '(^|/)\.env($|\.)') -and ($_ -notmatch '(^|/)\.env\.example$')
    }
    if ($trackedEnvs) {
        throw ("Tracked .env file(s) detected in git index: " + ($trackedEnvs -join ", "))
    }

    $scanner = Join-Path $RepoRoot "scripts/secret_scan.py"
    if (-not (Test-Path $scanner)) {
        throw "Secret scanner missing at $scanner; aborting push for safety."
    }

    $pythonExe = $null
    $venvLinux = Join-Path $RepoRoot ".venv/bin/python"
    $venvWin = Join-Path $RepoRoot ".venv/Scripts/python.exe"
    if (Test-Path $venvWin) {
        $pythonExe = $venvWin
    } elseif (Test-Path $venvLinux) {
        $pythonExe = $venvLinux
    } elseif (Get-Command python3 -ErrorAction SilentlyContinue) {
        $pythonExe = "python3"
    } elseif (Get-Command python -ErrorAction SilentlyContinue) {
        $pythonExe = "python"
    } else {
        throw "Python interpreter not found to run secret_scan.py."
    }

    Write-Host "[push-all] Running pre-push secret scan via $pythonExe..."
    & $pythonExe $scanner
    if ($LASTEXITCODE -ne 0) {
        throw "Secret scan failed! Aborting push to all remotes."
    }

    $defaultRemotes = @("github", "gitlab", "bitbucket", "sourceforge")
    $targetRemotes = @()
    if ($Remotes.Count -gt 0) {
        $targetRemotes = $Remotes
    } else {
        foreach ($candidate in $defaultRemotes) {
            if (Test-GitOk -GitArgs @("remote", "get-url", $candidate)) {
                $targetRemotes += $candidate
            }
        }
    }

    if ($targetRemotes.Count -eq 0) {
        throw "No target remotes configured. Run scripts/setup_multi_remotes.ps1 first."
    }

    foreach ($remote in $targetRemotes) {
        $url = Get-GitOutputOrEmpty -GitArgs @("remote", "get-url", $remote)
        if ([string]::IsNullOrWhiteSpace($url)) {
            throw "Remote '$remote' is not configured."
        }
        if ($url -match '://[^/@]+:[^/@]+@' -or $url -match '[\?&](token|access_token|password|pat)=') {
            throw "Remote '$remote' has embedded credentials in .git/config. Reconfigure with scripts/setup_multi_remotes.ps1."
        }
    }

    $failed = @()
    foreach ($remote in $targetRemotes) {
        Write-Host "[push-all] Pushing branch '$Branch' to '$remote'..."
        if ($DryRun) {
            Write-Host "[dry-run] git push $remote $Branch"
            if (-not $NoTags) {
                Write-Host "[dry-run] git push $remote --tags"
            }
            continue
        }

        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & git push $remote $Branch
            $branchExit = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevPref
        }
        if ($branchExit -ne 0) {
            Write-Error "Failed pushing branch '$Branch' to '$remote'." -ErrorAction Continue
            $failed += "$remote(branch)"
            continue
        }

        if (-not $NoTags) {
            Write-Host "[push-all] Pushing tags to '$remote'..."
            $prevPref = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                & git push $remote --tags
                $tagsExit = $LASTEXITCODE
            } finally {
                $ErrorActionPreference = $prevPref
            }
            if ($tagsExit -ne 0) {
                Write-Error "Failed pushing tags to '$remote'." -ErrorAction Continue
                $failed += "$remote(tags)"
            }
        }
    }

    if ($failed.Count -gt 0) {
        throw ("Push failed for: " + ($failed -join ", "))
    }

    Write-Host ("[push-all] Successfully pushed '$Branch' to: " + ($targetRemotes -join ", "))
} finally {
    Pop-Location
}
