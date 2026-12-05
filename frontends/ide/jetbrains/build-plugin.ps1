# Stop on all errors
$ErrorActionPreference = "Stop"

$ScriptDir = $PSScriptRoot
$ProjectDir = (Get-Item "$ScriptDir\..\..\..").FullName
$PluginDir = $ScriptDir
# The core gets its own dist/work dirs so a parallel install_cli.py build of
# the project's dist\kvist.exe cannot corrupt this one (or be wiped by it).
$CoreBuildDir = Join-Path $PluginDir ".build\core"
$DistDir = Join-Path $CoreBuildDir "dist"
$WorkDir = Join-Path $CoreBuildDir "work"
$PluginBuildDir = Join-Path $PluginDir "build"
$SandboxRoot = Join-Path $PluginDir ".intellijPlatform\sandbox"
$PluginName = "kvist-intellij"
$SandboxBinarySuffix = "plugins\$PluginName\bin\win\kvist.exe"

$WinBinarySrc = Join-Path $DistDir "kvist.exe"
$WinBinaryDst = Join-Path $PluginDir "bin\win\kvist.exe"

function Write-Log($Message) {
    Write-Host "===> $Message" -ForegroundColor Cyan
}

function Find-Python {
    $VenvPath = Join-Path $ProjectDir "venv\Scripts\python.exe"
    if (Test-Path $VenvPath) { return $VenvPath }
    
    $PythonPath = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($PythonPath) { return $PythonPath.Source }
    
    throw "Python interpreter not found."
}

function Stop-SandboxAgents {
    $Processes = Get-CimInstance Win32_Process -Filter "Name = 'kvist.exe'" -ErrorAction SilentlyContinue |
        Where-Object {
            ($_.ExecutablePath -and
                [System.IO.Path]::GetFullPath($_.ExecutablePath).StartsWith(
                    [System.IO.Path]::GetFullPath($SandboxRoot),
                    [System.StringComparison]::OrdinalIgnoreCase
                ) -and
                [System.IO.Path]::GetFullPath($_.ExecutablePath).EndsWith(
                    $SandboxBinarySuffix,
                    [System.StringComparison]::OrdinalIgnoreCase
                )) -or
            ($_.CommandLine -and $_.CommandLine.IndexOf($SandboxBinarySuffix, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
        }

    if ($Processes) {
        Write-Log "Stopping running sandbox Kvist processes"
        $Processes | ForEach-Object {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
        Start-Sleep -Seconds 1
    }
}

function Refresh-SandboxBinary {
    if (-not (Test-Path $SandboxRoot)) { return }
    
    $CopiedAny = $false
    # Find all kvist.exe files specifically inside the plugin's bin/win path within sandbox
    $Pattern = [regex]::Escape($SandboxBinarySuffix)
    $SandboxBins = Get-ChildItem -Path $SandboxRoot -Filter "kvist.exe" -Recurse
    
    foreach ($Bin in $SandboxBins) {
        if ($Bin.FullName -match $Pattern) {
            Copy-Item -Path $WinBinaryDst -Destination $Bin.FullName -Force
            Write-Host "    synced: $($Bin.FullName)"
            $CopiedAny = $true
        }
    }
    
    if ($CopiedAny) { Write-Log "Sandbox binaries refreshed" }
}

# --- Execution ---

$PythonBin = Find-Python

Write-Log "Project directory: $ProjectDir"
Write-Log "Plugin directory: $PluginDir"
Write-Log "Python: $PythonBin"

if (-not (Test-Path (Join-Path $ProjectDir "kvist.spec"))) {
    throw "kvist.spec not found in $ProjectDir"
}

if (-not (Test-Path (Join-Path $PluginDir "gradlew.bat"))) {
    throw "gradlew.bat not found in $PluginDir"
}

Stop-SandboxAgents

Write-Log "Cleaning previous build artifacts"
foreach ($Dir in @($CoreBuildDir, $PluginBuildDir)) {
    if (Test-Path $Dir) { Remove-Item -Path $Dir -Recurse -Force }
}

Set-Location $ProjectDir
# install.py names the core it has just built, so one run freezes it only once.
if ($env:KVIST_PREBUILT_CORE) {
    Write-Log "Reusing the core already built: $env:KVIST_PREBUILT_CORE"
    New-Item -ItemType Directory -Force -Path $DistDir | Out-Null
    Copy-Item -Path $env:KVIST_PREBUILT_CORE -Destination $WinBinarySrc -Force
} else {
    Write-Log "Building Kvist binary with PyInstaller"
    & $PythonBin -m PyInstaller kvist.spec --noconfirm --distpath $DistDir --workpath $WorkDir
}

if (-not (Test-Path $WinBinarySrc)) {
    throw "PyInstaller output not found: $WinBinarySrc"
}

Write-Log "Installing Windows binary into plugin"
$DestFolder = Split-Path $WinBinaryDst
if (-not (Test-Path $DestFolder)) { New-Item -ItemType Directory -Path $DestFolder | Out-Null }
Copy-Item -Path $WinBinarySrc -Destination $WinBinaryDst -Force

# The native session program (kernel/session-rs) goes beside the core: the plugin asks it for
# session operations instead of starting the whole frozen core. Optional, so a missing Rust is a warning.
$SessionDst = Join-Path $DestFolder "kvist-session.exe"
# A copy of an earlier build must not ship next to a core it may not match.
if (Test-Path $SessionDst) { Remove-Item -Path $SessionDst -Force }
Write-Log "Building the native session program"
$Cargo = Get-Command cargo -ErrorAction SilentlyContinue
$SessionBuilt = $false
if ($Cargo) {
    Push-Location (Join-Path $ProjectDir "kernel\session-rs")
    & cargo build --release --locked
    $SessionBuilt = ($LASTEXITCODE -eq 0)
    Pop-Location
}
if ($SessionBuilt) {
    Copy-Item -Path (Join-Path $ProjectDir "kernel\session-rs\target\release\kvist-session.exe") -Destination $SessionDst -Force
} else {
    Write-Warning "The native session program was not built; the plugin will serve session operations through the core."
}

Refresh-SandboxBinary

Write-Log "Building JetBrains plugin ZIP"
Set-Location $PluginDir
cmd.exe /c "gradlew.bat clean buildPlugin"

Write-Log "Build completed successfully"
$DistPath = Join-Path $PluginDir "build\distributions\"
Write-Host "ZIP: $DistPath"
