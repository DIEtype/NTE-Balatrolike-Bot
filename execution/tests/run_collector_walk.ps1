param([string]$SdkRoot)
# Builds and runs the offline reflection-walk test against a synthetic UE image.
# It never loads the game or any plugin.
$ErrorActionPreference='Stop'
if (!$SdkRoot -and $env:ANOMALY_ROOT) { $SdkRoot = Join-Path $env:ANOMALY_ROOT 'SDK' }
if (!$SdkRoot) { $SdkRoot = Read-Host 'Anomaly SDK directory' }
if (!$SdkRoot) { throw 'Specify the Anomaly SDK directory' }
$SdkRoot = [IO.Path]::GetFullPath($SdkRoot)
$vswhere=Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio\Installer\vswhere.exe'
$vs=& $vswhere -latest -products '*' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (!$vs) { throw 'MSVC x64 build tools missing' }
Import-Module (Join-Path $vs 'Common7\Tools\Microsoft.VisualStudio.DevShell.dll')
Enter-VsDevShell -VsInstallPath $vs -SkipAutomaticLocation -DevCmdArguments '-arch=x64 -host_arch=x64' | Out-Null
$object=Join-Path ([IO.Path]::GetTempPath()) ('balatro-walk-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $object | Out-Null
Push-Location $object
try {
    & cl.exe /nologo /EHsc /O2 /MT /std:c++20 /utf-8 /W4 /D_CRT_SECURE_NO_WARNINGS ("/I"+(Join-Path $SdkRoot 'include')) (Join-Path $PSScriptRoot 'test_collector.cpp') /Fe:collector-walk.exe
    if ($LASTEXITCODE) { throw 'Reflection walk test failed to compile' }
    & (Join-Path $object 'collector-walk.exe')
    if ($LASTEXITCODE) { throw 'Reflection walk assertions failed' }
} finally { Pop-Location }
