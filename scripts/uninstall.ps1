# Removes IDM Clone installed by install.ps1: the program folder, shortcuts, the browser connector,
# magnet:/.torrent links that point at it, "start with Windows" and the Apps & Features entry.
# Settings and download history in %APPDATA%\idm-clone are kept unless you choose to delete them
# (or pass -PurgeData). Apps & Features runs a copy of this script from the install folder.
#
#   powershell -ExecutionPolicy Bypass -File uninstall.ps1 [-Quiet] [-PurgeData] [-Target <folder>]
param([switch]$Quiet, [switch]$PurgeData, [string]$Target = "")

$ErrorActionPreference = "Continue"
$appName = "IDM Clone"
$hostName = "com.idmclone.host"
if (-not $Target) {
    $loc = (Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\IDMClone" -ErrorAction SilentlyContinue).InstallLocation
    $Target = if ($loc) { $loc } else { Join-Path $env:LOCALAPPDATA "Programs\IDM Clone" }
}
$Target = $Target.TrimEnd("\")
$lower = $Target.ToLower()

if (-not $Quiet) {
    Add-Type -AssemblyName PresentationFramework
    $answer = [System.Windows.MessageBox]::Show("Remove $appName from this PC?", "Uninstall $appName", "YesNo", "Question")
    if ($answer -ne "Yes") { exit 1 }
}

# Stop the app and the browser connector if they are running from this folder.
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    ($_.ExecutablePath -and $_.ExecutablePath.ToLower().StartsWith($lower)) -or ($_.Name -in @("IDM Clone.exe", "idm-host.exe"))
} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Milliseconds 500

function Remove-KeyIfOurs($key, $valueName = "(default)") {
    if (-not (Test-Path $key)) { return }
    $v = (Get-ItemProperty $key -ErrorAction SilentlyContinue).$valueName
    if ($v -and $v.ToLower().Contains($lower)) { Remove-Item $key -Recurse -Force -ErrorAction SilentlyContinue }
}

foreach ($b in @("Google\Chrome", "Microsoft\Edge", "Chromium", "BraveSoftware\Brave-Browser", "Mozilla")) {
    Remove-KeyIfOurs "HKCU:\Software\$b\NativeMessagingHosts\$hostName"
}
$magnetCmd = (Get-ItemProperty "HKCU:\Software\Classes\magnet\shell\open\command" -ErrorAction SilentlyContinue)."(default)"
if ($magnetCmd -and $magnetCmd.ToLower().Contains($lower)) { Remove-Item "HKCU:\Software\Classes\magnet" -Recurse -Force }
Remove-KeyIfOurs "HKCU:\Software\Classes\IDMClone.Torrent\shell\open\command"
if (-not (Test-Path "HKCU:\Software\Classes\IDMClone.Torrent\shell\open\command")) {
    Remove-Item "HKCU:\Software\Classes\IDMClone.Torrent" -Recurse -Force -ErrorAction SilentlyContinue
    if ((Get-ItemProperty "HKCU:\Software\Classes\.torrent" -ErrorAction SilentlyContinue)."(default)" -eq "IDMClone.Torrent") {
        Remove-Item "HKCU:\Software\Classes\.torrent" -Recurse -Force
    }
}
$run = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$startup = (Get-ItemProperty $run -ErrorAction SilentlyContinue).$appName
if ($startup -and $startup.ToLower().Contains($lower)) { Remove-ItemProperty $run -Name $appName }

foreach ($dir in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))) {
    $lnk = Join-Path $dir "$appName.lnk"
    if (Test-Path $lnk) { Remove-Item -Force $lnk }
}
Remove-Item "HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\IDMClone" -Recurse -Force -ErrorAction SilentlyContinue

$data = Join-Path $env:APPDATA "idm-clone"
if (-not $PurgeData -and -not $Quiet -and (Test-Path $data)) {
    $answer = [System.Windows.MessageBox]::Show(
        "Also delete your $appName settings and download history?`n$data", "Uninstall $appName", "YesNo", "Question", "No")
    $PurgeData = $answer -eq "Yes"
}
if ($PurgeData -and (Test-Path $data)) { Remove-Item -Recurse -Force $data }
elseif (Test-Path (Join-Path $data "app_path.txt")) { Remove-Item -Force (Join-Path $data "app_path.txt") }

# This script may be running from inside the folder; PowerShell has already read it, so it can go.
if (Test-Path $Target) {
    Set-Location $env:TEMP
    Remove-Item -Recurse -Force $Target -ErrorAction SilentlyContinue
}
if (-not $Quiet) {
    [System.Windows.MessageBox]::Show("$appName was removed.", "Uninstall $appName") | Out-Null
} else {
    Write-Host "$appName removed."
}
