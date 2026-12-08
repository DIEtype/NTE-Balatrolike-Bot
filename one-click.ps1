param([string]$AnomalyRoot = $env:ANOMALY_ROOT)
$ErrorActionPreference = 'Stop'

function Test-AnomalyRoot([string]$Path) {
    $Path -and (Test-Path (Join-Path $Path 'Anomaly\Anomaly.Core.dll') -PathType Leaf) -and
        (Test-Path (Join-Path $Path 'Anomaly\plugins') -PathType Container)
}

if (!(Test-AnomalyRoot $AnomalyRoot)) {
    Add-Type -AssemblyName System.Windows.Forms
    $picker = New-Object System.Windows.Forms.FolderBrowserDialog
    $picker.Description = '选择解压 Anomaly Runtime 的文件夹'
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
