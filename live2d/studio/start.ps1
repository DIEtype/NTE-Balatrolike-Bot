param([string]$CubismRoot = $env:CUBISM_STUDIO, [int]$Port = 18863, [switch]$NoBrowser)
$ErrorActionPreference = 'Stop'
if (!$CubismRoot) { throw '请通过 -CubismRoot 或 CUBISM_STUDIO 指定 Cubism Editor 的安装目录。' }
$java = Join-Path $CubismRoot 'app\jre\bin\java.exe'
$core = Join-Path $CubismRoot 'app\lib\Live2DCubismCore.jar'
$lib = Join-Path $CubismRoot 'app\dll64'
if (!(Test-Path $java) -or !(Test-Path $core)) { throw "找不到 Cubism Editor：$CubismRoot" }
Push-Location $PSScriptRoot
try {
    $argsForViewer = @($Port)
    if (!$NoBrowser) { $argsForViewer += '--open' }
    if (!(Test-Path 'viewer/StudioServer.class')) { throw '请先按 Live2D 说明编译 StudioServer.java' }
    & $java "-Djava.library.path=$lib" -cp "viewer;$core" StudioServer @argsForViewer
    if ($LASTEXITCODE) { exit $LASTEXITCODE }
} finally {
    Pop-Location
}
