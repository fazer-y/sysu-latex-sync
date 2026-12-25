<#
.SYNOPSIS
  Install sysu-paper-sync (v1.6.0) on Windows into an isolated venv and register the Chrome Native Messaging host.
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -WithMcp
  powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -ProjectUrl "https://latex.sysu.edu.cn/project/<24-hex-id>" -WithMcp
  powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -PythonExe "C:\ProgramData\miniconda3\python.exe" -WithMcp
  powershell -ExecutionPolicy Bypass -File .\install-windows.ps1 -SkillDir ".\.agents\skills\publish-sysu-paper" -WithMcp
#>
param(
    [string]$ProjectUrl = "",
    [string]$PythonExe = "",
    [string]$SkillDir = "",
    [switch]$SkipSkill,
    [switch]$WithMcp
)

$ErrorActionPreference = "Stop"
$bundleDir = $PSScriptRoot

function Resolve-RealPython([string]$Explicit) {
    if ($Explicit) {
        if (-not (Test-Path $Explicit)) { throw "Specified -PythonExe not found: $Explicit" }
        return (Resolve-Path $Explicit).Path
    }
    $cmd = Get-Command python, python3, py -All -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandType -eq "Application" -and $_.Source -notmatch "WindowsApps" } |
        Select-Object -First 1
    if ($cmd) { return $cmd.Source }

    $candidates = @(
        "C:\ProgramData\miniconda3\python.exe",
        "$env:USERPROFILE\miniconda3\python.exe",
        "$env:USERPROFILE\anaconda3\python.exe",
        "C:\ProgramData\anaconda3\python.exe",
        "$env:LOCALAPPDATA\Programs\Python\Python*\python.exe"
    )
    $found = $candidates |
        ForEach-Object { Get-Item $_ -ErrorAction SilentlyContinue } |
        Sort-Object FullName -Descending |
        Select-Object -First 1
    if ($found) { return $found.FullName }

    throw "Real Python 3.8+ not found (skipped WindowsApps store stub). Pass -PythonExe <path>."
}

$PythonExe = Resolve-RealPython $PythonExe
Write-Host "Using Python: $PythonExe"

$appHome = Join-Path $env:LOCALAPPDATA "SYSUPaperSync"
$runtime = Join-Path $appHome "runtime"
$srcDir = Join-Path $appHome "src"
New-Item -ItemType Directory -Force -Path $appHome | Out-Null

# Detect running native host on upgrade so Windows file lock errors are clear.
$runningNative = Get-Process -Name "sysu-paper-native" -ErrorAction SilentlyContinue
if ($runningNative) {
    Write-Warning "sysu-paper-native.exe is currently running (started by Chrome). If pip upgrade fails with a file lock error, disable the extension or close Chrome temporarily and rerun."
}

Write-Host "1/4 Preparing source ..."
$zipFile = Get-ChildItem -Path $bundleDir -Filter "sysu-paper-sync-*.zip" -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | Select-Object -First 1
if (Test-Path (Join-Path $bundleDir "pyproject.toml")) {
    $pkgRoot = $bundleDir
} elseif ($zipFile) {
    if (Test-Path $srcDir) { Remove-Item -Recurse -Force $srcDir }
    Expand-Archive -Path $zipFile.FullName -DestinationPath $srcDir -Force
    $pkgRoot = $srcDir
} else {
    throw "Neither pyproject.toml nor sysu-paper-sync-*.zip found in $bundleDir"
}

Write-Host "2/4 Creating/updating runtime venv at $runtime ..."
if (-not (Test-Path (Join-Path $runtime "Scripts\python.exe"))) {
    & $PythonExe -m venv $runtime
    if ($LASTEXITCODE -ne 0) { throw "Failed to create venv at $runtime" }
}
$venvPy = Join-Path $runtime "Scripts\python.exe"
$pkgSpec = if ($WithMcp) { "$pkgRoot[mcp]" } else { $pkgRoot }
& $venvPy -m pip install --upgrade $pkgSpec
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

Write-Host "3/4 Installing agent skill ..."
if (-not $SkipSkill) {
    $skillDstDir = if ($SkillDir) { $SkillDir } else { Join-Path $env:USERPROFILE ".gemini\config\skills\publish-sysu-paper" }
    $skillCandidates = @(
        (Join-Path $pkgRoot "skill\publish-sysu-paper\SKILL.md"),
        (Join-Path $bundleDir "SKILL.md")
    )
    $skillSrc = $skillCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($skillSrc) {
        New-Item -ItemType Directory -Force -Path $skillDstDir | Out-Null
        Copy-Item -Force $skillSrc (Join-Path $skillDstDir "SKILL.md")
        Write-Host "  Installed SKILL.md -> $skillDstDir"
    }
} else {
    Write-Host "  Skipped (-SkipSkill)"
}

Write-Host "4/4 Registering Chrome Native Messaging host ..."
$paperSync = Join-Path $runtime "Scripts\paper-sync.exe"
if ($ProjectUrl) {
    & $paperSync setup-bridge --project $ProjectUrl
} else {
    & $paperSync setup-bridge
}
if ($LASTEXITCODE -ne 0) { throw "setup-bridge failed" }

Write-Host ""
Write-Host "Done! Next steps:"
Write-Host "  1. Open chrome://extensions in Chrome (logged in to https://latex.sysu.edu.cn), enable Developer mode."
Write-Host "  2. Click 'Load unpacked' and select: $(Join-Path $appHome 'chrome-extension')"
if (-not $ProjectUrl) {
    Write-Host "  3. Authorize a project: & `"$paperSync`" setup-bridge --project `"https://latex.sysu.edu.cn/project/<24-hex-id>`""
}
Write-Host "  4. Bind your local manuscript folder: & `"$paperSync`" init --project `"https://latex.sysu.edu.cn/project/<24-hex-id>`" --worktree `"<local-dir>`" --from-remote --transport background"
