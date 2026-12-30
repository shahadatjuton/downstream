# Installs IDM Clone for the current user so that it runs under Windows Smart App Control.
#
# Smart App Control blocks unsigned programs that Microsoft has no reputation for, and every
# self-built exe (PyInstaller app, Inno Setup installer) is one. This install therefore runs the app
# on the official python.org interpreter, which is signed by the Python Software Foundation, with
# Qt signed by The Qt Company and pinned PyPI wheels:
#
#   %LOCALAPPDATA%\Programs\IDM Clone\
#       runtime\        private Python environment (venv) with the pinned packages
#       app\idm\        the application code
#       extension\      the browser extension (Load unpacked from here)
#       host\           browser connector: a .cmd run by the browser through cmd.exe
#
# Start Menu / desktop shortcuts, the browser connector for Chrome, Edge, Brave, Chromium and Firefox,
# magnet:/.torrent links and an Apps & Features entry (with uninstaller) are set up as well.
# Run it again to update. Double-click "Install IDM Clone.cmd" in the project folder, or:
#
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 [-NoLaunch] [-NoDesktopIcon] [-NoMagnet]
param([switch]$NoLaunch, [switch]$NoDesktopIcon, [switch]$NoMagnet, [string]$Target = "")

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
if (-not $Target) { $Target = Join-Path $env:LOCALAPPDATA "Programs\IDM Clone" }
$appName = "IDM Clone"
$hostName = "com.idmclone.host"
$uninstallKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\IDMClone"
$innoKey = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{6C1F2E0A-4B7D-4E4B-9C3A-1D2E3F4A5B6C}_is1"

function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }

# Windows PowerShell turns anything a program prints on stderr into an error under "Stop", so native
# programs run through these helpers, which go by the exit code instead.
function Invoke-Native([string]$Exe, [string[]]$Arguments) {
    $ErrorActionPreference = "Continue"
    & $Exe @Arguments 2>&1 | ForEach-Object { Write-Host "    $_" }
    if ($LASTEXITCODE -ne 0) { throw "$(Split-Path -Leaf $Exe) $($Arguments -join ' ') failed (exit $LASTEXITCODE)" }
}
function Get-NativeOutput([string]$Exe, [string[]]$Arguments) {
    $ErrorActionPreference = "Continue"
    $out = & $Exe @Arguments 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $out) { return "" }
    return ($out | Select-Object -Last 1).ToString().Trim()
}

$version = (Select-String -Path (Join-Path $root "src\idm\__init__.py") -Pattern '__version__ = "([^"]+)"').Matches[0].Groups[1].Value
Step "Installing $appName $version to $Target"

# ------------------------------------------------------------------ a signed Python 3.11+
function Test-SignedPython($exe) {
    if (-not $exe -or -not (Test-Path $exe)) { return $false }
    $sig = Get-AuthenticodeSignature $exe
    if ($sig.Status -ne "Valid" -or $sig.SignerCertificate.Subject -notmatch "Python Software Foundation") { return $false }
    $v = Get-NativeOutput $exe @("-c", "import sys; print('%d.%d' % sys.version_info[:2])")
    if (-not $v) { return $false }
    $parts = $v.Split(".")
    return ([int]$parts[0] -eq 3 -and [int]$parts[1] -ge 11)
}

function Find-Python {
    $candidates = @()
    foreach ($base in @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles", "${env:ProgramFiles(x86)}")) {
        if ($base -and (Test-Path $base)) {
            $candidates += Get-ChildItem $base -Directory -Filter "Python3*" -ErrorAction SilentlyContinue |
                Sort-Object { [int](($_.Name -replace '\D', '') + '0') } -Descending |
                ForEach-Object { Join-Path $_.FullName "python.exe" }
        }
    }
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) {
        foreach ($ver in @("3.13", "3.12", "3.11")) {
            $p = Get-NativeOutput $py.Source @("-$ver", "-c", "import sys; print(sys.executable)")
            if ($p) { $candidates += $p }
        }
    }
    foreach ($c in $candidates) { if (Test-SignedPython $c) { return $c } }
    return $null
}

$python = Find-Python
if (-not $python) {
    Step "No python.org Python 3.11+ found; installing Python 3.13 with winget"
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) { throw "Install Python 3.13 from https://www.python.org/downloads/windows/ and run this again." }
    Invoke-Native $winget.Source @("install", "--id", "Python.Python.3.13", "--scope", "user", "--silent",
        "--accept-package-agreements", "--accept-source-agreements")
    $python = Find-Python
    if (-not $python) { throw "Python was installed but not found. Run this installer again." }
}
Write-Host "    Python: $python"

# ------------------------------------------------------------------ stop a running copy
function Stop-IdmClone {
    $rt = (Join-Path $Target "runtime").ToLower()
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
        ($_.Name -in @("IDM Clone.exe", "idm-host.exe")) -or
        ($_.ExecutablePath -and $_.ExecutablePath.ToLower().StartsWith($rt))
    } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Milliseconds 500
}
Step "Closing IDM Clone if it is running"
Stop-IdmClone

