<#
.SYNOPSIS
    Build a zero-Python Windows portable ZIP (`dist/FreefallPilot-v<ver>-win64.zip`)
    and Python Wheel (`dist/freefall_pilot-<ver>-py3-none-any.whl`).

.DESCRIPTION
    Packages `pilot/tray.py` with PyInstaller (--onedir --windowed) so end users can
    unzip and double-click `FreefallPilot.exe` on any Windows 10/11 PC without installing
    Python or touching a terminal. Automatically bundles `dist/freefall-pilot.apk` if present.
#>
param(
    [switch]$SkipWheel
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$Py = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $Py)) {
    $Py = (Get-Command python -ErrorAction Stop).Source
}

$Version = (& $Py -c "import pilot; print(pilot.__version__)").Trim()
if (-not $Version) { throw "Failed to read pilot.__version__" }
Write-Host "=== Building Freefall Pilot Portable Bundle v$Version ===" -ForegroundColor Cyan

# 1) Export multi-res .ico icon
$BuildDir = Join-Path $RepoRoot "build\portable"
$IcoPath = Join-Path $BuildDir "freefall-pilot.ico"
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null
& $Py -m pilot.tray --export-ico $IcoPath
if ($LASTEXITCODE -ne 0) { throw "Failed to export .ico" }

# 2) Build --onedir --windowed EXE via PyInstaller
$PyDist = Join-Path $BuildDir "pyinstaller-dist"
$PyWork = Join-Path $BuildDir "pyinstaller-work"
if (Test-Path $PyDist) { Remove-Item $PyDist -Recurse -Force }
if (Test-Path $PyWork) { Remove-Item $PyWork -Recurse -Force }

$WebSrc = Join-Path $RepoRoot "pilot\web"
$TrayEntry = Join-Path $RepoRoot "pilot\tray.py"

$PyInstallerArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--onedir",
    "--windowed",
    "--name", "FreefallPilot",
    "--icon", $IcoPath,
    "--distpath", $PyDist,
    "--workpath", $PyWork,
    "--specpath", $BuildDir,
    "--add-data", "$WebSrc;pilot\web",
    "--collect-submodules", "pilot",
    "--collect-submodules", "uvicorn",
    "--collect-submodules", "fastapi",
    "--collect-submodules", "starlette",
    "--collect-submodules", "websockets",
    "--collect-all", "edge_tts",
    "--collect-all", "aiohttp",
    "--collect-all", "certifi",
    "--hidden-import", "edge_tts",
    "--hidden-import", "aiosignal",
    "--hidden-import", "aiohappyeyeballs",
    "--collect-submodules", "pystray",
    "--collect-all", "webview",
    "--collect-all", "pythonnet",
    "--collect-all", "clr_loader",
    "--hidden-import", "PIL._tkinter_finder",
    "--hidden-import", "tkinter",
    "--hidden-import", "tkinter.filedialog",
    $TrayEntry
)

& $Py @PyInstallerArgs
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed" }

# 3) Stage portable folder with EXE + bundled Android APK + plain-language quickstart
$BundleName = "FreefallPilot-v$Version-win64"
$StageDir = Join-Path $BuildDir $BundleName
if (Test-Path $StageDir) { Remove-Item $StageDir -Recurse -Force }
Copy-Item (Join-Path $PyDist "FreefallPilot") $StageDir -Recurse

$ApkSrc = Join-Path $RepoRoot "dist\freefall-pilot.apk"
$ApkMeta = Join-Path $RepoRoot "dist\freefall-pilot.apk.json"
if (Test-Path $ApkSrc) {
    Copy-Item $ApkSrc (Join-Path $StageDir "freefall-pilot.apk") -Force
    if (Test-Path $ApkMeta) {
        Copy-Item $ApkMeta (Join-Path $StageDir "freefall-pilot.apk.json") -Force
    }
    Write-Host "  Bundled Android APK into portable folder." -ForegroundColor Green
} else {
    Write-Warning "dist\freefall-pilot.apk not found; portable ZIP will use Web PWA fallback."
}

$QuickStart = @"
================================================
  掌舵 · Freefall Pilot v$Version（Windows 绿色便携版）
================================================

无需安装 Python，无需敲任何命令行，3 步即可用手机控制你自己的电脑：

