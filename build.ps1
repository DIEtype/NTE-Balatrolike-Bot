param([string]$AnomalyRoot = $env:ANOMALY_ROOT)
$ErrorActionPreference = 'Stop'
if (!$AnomalyRoot) { $AnomalyRoot = Read-Host 'Anomaly 安装根目录' }
if (!$AnomalyRoot) { throw '请提供 Anomaly 安装根目录' }
$AnomalyRoot = [IO.Path]::GetFullPath($AnomalyRoot)
$sdk = Join-Path $AnomalyRoot 'SDK\include'
$validator = Join-Path $AnomalyRoot 'Tools\anomaly-plugin.exe'
if (!(Test-Path (Join-Path $sdk 'anomaly\sdk\cpp.hpp')) -or !(Test-Path $validator)) {
    throw "找不到 Anomaly SDK 或打包工具：$AnomalyRoot"
}
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
if (!(Test-Path $vswhere)) { throw '需要 Visual Studio C++ x64 Build Tools' }
$vs = & $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw '需要 Visual Studio C++ x64 Build Tools' }
Import-Module (Join-Path $vs 'Common7\Tools\Microsoft.VisualStudio.DevShell.dll')
Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=x64 -host_arch=x64' | Out-Null

$dist = Join-Path $PSScriptRoot 'dist'
$packed = Join-Path $dist 'packed'
New-Item -ItemType Directory -Path $packed -Force | Out-Null
$plugins = @(
    @{ source = 'trainer'; file = 'launcher.cpp'; package = 'NTEBalatroLikeTrainer' },
    @{ source = 'collector'; file = 'collector.cpp'; package = 'NTEBalatroLikeCollector' }
)
foreach ($plugin in $plugins) {
    $src = Join-Path $PSScriptRoot "execution\$($plugin.source)"
    $package = Join-Path $dist $plugin.package
    $obj = Join-Path $dist "obj\$($plugin.source)"
    New-Item -ItemType Directory -Path $package -Force | Out-Null
    New-Item -ItemType Directory -Path $obj -Force | Out-Null
    Push-Location $obj
    try {
        & cl.exe /nologo /LD /EHsc /O2 /MT /std:c++20 /utf-8 /D_CRT_SECURE_NO_WARNINGS "/I$sdk" (Join-Path $src $plugin.file) /link "/OUT:$obj\plugin.dll"
        if ($LASTEXITCODE) { throw "编译失败：$($plugin.package)" }
        Copy-Item (Join-Path $obj 'plugin.dll') -Destination $package -Force
        Copy-Item (Join-Path $src 'manifest.json') -Destination $package -Force
        Copy-Item (Join-Path $PSScriptRoot 'LICENSE') -Destination $package -Force
        & $validator validate $package
        if ($LASTEXITCODE) { throw "清单不通过：$($plugin.package)" }
        & $validator pack $package --output $packed
        if ($LASTEXITCODE) { throw "Anomaly 打包失败：$($plugin.package)" }
    } finally {
        Pop-Location
    }
}

$bootstrap = Join-Path $PSScriptRoot 'execution\trainer\desktop_bootstrap.cpp'
Push-Location (Join-Path $dist 'obj\trainer')
try {
    & cl.exe /nologo /EHsc /O2 /MT /std:c++20 /utf-8 "/I$sdk" $bootstrap /link user32.lib "/OUT:$dist\desktop-bootstrap.exe"
    if ($LASTEXITCODE) { throw '桌面启动器编译失败' }
} finally {
    Pop-Location
}
