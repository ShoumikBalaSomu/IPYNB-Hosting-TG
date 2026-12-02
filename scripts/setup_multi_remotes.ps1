<#
.SYNOPSIS
    Configure Git remotes (github, gitlab, bitbucket, sourceforge) without embedding credentials.
.DESCRIPTION
    Sets up or updates multi-remote Git targets via CLI parameters, environment variables
    (REMOTE_GITHUB_URL, REMOTE_GITLAB_URL, REMOTE_BITBUCKET_URL, REMOTE_SOURCEFORGE_URL),
    or interactive prompts. Rejects embedded tokens/passwords in URLs so secrets never land
    in .git/config.
#>
[CmdletBinding()]
param(
    [string]$GitHub = $env:REMOTE_GITHUB_URL,
    [string]$GitLab = $env:REMOTE_GITLAB_URL,
    [string]$Bitbucket = $env:REMOTE_BITBUCKET_URL,
    [string]$SourceForge = $env:REMOTE_SOURCEFORGE_URL,
    [string]$CredentialHelper = "",
    [switch]$NonInteractive,
    [switch]$DryRun,
    [switch]$Help
)

$ErrorActionPreference = "Stop"

if ($Help) {
    Get-Help -Detailed $PSCommandPath
    exit 0
}

function Redact-RemoteUrl {
    param([string]$Url)
    return ($Url -replace '(https?://)[^/@]+(:[^/@]+)?@', '$1<REDACTED>@')
}

function Assert-SafeRemoteUrl {
    param(
        [string]$Name,
        [string]$Url
    )

    if ([string]::IsNullOrWhiteSpace($Url)) {
        return
    }

    if ($Url -match '\s') {
        throw "Remote '$Name' URL must not contain whitespace."
    }

    if ($Url -match '://[^/@]+:[^/@]+@' -or $Url -match '[\?&](token|access_token|password|pat)=') {
        throw "Remote '$Name' URL contains embedded credentials. Use SSH or git credential.helper instead."
    }

    if ($Url -match '^http://') {
        throw "Remote '$Name' uses insecure http://. Use https:// or ssh://."
    }

    $isHttps = $Url -match '^https://'
    $isSsh = $Url -match '^ssh://'
    $isScp = $Url -match '^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+:.+'
    if (-not ($isHttps -or $isSsh -or $isScp)) {
        throw "Remote '$Name' URL must start with https://, ssh://, or SCP-style user@host:path."
    }

    if ($Url -match '^https://[^/@]+@') {
        Write-Warning "Remote '$Name' includes a username in HTTPS URL; prefer omitting userinfo and using git credential.helper."
    }
}

function Invoke-GitSafe {
    param([string[]]$GitArgs)

    if ($DryRun) {
        Write-Host ("[dry-run] git " + ($GitArgs -join " "))
        return
    }

    & git @GitArgs
    if ($LASTEXITCODE -ne 0) {
        throw "git $($GitArgs -join ' ') failed with exit code $LASTEXITCODE"
    }
}

function Get-ExistingRemoteUrl {
    param([string]$Name)
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $existing = & git remote get-url $Name 2>$null
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($existing)) {
            return $existing.Trim()
        }
        return $null
    } finally {
        $ErrorActionPreference = $prevPref
    }
}

function Resolve-RemoteUrl {
    param(
        [string]$Name,
        [string]$Provided
    )

    if (-not [string]::IsNullOrWhiteSpace($Provided)) {
        return $Provided.Trim()
    }

    if ($NonInteractive) {
        return ""
    }

    $existing = Get-ExistingRemoteUrl -Name $Name
    if ($existing) {
        $reply = Read-Host "Enter $Name URL (current: $(Redact-RemoteUrl $existing), Enter to keep)"
    } else {
        $reply = Read-Host "Enter $Name URL (Enter to skip)"
    }
    if ($null -eq $reply) {
        return ""
    }
    return $reply.Trim()
}

function Set-ConfiguredRemote {
    param(
        [string]$Name,
        [string]$Url
    )

    if ([string]::IsNullOrWhiteSpace($Url)) {
        return
    }

    Assert-SafeRemoteUrl -Name $Name -Url $Url
    $existing = Get-ExistingRemoteUrl -Name $Name
    if ($existing) {
        Write-Host "[setup-remotes] Updating remote '$Name' -> $(Redact-RemoteUrl $Url)"
        Invoke-GitSafe -GitArgs @("remote", "set-url", $Name, $Url)
    } else {
        Write-Host "[setup-remotes] Adding remote '$Name' -> $(Redact-RemoteUrl $Url)"
        Invoke-GitSafe -GitArgs @("remote", "add", $Name, $Url)
    }
}

$prevPref = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    & git rev-parse --is-inside-work-tree 1>$null 2>$null
    $inGitRepo = ($LASTEXITCODE -eq 0)
} finally {
    $ErrorActionPreference = $prevPref
}
if (-not $inGitRepo) {
    throw "Must be run inside a Git repository."
}

if (-not [string]::IsNullOrWhiteSpace($CredentialHelper)) {
    Write-Host "[setup-remotes] Configuring local git credential.helper='$CredentialHelper'"
    Invoke-GitSafe -GitArgs @("config", "--local", "credential.helper", $CredentialHelper)
}

$GitHub = Resolve-RemoteUrl -Name "github" -Provided $GitHub
$GitLab = Resolve-RemoteUrl -Name "gitlab" -Provided $GitLab
$Bitbucket = Resolve-RemoteUrl -Name "bitbucket" -Provided $Bitbucket
$SourceForge = Resolve-RemoteUrl -Name "sourceforge" -Provided $SourceForge

Set-ConfiguredRemote -Name "github" -Url $GitHub
Set-ConfiguredRemote -Name "gitlab" -Url $GitLab
Set-ConfiguredRemote -Name "bitbucket" -Url $Bitbucket
Set-ConfiguredRemote -Name "sourceforge" -Url $SourceForge

Write-Host "[setup-remotes] Configured remotes (credentials redacted):"
& git remote -v | ForEach-Object { Redact-RemoteUrl $_ }
