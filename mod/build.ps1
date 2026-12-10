param(
    [string]$McVersion = "1.20.1",
    [switch]$Test,
    [switch]$Install,
    # 可选：直接指定编译 classpath（分号分隔）；不填则自动探测同级目录
    [string]$ClassPath = "",
    # 可选：-Install 的目标 mods 目录；不填则只构建不复制
    [string]$ModsDir = "",
    # 可选：跑 -Test 时用的 KiraAI python（不填则用 PATH 里的 python）
    [string]$KiraPython = ""
)

# Build the kiramc Forge mod.
#   .\build.ps1
#   .\build.ps1 -Test
#   .\build.ps1 -Install
#
# The compile classpath is auto-discovered next to this script (a folder holding
# "cp\mcsrg.jar" plus a "libs\*.jar" set), or passed with -ClassPath. Adding another MC version:
#   1) create src\vX_Y and res\vX_Y by porting src\v1_20_1 (SRG method names + event types);
#   2) add a row to $VersionMap with that version's classpath / mods dir;
#   3) always confirm SRG names with javap for that version, never guess.

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot

# --- locate the SRG/Forge jars relative to this script (no non-ASCII literals) ---
$parentRoot = Split-Path $root -Parent
$cpDir = Join-Path $parentRoot "_naihuregen2\cp"
$libsDir = Join-Path $parentRoot "_apophase_build\libs"
if (-not (Test-Path (Join-Path $cpDir "mcsrg.jar"))) {
    $found = Get-ChildItem -Path $parentRoot -Recurse -Filter mcsrg.jar -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $found) { throw "cannot find mcsrg.jar next to the build folder" }
    $cpDir = $found.DirectoryName
}
if (-not (Test-Path $libsDir)) {
    $found = Get-ChildItem -Path $parentRoot -Recurse -Filter "forge-*-universal.jar" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $found) { throw "cannot find the Forge jars next to the build folder" }
    $libsDir = $found.DirectoryName
}
Write-Host ("classpath roots: " + $cpDir + " ; " + $libsDir)

$VersionMap = @{
    "1.20.1" = @{
        Src      = "v1_20_1"
        Res      = "v1_20_1"
        ExtraCp  = @()
        ModsDir  = ""
        Artifact = "kiramc-forge-1.20.1-1.2.0.jar"
    }
}

if (-not $VersionMap.ContainsKey($McVersion)) {
    throw "unsupported Minecraft version: $McVersion"
}
$target = $VersionMap[$McVersion]

$jarPaths = New-Object System.Collections.Generic.List[string]
foreach ($pattern in @((Join-Path $cpDir "*.jar"), (Join-Path $libsDir "*.jar"))) {
    Get-ChildItem -Path $pattern -ErrorAction SilentlyContinue | ForEach-Object { $jarPaths.Add($_.FullName) }
}
foreach ($pattern in $target.ExtraCp) {
    Get-ChildItem -Path $pattern -ErrorAction SilentlyContinue | ForEach-Object { $jarPaths.Add($_.FullName) }
}
$unique = $jarPaths | Select-Object -Unique
$cp = ($unique -join ';')
Write-Host ("classpath jars: " + $unique.Count)

$outDir = Join-Path $root "out"
$distDir = Join-Path $root "dist"
$stageDir = Join-Path $root "stage"
$testOut = Join-Path $root "out-test"

foreach ($dir in @($outDir, $distDir, $stageDir)) {
    if (Test-Path $dir) { Remove-Item -Recurse -Force $dir }
    New-Item -ItemType Directory -Path $dir | Out-Null
}

$sources = @()
$sources += Get-ChildItem -Path (Join-Path $root "src\common") -Recurse -Filter *.java | ForEach-Object { $_.FullName }
$sources += Get-ChildItem -Path (Join-Path $root ("src\" + $target.Src)) -Recurse -Filter *.java | ForEach-Object { $_.FullName }
Write-Host ("sources: " + $sources.Count)

& javac -encoding UTF-8 -source 17 -target 17 -nowarn -d $outDir -cp $cp $sources
if ($LASTEXITCODE -ne 0) { throw "javac failed" }

Copy-Item -Path (Join-Path $outDir "*") -Destination $stageDir -Recurse -Force
$resDir = Join-Path $root ("res\" + $target.Res)
Copy-Item -Path (Join-Path $resDir "*") -Destination $stageDir -Recurse -Force
New-Item -ItemType Directory -Path (Join-Path $stageDir "META-INF") -Force | Out-Null
Copy-Item -Path (Join-Path $resDir "MANIFEST.MF") -Destination (Join-Path $stageDir "META-INF\MANIFEST.MF") -Force

$artifact = Join-Path $distDir $target.Artifact
& jar --create --file $artifact -C $stageDir .
if ($LASTEXITCODE -ne 0) { throw "jar failed" }

$info = Get-Item $artifact
$hash = (Get-FileHash -Path $artifact -Algorithm SHA256).Hash
Write-Host ("built : " + $info.FullName)
Write-Host ("size  : " + $info.Length + " bytes")
Write-Host ("sha256: " + $hash)

if ($Install) {
    $modsDir = if ($ModsDir) { $ModsDir } else { $target.ModsDir }
    if (-not $modsDir) { throw "pass -ModsDir \"<game>\\.minecraft\\versions\\<ver>\\mods\" for -Install" }
    if (-not (Test-Path $modsDir)) { New-Item -ItemType Directory -Path $modsDir -Force | Out-Null }
    $dest = Join-Path $modsDir $target.Artifact
    Copy-Item -Path $artifact -Destination $dest -Force
    Write-Host ("installed: " + $dest)
}

if ($Test) {
    Write-Host ""
    Write-Host "=== HTTP smoke test ==="
    if (Test-Path $testOut) { Remove-Item -Recurse -Force $testOut }
    New-Item -ItemType Directory -Path $testOut | Out-Null
    $testCp = $cp + ";" + $outDir
    & javac -encoding UTF-8 -source 17 -target 17 -nowarn -d $testOut -cp $testCp (Join-Path $root "test\TestHttp.java")
    if ($LASTEXITCODE -ne 0) { throw "test compile failed" }

    $python = if ($KiraPython) { $KiraPython } else { "python" }
    $port = 18766
    $arguments = @((Join-Path $root "test\FakeServer.py"), "$port")
    $server = Start-Process -FilePath $python -ArgumentList $arguments -PassThru -WindowStyle Hidden
    try {
        Start-Sleep -Milliseconds 1200
        & java -cp "$testOut;$outDir;$cp" TestHttp 127.0.0.1 $port
        if ($LASTEXITCODE -ne 0) { throw "smoke test failed" }
    }
    finally {
        if ($server -and -not $server.HasExited) {
            Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue
        }
    }
}
