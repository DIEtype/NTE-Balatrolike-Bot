param([string]$AnomalyRoot = $env:ANOMALY_ROOT)
$ErrorActionPreference = 'Stop'

function Test-AnomalyRoot([string]$Path) {
    $Path -and (Test-Path (Join-Path $Path 'Tools\anomaly-plugin.exe')) -and
        (Test-Path (Join-Path $Path 'Anomaly\plugins') -PathType Container)
}

if (!$AnomalyRoot -and (Test-AnomalyRoot 'D:\Anomaly')) { $AnomalyRoot = 'D:\Anomaly' }
if (!(Test-AnomalyRoot $AnomalyRoot)) {
    Add-Type -AssemblyName System.Windows.Forms
    $picker = New-Object System.Windows.Forms.FolderBrowserDialog
    $picker.Description = '选择包含 Anomaly 和 Tools 的安装根目录'
    $picker.ShowNewFolderButton = $false
    try {
        if ($picker.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK) { exit 0 }
        $AnomalyRoot = $picker.SelectedPath
    } finally {
        $picker.Dispose()
    }
}

& (Join-Path $PSScriptRoot 'install.ps1') -AnomalyRoot $AnomalyRoot
Write-Host '安装完成。打开游戏，在 Anomaly 启用两只插件并点击「打开训练器」。'