【第 1 步】启动电脑端
  1. 请先将整个压缩包完整解压到任意文件夹（不要在压缩软件里直接双击）。
  2. 双击运行 FreefallPilot.exe。
     - 若 Windows 提示“保护你的电脑”，点击「更多信息」→「仍要运行」。
     - 若防火墙弹窗询问网络访问，勾选「专用网络（家庭 Wi-Fi）」并点「允许访问」。
  3. 启动后会自动弹出「掌舵 · 桌面控制台」独立应用窗口（不再乱跳浏览器！），同时驻留右下角小帆船托盘；
     点击窗口右上角关闭会最小化到托盘继续保持手机连接，双击托盘或桌面图标即可随时重新打开主界面。

【第 2 步】连接你的手机（电脑与手机连同一个 Wi-Fi）
  - Android 手机（推荐，体验最好）：
    用手机浏览器扫描配对网页中「0. 安装 Android 原生 App」的二维码直接下载并安装，
    打开 App 后点「扫码连接」，扫描「1. 手机扫码配对」二维码即可连上你自己的电脑。
  - iPhone / 免安装方案：
    直接用手机自带浏览器扫描「1. 手机扫码配对」二维码即可使用网页版驾驶舱。

【第 3 步】常用操作
  - 看屏与控屏：25 FPS 实时看屏、触控板（支持精细/标准/快速）、WASD 像素精调与键盘模式、传文件。
  - 急停安全：随时点右上角红色「急停」或通知栏急停，立即封锁电脑输入。
  - 设置 PIN / 工作目录：可直接在配对网页或右键托盘图标进行设置。
  - 隐私说明：所有画面、配置与令牌只保存在你自己的电脑本地，不经过任何第三方服务器。
  - 交互桌面前提：Windows 锁屏界面或休眠状态无法抓屏与操控。

卸载方式：右键托盘图标「退出掌舵」，删除本文件夹即可。
（如需清空本机配置与历史记录，再删除 %USERPROFILE%\.freefall-pilot 目录。）
"@

[System.IO.File]::WriteAllText((Join-Path $StageDir "使用说明.txt"), $QuickStart, (New-Object System.Text.UTF8Encoding $false))

# 4) Zip to dist/FreefallPilot-v<ver>-win64.zip
$DistDir = Join-Path $RepoRoot "dist"
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null
$ZipPath = Join-Path $DistDir "$BundleName.zip"
if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
Compress-Archive -Path $StageDir -DestinationPath $ZipPath -CompressionLevel Optimal

$ZipHash = (Get-FileHash $ZipPath -Algorithm SHA256).Hash.ToLower()
$ZipSizeMb = [Math]::Round((Get-Item $ZipPath).Length / 1MB, 2)
Write-Host ""
Write-Host "Portable ZIP built successfully:" -ForegroundColor Green
Write-Host "  Path   : $ZipPath"
Write-Host "  Size   : $ZipSizeMb MB"
Write-Host "  SHA256 : $ZipHash"

# 4b) Generate dist/latest.json manifest for GitHub Releases cloud OTA
$ApkFile = Get-Item (Join-Path $DistDir "freefall-pilot.apk") -ErrorAction SilentlyContinue
$GradleText = Get-Content (Join-Path $RepoRoot "android\app\build.gradle.kts") -Raw
$VerCodeMatch = [regex]::Match($GradleText, 'versionCode\s*=\s*(\d+)')
$ApkCode = if ($VerCodeMatch.Success) { [int]$VerCodeMatch.Groups[1].Value } else { 0 }
$LatestObj = [ordered]@{
    version      = $Version
    version_code = $ApkCode
    tag          = "v$Version"
    repo         = "regret-1029/freefall-pilot"
    published_at = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    apk          = if ($ApkFile) {
        [ordered]@{
            name       = $ApkFile.Name
            size_bytes = $ApkFile.Length
            size_mb    = [Math]::Round($ApkFile.Length / 1MB, 2)
            sha256     = (Get-FileHash $ApkFile.FullName -Algorithm SHA256).Hash.ToLower()
        }
    } else { $null }
    win_zip      = [ordered]@{
        name       = (Split-Path -Leaf $ZipPath)
        size_bytes = (Get-Item $ZipPath).Length
        size_mb    = $ZipSizeMb
        sha256     = $ZipHash
    }
}
[System.IO.File]::WriteAllText((Join-Path $DistDir "latest.json"), (($LatestObj | ConvertTo-Json -Depth 4) + "`n"), (New-Object System.Text.UTF8Encoding $false))

# 5) Optionally also build Python wheel into dist/
if (-not $SkipWheel) {
    $UvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($UvCmd) {
        & $UvCmd.Source build --wheel --out-dir $DistDir
    } else {
        & $Py -m build --wheel --outdir $DistDir
    }
}