# ------------------------------------------------------------------ replace an Inno Setup install
if (Test-Path $innoKey) {
    Step "Removing the earlier exe-based install (Smart App Control blocks it)"
    # Its unins000.exe is unsigned too, so it is removed by hand; settings in %APPDATA% are kept.
    Remove-Item $innoKey -Recurse -Force
}
New-Item -ItemType Directory -Force $Target | Out-Null
Get-ChildItem $Target -Force | Where-Object { $_.Name -ne "runtime" } | Remove-Item -Recurse -Force

# ------------------------------------------------------------------ runtime environment
$runtime = Join-Path $Target "runtime"
$rtPython = Join-Path $runtime "Scripts\python.exe"
$rtPythonw = Join-Path $runtime "Scripts\pythonw.exe"
$wantHome = Split-Path -Parent $python
$cfg = Join-Path $runtime "pyvenv.cfg"
if ((Test-Path $cfg) -and -not ((Get-Content $cfg) -match [regex]::Escape("home = $wantHome"))) {
    Step "Python changed; rebuilding the runtime"
    Remove-Item -Recurse -Force $runtime
}
if (-not (Test-Path $rtPython)) {
    Step "Creating the runtime environment"
    Invoke-Native $python @("-m", "venv", $runtime)
}
Step "Installing packages (the first time downloads about 250 MB)"
# pip.exe is an unsigned launcher; "python -m pip" uses the signed interpreter instead.
Invoke-Native $rtPython @("-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location",
    "--quiet", "-r", (Join-Path $root "packaging\requirements-windows.txt"))

# ------------------------------------------------------------------ application files
Step "Copying the application"
$appDir = Join-Path $Target "app"
New-Item -ItemType Directory -Force $appDir | Out-Null
Copy-Item -Recurse -Force (Join-Path $root "src\idm") $appDir
Get-ChildItem $appDir -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
Copy-Item -Recurse -Force (Join-Path $root "extension") (Join-Path $Target "extension")
Copy-Item -Force (Join-Path $root "assets\icon.ico") (Join-Path $Target "icon.ico")
Copy-Item -Force (Join-Path $root "LICENSE") (Join-Path $Target "LICENSE.txt")
Copy-Item -Force (Join-Path $root "README.md") $Target
Copy-Item -Force (Join-Path $root "scripts\uninstall.ps1") (Join-Path $Target "uninstall.ps1")
# The runtime finds the code through a .pth file, so "pythonw -m idm" works from anywhere.
$site = Get-NativeOutput $rtPython @("-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])")
if (-not $site) { throw "Could not find the runtime's site-packages folder" }
Set-Content -Path (Join-Path $site "idm-clone.pth") -Value $appDir -Encoding ascii
Invoke-Native $rtPython @("-m", "compileall", "-q", $appDir)
$check = Get-NativeOutput $rtPython @("-c", "import idm, PySide6.QtWidgets, aiohttp, yt_dlp, libtorrent, Crypto; print(idm.__version__)")
if ($check -ne $version) { throw "The installed app does not start: its modules do not import (got '$check')" }

