$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$env:PYTHONDONTWRITEBYTECODE = '1'
$root = $PSScriptRoot
$runtime = Join-Path $root 'runtime'
$stage = Join-Path $runtime '.setup'
$python = Join-Path $runtime 'python\python.exe'
$lock = $null

function Remove-SetupDirectory([string]$Path) {
    $resolved = [IO.Path]::GetFullPath($Path)
    if (-not $resolved.StartsWith($runtime + '\', [StringComparison]::OrdinalIgnoreCase)) {
        throw "Недопустимый путь очистки: $resolved"
    }
    if (Test-Path -LiteralPath $resolved) {
        Remove-Item -LiteralPath $resolved -Recurse
    }
}

function Get-Archive($Component, [string]$Name) {
    $file = Join-Path $stage "$Name.zip"
    Write-Host "Скачивается $Name $($Component.version)..."
    Write-Host "  $($Component.url)"
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $Component.url -OutFile $file -TimeoutSec 600
            $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
            if ($hash -ne $Component.sha256) {
                throw "Контрольная сумма $Name не совпала. Файл не будет использован."
            }
            return $file
        } catch {
            if ($attempt -eq 3) { throw }
            Write-Host "Загрузка не завершена; повтор $($attempt + 1) из 3."
        }
    }
}

function Install-Component([string]$Name, $Component, [string]$Executable) {
    $destination = Join-Path $runtime $Name
    $stamp = Join-Path $destination '.source.sha256'
    if ((Test-Path -LiteralPath (Join-Path $destination $Executable)) -and
        (Test-Path -LiteralPath $stamp) -and
        ((Get-Content -LiteralPath $stamp -Raw).Trim() -eq $Component.sha256)) {
        return
    }
    $archive = Get-Archive $Component $Name
    $unpacked = Join-Path $stage $Name
    Write-Host "Распаковывается $Name..."
    Expand-Archive -LiteralPath $archive -DestinationPath $unpacked
    $source = $unpacked
    if ($Component.folder) { $source = Join-Path $unpacked $Component.folder }
    if (-not (Test-Path -LiteralPath (Join-Path $source $Executable))) {
        throw "В архиве $Name отсутствует $Executable."
    }
    Remove-SetupDirectory $destination
    # Both paths are fixed subdirectories of this application's runtime.
    Move-Item -LiteralPath $source -Destination $destination
    [IO.File]::WriteAllText($stamp, $Component.sha256)
}

try {
    if (-not [Environment]::Is64BitOperatingSystem -or
        ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64' -and $env:PROCESSOR_ARCHITEW6432 -ne 'AMD64')) {
        throw 'Эта сборка предназначена для Windows 10/11 x64.'
    }
    New-Item -ItemType Directory -Path $runtime -Force | Out-Null
    try {
        $lock = [IO.File]::Open((Join-Path $runtime 'setup.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    } catch {
        throw 'Подготовка компонентов уже запущена в другом окне. Дождитесь её завершения.'
    }
    $manifestPath = Join-Path $root 'dependencies.json'
    $requirements = Join-Path $root 'requirements.txt'
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $fingerprint = ((Get-FileHash -LiteralPath $manifestPath).Hash +
                    (Get-FileHash -LiteralPath $requirements).Hash +
                    (Get-FileHash -LiteralPath $PSCommandPath).Hash)
    $ready = Join-Path $runtime 'ready.sha256'
    $files = @($python, (Join-Path $runtime 'ffmpeg\bin\ffmpeg.exe'),
               (Join-Path $runtime 'ffmpeg\bin\ffprobe.exe'), (Join-Path $runtime 'deno\deno.exe'))
    $complete = @($files | Where-Object { -not (Test-Path -LiteralPath $_) }).Count -eq 0
    $imports = "import ssl, nicegui, yt_dlp, yt_dlp_ejs, download_manager, browser_capture, playwright.sync_api; assert browser_capture.browser_installed(); from importlib.metadata import version; print('NiceGUI ' + version('nicegui') + '; yt-dlp ' + version('yt-dlp'))"
    New-Item -ItemType Directory -Path (Join-Path $runtime 'temp') -Force | Out-Null
    if ($complete -and (Test-Path -LiteralPath $ready) -and
        ((Get-Content -LiteralPath $ready -Raw).Trim() -eq $fingerprint)) {
        & $python -B -X utf8 -c $imports
        if ($LASTEXITCODE -eq 0) {
            Write-Host 'Компоненты готовы. Повторное скачивание не требуется.'
            exit 0
        }
    }

    Remove-SetupDirectory $stage
    New-Item -ItemType Directory -Path $stage | Out-Null
    Write-Host 'Первый запуск или изменение зависимостей: подготовка компонентов.'
    Write-Host 'Нужен интернет. Все компоненты сохраняются в папку runtime рядом с программой.'
    Install-Component 'python' $manifest.python 'python.exe'
    $pythonRoot = Join-Path $runtime 'python'
    $sitePackages = Join-Path $pythonRoot 'Lib\site-packages'
    New-Item -ItemType Directory -Path $sitePackages -Force | Out-Null
    $pth = @(Get-ChildItem -LiteralPath $pythonRoot -Filter 'python*._pth')
    if ($pth.Count -ne 1) { throw 'Не найден файл путей встроенного Python.' }
    $stdlib = (Get-ChildItem -LiteralPath $pythonRoot -Filter 'python*.zip').Name
    [IO.File]::WriteAllText($pth[0].FullName, "$stdlib`n.`nLib\site-packages`n..\..`nimport site`n", [Text.Encoding]::ASCII)

    $pipArchive = Get-Archive $manifest.pip 'pip'
    & $python -B -X utf8 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])' $pipArchive $sitePackages
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось подготовить pip.' }
    $env:TEMP = $stage
    $env:TMP = $stage
    Write-Host 'Устанавливаются NiceGUI, yt-dlp, yt-dlp-ejs, Playwright и их зависимости...'
    & $python -B -X utf8 -m pip --isolated install --disable-pip-version-check --no-cache-dir --no-compile --no-warn-script-location --only-binary=:all: --upgrade --target $sitePackages -r $requirements
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить библиотеки Python.' }
    & $python -B -X utf8 (Join-Path $root 'browser_capture.py') --install-browser
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось подготовить Chromium.' }
    Install-Component 'ffmpeg' $manifest.ffmpeg 'bin\ffmpeg.exe'
    Install-Component 'deno' $manifest.deno 'deno.exe'

    Write-Host 'Проверяются установленные компоненты...'
    & $python -B -X utf8 -c $imports
    if ($LASTEXITCODE -ne 0) { throw 'Проверка библиотек Python не пройдена.' }
    & $python --version
    $versionOutput = & (Join-Path $runtime 'ffmpeg\bin\ffmpeg.exe') -version
    if ($LASTEXITCODE -ne 0) { throw 'FFmpeg не запускается.' }
    Write-Host $versionOutput[0]
    $versionOutput = & (Join-Path $runtime 'ffmpeg\bin\ffprobe.exe') -version
    if ($LASTEXITCODE -ne 0) { throw 'ffprobe не запускается.' }
    Write-Host $versionOutput[0]
    & (Join-Path $runtime 'deno\deno.exe') --version
    if ($LASTEXITCODE -ne 0) { throw 'Deno не запускается.' }
    [IO.File]::WriteAllText($ready, $fingerprint)
    Write-Host 'Подготовка завершена.'
} catch {
    Write-Host "ОШИБКА: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
} finally {
    if ($null -ne $lock) {
        try { Remove-SetupDirectory $stage } finally { $lock.Dispose() }
    }
}
