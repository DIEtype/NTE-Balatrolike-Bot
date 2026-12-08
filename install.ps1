param(
    [string]$AnomalyRoot = $env:ANOMALY_ROOT,
    [string]$Python = 'python',
    [string]$PythonWheelDirectory
)
$ErrorActionPreference = 'Stop'
if (!$AnomalyRoot) { $AnomalyRoot = Read-Host 'Anomaly 安装根目录' }
if (!$AnomalyRoot) { throw '请提供 Anomaly 安装根目录' }
$AnomalyRoot = [IO.Path]::GetFullPath($AnomalyRoot)
$validator = Join-Path $AnomalyRoot 'Tools\anomaly-plugin.exe'
$plugins = Join-Path $AnomalyRoot 'Anomaly\plugins'
if (!(Test-Path (Join-Path $AnomalyRoot 'Anomaly\Anomaly.Core.dll') -PathType Leaf) -or !(Test-Path $plugins -PathType Container)) {
    throw "找不到 Anomaly 安装目录：$AnomalyRoot"
}
$validate = Test-Path -LiteralPath $validator -PathType Leaf
$ids = [ordered]@{
    NTEBalatroLikeTrainer = 'research.nte-balatrolike-trainer'
    NTEBalatroLikeCollector = 'research.nte-balatrolike-collector'
}
$names = $ids.Keys
foreach ($name in $names) {
    $package = Join-Path $PSScriptRoot "dist\$name"
    $incoming = Get-Content (Join-Path $package 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($incoming.id -ne $ids[$name] -or $incoming.entry -ne 'plugin.dll' -or
        !(Test-Path (Join-Path $package 'plugin.dll') -PathType Leaf)) {
        throw "请先构建 $name 或完整解压 Windows 运行包"
    }
    if ($validate) {
        & $validator validate $package
        if ($LASTEXITCODE) { throw "请先构建 $name 或完整解压 Windows 运行包" }
    }
    $catalogManifest = Join-Path $plugins "$($incoming.id)\manifest.json"
    if (Test-Path -LiteralPath $catalogManifest -PathType Leaf) {
        throw "已通过 Anomaly 插件源安装 $($incoming.name)。请在 Anomaly 更新，或卸载该插件后再用 Windows 运行包。"
    }
    $targetManifest = Join-Path $plugins "$name\manifest.json"
    if (Test-Path $targetManifest) {
        $installed = Get-Content $targetManifest -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($installed.id -ne $incoming.id) { throw "插件目录已被其他插件使用：$name" }
    }
}

$trainerHome = Join-Path $AnomalyRoot 'Research\NTE-Balatrolike-Bot'
$app = Join-Path $trainerHome 'app'
$venv = Join-Path $trainerHome '.venv'
New-Item -ItemType Directory -Path $app -Force | Out-Null
$bundled = Join-Path $PSScriptRoot 'runtime\python'
if (Test-Path (Join-Path $bundled 'pythonw.exe')) {
    Copy-Item -LiteralPath $bundled -Destination $trainerHome -Recurse -Force
    $envPython = Join-Path $trainerHome 'python\python.exe'
} else {
    $envPython = Join-Path $venv 'Scripts\python.exe'
    if (!(Test-Path $envPython)) {
        & $Python -m venv $venv
        if ($LASTEXITCODE) { throw '无法创建训练器 Python 环境' }
    }
    $pipArgs = @('-m', 'pip', 'install', '-r', (Join-Path $PSScriptRoot 'requirements.txt'))
    if ($PythonWheelDirectory) { $pipArgs += @('--no-index', '--find-links', $PythonWheelDirectory) }
    & $envPython @pipArgs
    if ($LASTEXITCODE) { throw '无法安装训练器 Python 依赖' }
}
& $envPython -B -c 'import tkinter, numpy, PIL'
if ($LASTEXITCODE) { throw '训练器 Python 运行环境未通过检查' }

foreach ($name in @('execution','simulation','live2d')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $app -Recurse -Force
}
foreach ($name in $names) {
    $package = Join-Path $PSScriptRoot "dist\$name"
    $target = Join-Path $plugins $name
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    foreach ($file in @('plugin.dll', 'manifest.json')) {
        Copy-Item -LiteralPath (Join-Path $package $file) -Destination $target -Force
    }
    if ($validate) {
        & $validator validate $target
        if ($LASTEXITCODE) { throw "安装后的插件校验失败：$target" }
    }
}
Write-Output $app