# ------------------------------------------------------------------ browser connector
Step "Registering the browser connector"
$keyInfo = Get-Content (Join-Path $root "extension\.extension-key.json") | ConvertFrom-Json
$hostDir = Join-Path $Target "host"
New-Item -ItemType Directory -Force $hostDir | Out-Null
$hostCmd = Join-Path $hostDir "idm-host.cmd"
@("@echo off", "`"$rtPython`" -m idm.native_host %*") | Set-Content -Path $hostCmd -Encoding ascii
$chrome = [ordered]@{ name = $hostName; description = "IDM Clone native messaging host"; path = $hostCmd; type = "stdio";
    allowed_origins = @("chrome-extension://$($keyInfo.id)/") }
$firefox = [ordered]@{ name = $hostName; description = "IDM Clone native messaging host"; path = $hostCmd; type = "stdio";
    allowed_extensions = @($keyInfo.gecko_id) }
$chromeJson = Join-Path $hostDir "$hostName.json"
$firefoxJson = Join-Path $hostDir "$hostName.firefox.json"
# Written without a BOM: browsers reject a manifest that starts with one.
[IO.File]::WriteAllText($chromeJson, ($chrome | ConvertTo-Json -Depth 3))
[IO.File]::WriteAllText($firefoxJson, ($firefox | ConvertTo-Json -Depth 3))
foreach ($b in @("Google\Chrome", "Microsoft\Edge", "Chromium", "BraveSoftware\Brave-Browser")) {
    $k = "HKCU:\Software\$b\NativeMessagingHosts\$hostName"
    New-Item -Path $k -Force | Out-Null
    Set-ItemProperty -Path $k -Name "(default)" -Value $chromeJson
}
$k = "HKCU:\Software\Mozilla\NativeMessagingHosts\$hostName"
New-Item -Path $k -Force | Out-Null
Set-ItemProperty -Path $k -Name "(default)" -Value $firefoxJson

# How the browser connector starts the app when it is not running.
$dataDir = Join-Path $env:APPDATA "idm-clone"
New-Item -ItemType Directory -Force $dataDir | Out-Null
[IO.File]::WriteAllText((Join-Path $dataDir "app_path.txt"), "`"$rtPythonw`" -m idm")

# ------------------------------------------------------------------ magnet: and .torrent
if (-not $NoMagnet) {
    $open = "`"$rtPythonw`" -m idm --gui `"%1`""
    $icon = "`"$(Join-Path $Target 'icon.ico')`""
    New-Item -Path "HKCU:\Software\Classes\magnet\shell\open\command" -Force | Out-Null
    Set-ItemProperty "HKCU:\Software\Classes\magnet" -Name "(default)" -Value "URL:Magnet link"
    Set-ItemProperty "HKCU:\Software\Classes\magnet" -Name "URL Protocol" -Value ""
    New-Item -Path "HKCU:\Software\Classes\magnet\DefaultIcon" -Force | Out-Null
    Set-ItemProperty "HKCU:\Software\Classes\magnet\DefaultIcon" -Name "(default)" -Value $icon
    Set-ItemProperty "HKCU:\Software\Classes\magnet\shell\open\command" -Name "(default)" -Value $open
    New-Item -Path "HKCU:\Software\Classes\IDMClone.Torrent\shell\open\command" -Force | Out-Null
    Set-ItemProperty "HKCU:\Software\Classes\IDMClone.Torrent" -Name "(default)" -Value "BitTorrent file"
    New-Item -Path "HKCU:\Software\Classes\IDMClone.Torrent\DefaultIcon" -Force | Out-Null
    Set-ItemProperty "HKCU:\Software\Classes\IDMClone.Torrent\DefaultIcon" -Name "(default)" -Value $icon
    Set-ItemProperty "HKCU:\Software\Classes\IDMClone.Torrent\shell\open\command" -Name "(default)" -Value $open
    New-Item -Path "HKCU:\Software\Classes\.torrent" -Force | Out-Null
    Set-ItemProperty "HKCU:\Software\Classes\.torrent" -Name "(default)" -Value "IDMClone.Torrent"
}

# A "start with Windows" entry written by the exe build would now point at a missing file.
$run = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$old = (Get-ItemProperty $run -ErrorAction SilentlyContinue).$appName
if ($old -and $old -match "IDM Clone\.exe") {
    Set-ItemProperty $run -Name $appName -Value "`"$rtPythonw`" -m idm --minimized"
}

# ------------------------------------------------------------------ shortcuts
Step "Creating shortcuts"
$ws = New-Object -ComObject WScript.Shell
$dirs = @([Environment]::GetFolderPath("Programs"))
if (-not $NoDesktopIcon) { $dirs += [Environment]::GetFolderPath("Desktop") }
foreach ($dir in $dirs) {
    $lnk = $ws.CreateShortcut((Join-Path $dir "$appName.lnk"))
    $lnk.TargetPath = $rtPythonw
    $lnk.Arguments = "-m idm"
    $lnk.WorkingDirectory = $Target
    $lnk.IconLocation = "$(Join-Path $Target 'icon.ico'),0"
    $lnk.Description = "IDM Clone download manager"
    $lnk.Save()
}
# The exe-based install also left a "Uninstall IDM Clone" shortcut that no longer works.
$oldGroup = Join-Path ([Environment]::GetFolderPath("Programs")) $appName
if (Test-Path $oldGroup) { Remove-Item -Recurse -Force $oldGroup }

# ------------------------------------------------------------------ Apps & Features
New-Item -Path $uninstallKey -Force | Out-Null
$sizeKb = [int]((Get-ChildItem $Target -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum / 1KB)
$values = @{
    DisplayName = $appName; DisplayVersion = $version; Publisher = "IDM Clone open-source project"
    DisplayIcon = (Join-Path $Target "icon.ico"); InstallLocation = $Target
    URLInfoAbout = "https://github.com/shahadatjuton/downstream"
    UninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $Target 'uninstall.ps1')`""
    QuietUninstallString = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $Target 'uninstall.ps1')`" -Quiet"
    InstallDate = (Get-Date -Format "yyyyMMdd")
}
foreach ($n in $values.Keys) { Set-ItemProperty -Path $uninstallKey -Name $n -Value $values[$n] }
Set-ItemProperty -Path $uninstallKey -Name "NoModify" -Value 1 -Type DWord
Set-ItemProperty -Path $uninstallKey -Name "NoRepair" -Value 1 -Type DWord
Set-ItemProperty -Path $uninstallKey -Name "EstimatedSize" -Value $sizeKb -Type DWord

Write-Host ""
Write-Host "IDM Clone $version is installed." -ForegroundColor Green
Write-Host "  Start it from the Start menu or the desktop shortcut."
Write-Host "  Browser extension: open chrome://extensions (or edge://extensions), turn on Developer mode,"
Write-Host "  click 'Load unpacked' and choose: $(Join-Path $Target 'extension')"
if (-not $NoLaunch) { Start-Process -FilePath $rtPythonw -ArgumentList "-m", "idm" -WorkingDirectory $Target }
