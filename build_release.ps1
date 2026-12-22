# Сборка Gammadrilon: портативная (onedir + zip) и релизная (onefile exe).
$ErrorActionPreference = "Stop"
$projectRoot = $PSScriptRoot

# PyInstaller/Qt на Windows теряют кириллицу в пути к PyQt5 (QLibraryInfo
# отдаёт «D:/?laude/...» и не находит плагины). Сборка из ASCII-корня — через
# временный subst-диск на тот же каталог; артефакты остаются в обычном dist.
if ($projectRoot -match '[^\x00-\x7F]') {
    $asciiDrive = $null
    foreach ($letter in @('Z', 'Y', 'X', 'W', 'V', 'U')) {
        if (-not (Test-Path ("{0}:\" -f $letter))) { $asciiDrive = $letter; break }
    }
    if (-not $asciiDrive) { throw "Нет свободной буквы диска для ASCII-пути сборки" }
    $subst = Join-Path $env:SystemRoot "System32\subst.exe"
    & $subst ("{0}:" -f $asciiDrive) $projectRoot
    if ($LASTEXITCODE -ne 0) { throw "subst не смонтировал ASCII-путь для сборки" }
    $code = 1
    try {
        $shell = Join-Path $PSHOME "powershell.exe"
        $script = Join-Path ("{0}:\" -f $asciiDrive) "build_release.ps1"
        & $shell -NoProfile -ExecutionPolicy Bypass -File $script
        $code = $LASTEXITCODE
    } finally {
        & $subst ("{0}:" -f $asciiDrive) /D | Out-Null
    }
    exit $code
}

Set-Location $projectRoot

$py = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    throw "Не найден venv: $py"
}

# Версия берётся из единственного источника — APP_VERSION в main.py.
$mainSource = Get-Content (Join-Path $projectRoot "main.py") -Raw -Encoding UTF8
if ($mainSource -notmatch 'APP_VERSION\s*=\s*"([^"]+)"') {
    throw "В main.py не найден APP_VERSION"
}
$appVersion = $Matches[1]
Write-Host "Версия: $appVersion" -ForegroundColor Cyan

# Номер сборки считается один раз до обеих сборок: один и тот же build id
# попадает в onedir exe, onefile exe, zip и установщик. Проверяется после
# сборки, чтобы «свежий exe» не оказался от прошлого состояния.
$buildInfoJson = Join-Path $projectRoot "build\build_info.json"
& $py tools/make_build_info.py $buildInfoJson
if ($LASTEXITCODE -ne 0) { throw "Не сгенерирован build_info.json" }
$buildState = Get-Content -LiteralPath $buildInfoJson -Raw -Encoding UTF8 | ConvertFrom-Json
$buildId = [string]$buildState.build_id
if ([string]::IsNullOrWhiteSpace($buildId)) { throw "build_info.json без build_id" }
Write-Host "Номер сборки: $buildId" -ForegroundColor Cyan

# Метаданные exe: без них «Свойства → Подробно» пустые, а SmartScreen и
# антивирусы смотрят на версию файла как на признак живой сборки.
& $py tools/make_version_info.py
if ($LASTEXITCODE -ne 0) { throw "Метаданные версии не сгенерированы" }
# Хелпер датчиков: C# + LibreHardwareMonitor. Собирается тут же, чтобы exe в
# vendor/lhm не мог разойтись с исходником.
Write-Host "== Хелпер датчиков (C#) ==" -ForegroundColor Cyan
# csc ищем, а не прописываем путём: номер версии .NET в тексте сборки
# ломает проверку «версия живёт только в APP_VERSION» (tests/test_meta.py).
$csc = (Get-ChildItem (Join-Path $env:WINDIR "Microsoft.NET/Framework64") -Filter csc.exe -Recurse -ErrorAction SilentlyContinue |
    Sort-Object FullName -Descending | Select-Object -First 1).FullName
$sensorSrc = Join-Path $projectRoot "sensors\GammadrilonSensors.cs"
$sensorOut = Join-Path $projectRoot "vendor/lhm\GammadrilonSensors.exe"
$sensorLib = Join-Path $projectRoot "vendor/lhm\LibreHardwareMonitorLib.dll"
if (-not (Test-Path $csc)) { throw "Не найден csc.exe (нужен .NET Framework 4.x)" }
if (-not (Test-Path $sensorSrc)) { throw "Не найден $sensorSrc" }
& $csc /nologo /target:exe /platform:x64 "/out:$sensorOut" "/r:$sensorLib" $sensorSrc
if ($LASTEXITCODE -ne 0) { throw "Хелпер датчиков не собрался" }

Write-Host "== Портативная сборка (onedir) ==" -ForegroundColor Cyan
& $py -m PyInstaller --clean --noconfirm Gammadrilon.spec
if ($LASTEXITCODE -ne 0) { throw "Сборка onedir завершилась с ошибкой" }

Write-Host "== Релизная сборка (onefile) ==" -ForegroundColor Cyan
& $py -m PyInstaller --clean --noconfirm Gammadrilon-onefile.spec
if ($LASTEXITCODE -ne 0) { throw "Сборка onefile завершилась с ошибкой" }

$portableDir = Join-Path $projectRoot "dist\Gammadrilon"
foreach ($extra in @("icon.ico", "README.md", "LICENSE")) {
    Copy-Item (Join-Path $projectRoot $extra) (Join-Path $portableDir $extra) -Force
}
Copy-Item -LiteralPath $buildInfoJson -Destination (Join-Path $portableDir "build_info.json") -Force

$zip = Join-Path $projectRoot "dist\Gammadrilon-portable.zip"
if (Test-Path $zip) { Remove-Item $zip -Force }

# Пакуем tar.exe (bsdtar, есть в Windows 10 1803+), а не Compress-Archive:
# тот падает, если антивирус или индексатор на секунду придержал свежескопированный
# файл (см. README, раздел «Сборка»).
$tar = Join-Path $env:SystemRoot "System32\tar.exe"
if (-not (Test-Path $tar)) { throw "Не найден tar.exe: $tar (нужен Windows 10 1803+)" }

& $tar -a -c -f $zip -C (Join-Path $projectRoot "dist") "Gammadrilon"
if ($LASTEXITCODE -ne 0) { throw "Упаковка zip не удалась (tar exit $LASTEXITCODE)" }

# Пустой или недособранный zip на релизе выглядел бы как «скачал и не работает».
if (-not ((& $tar -tf $zip) -match 'Gammadrilon/Gammadrilon\.exe$')) {
    throw "В zip нет Gammadrilon/Gammadrilon.exe - архив битый"
}

$exe = Join-Path $projectRoot "dist\Gammadrilon.exe"

# однофайловая сборка PyInstaller кладёт прямо в dist\Gammadrilon.exe
$onefileExe = $exe
$portableExe = Join-Path $portableDir "Gammadrilon.exe"
if (-not (Test-Path $exe)) { throw "Не найден релизный exe: $exe" }
if (-not (Test-Path $portableExe)) { throw "Не найден портативный exe: $portableExe" }

function Get-ExeBuildId {
    param([string]$PathToExe, [string]$Title)
    $report = Join-Path ([System.IO.Path]::GetTempPath()) (
        "Gammadrilon-buildid-" + [guid]::NewGuid().ToString("N") + ".txt")
    try {
        $proc = New-Object System.Diagnostics.Process
        try {
            $si = New-Object System.Diagnostics.ProcessStartInfo
            $si.FileName = $PathToExe
            $si.Arguments = "--build-id-file `"$report`""
            $si.UseShellExecute = $false
            $si.CreateNoWindow = $true
            $proc.StartInfo = $si
            $null = $proc.Start()
            if (-not $proc.WaitForExit(60000)) {
                try { $proc.Kill() } catch { }
                throw "exe $Title не ответил номером сборки за 60 с"
            }
            if ($proc.ExitCode -ne 0) {
                throw "exe $Title вернул код $($proc.ExitCode) на --build-id"
            }
        } finally {
            $proc.Dispose()
        }
        if (-not (Test-Path -LiteralPath $report)) {
            throw "exe $Title не записал номер сборки"
        }
        $value = (Get-Content -LiteralPath $report -Raw -Encoding UTF8).Trim()
        if ([string]::IsNullOrWhiteSpace($value)) { throw "exe $Title сообщил пустой номер сборки" }
        return $value
    } finally {
        Remove-Item -LiteralPath $report -Force -ErrorAction SilentlyContinue
    }
}

$portableBuildId = Get-ExeBuildId -PathToExe $portableExe -Title "portable"
$onefileBuildId = Get-ExeBuildId -PathToExe $onefileExe -Title "onefile"
if ($portableBuildId -ne $buildId -or $onefileBuildId -ne $buildId) {
    throw ("Номер сборки разошёлся: build_info.json={0}, portable={1}, onefile={2}" -f `
        $buildId, $portableBuildId, $onefileBuildId)
}
Write-Host "Номер сборки подтверждён в exe: $buildId" -ForegroundColor Cyan

$sizeMb = [math]::Round((Get-Item $exe).Length / 1MB, 1)
$zipMb = [math]::Round((Get-Item $zip).Length / 1MB, 1)

# Самопроверка собранных exe: тот же набор проверок, что видит пользователь
# в «Диагностике». Провал здесь — стоп релиза, а не «потом посмотрим».
# Проверяются ОБА файла: onefile распаковывается в %TEMP% и ломается там, где
# onedir работает (кириллица в профиле, антивирус) — это отдельный риск.
# Через .NET Process, а не Start-Process: у Start-Process -PassThru с редиректом
# ExitCode остаётся $null (проверено дважды), а `-ne 0` на пустоте — это провал.
function Invoke-SelfTest {
    param([string]$PathToExe, [string]$Title)
    Write-Host "== Самопроверка: $Title ==" -ForegroundColor Cyan
    $tempRoot = Get-Item -LiteralPath ([System.IO.Path]::GetTempPath())
    $profile = New-Item -ItemType Directory -Path (
        Join-Path $tempRoot.FullName ("Gammadrilon-selftest-" + [guid]::NewGuid().ToString("N")))
    $reportPath = Join-Path $profile.FullName "report.txt"

    $proc = New-Object System.Diagnostics.Process
    try {
        $si = New-Object System.Diagnostics.ProcessStartInfo
        $si.FileName = $PathToExe
        $si.Arguments = "--selftest"
        $si.WorkingDirectory = $profile.FullName
        $si.UseShellExecute = $false
        $si.RedirectStandardOutput = $true
        $si.RedirectStandardError = $true
        $si.CreateNoWindow = $true
        $si.StandardOutputEncoding = [System.Text.Encoding]::UTF8
        # onefile распаковывается в отдельный TEMP, обе проверки читают пустой профиль.
        foreach ($name in @("APPDATA", "LOCALAPPDATA", "ProgramData", "USERPROFILE", "TEMP", "TMP")) {
            $dir = New-Item -ItemType Directory -Path (Join-Path $profile.FullName $name)
            $si.EnvironmentVariables[$name] = $dir.FullName
        }
        $si.EnvironmentVariables["GD_PORTABLE"] = "0"
        $si.EnvironmentVariables["GD_QUIET"] = "1"
        $si.EnvironmentVariables["GD_SELFTEST_REPORT"] = $reportPath
        $si.EnvironmentVariables.Remove("GD_BOOT_LOG")
        $proc.StartInfo = $si
        $null = $proc.Start()
        $out = $proc.StandardOutput.ReadToEndAsync()
        $err = $proc.StandardError.ReadToEndAsync()
        if (-not $proc.WaitForExit(120000)) {
            try { $proc.Kill() } catch { }
            throw "Самопроверка $Title не завершилась за 120 с"
        }
        $proc.WaitForExit()
        # У windowed onefile вывод через pipe может быть пустым.
        $report = if (Test-Path -LiteralPath $reportPath) {
            Get-Content -LiteralPath $reportPath -Raw -Encoding UTF8
        }
        $output = if ($report) { $report } else { $out.Result }
        ($output + $err.Result).Split("`n") | ForEach-Object {
            if ($_.Trim()) { Write-Host "   $($_.TrimEnd())" }
        }
        if ($proc.ExitCode -ne 0) {
            throw "Самопроверка $Title нашла провалы (код $($proc.ExitCode)) - релиз остановлен"
        }
        if ([string]::IsNullOrWhiteSpace($report)) {
            throw "Самопроверка $Title завершилась без отчёта"
        }
    } finally {
        $proc.Dispose()
        $cleanupTarget = Get-Item -LiteralPath $profile.FullName -ErrorAction SilentlyContinue
        if ($cleanupTarget -and $cleanupTarget.Parent.FullName.TrimEnd('\') -eq $tempRoot.FullName.TrimEnd('\')) {
            try {
                Remove-Item -LiteralPath $cleanupTarget.FullName -Recurse -Force -ErrorAction Stop
            } catch {
                Write-Warning "Временный профиль сохранён: $($cleanupTarget.FullName)"
            }
        }
    }
}

Invoke-SelfTest -PathToExe $portableExe -Title "портативный exe"
if ($onefileExe) { Invoke-SelfTest -PathToExe $onefileExe -Title "однофайловый exe" }

# Хэши — в текст релиза: пользователь может сверить скачанное, не гадая.
$exeHash = (Get-FileHash $exe -Algorithm SHA256).Hash.ToLower()
$zipHash = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()

# Версионированные копии рядом с каноническими именами: удобно хранить
# несколько релизов и не перепутать скачанный архив.
$versionedExe = Join-Path $projectRoot "dist\Gammadrilon-$appVersion.exe"
$versionedZip = Join-Path $projectRoot "dist\Gammadrilon-$appVersion-portable.zip"
Copy-Item $exe $versionedExe -Force
Copy-Item $zip $versionedZip -Force

# Установщик: Inno Setup может быть не установлен — тогда шаг пропускаем,
# а не роняем релиз.
$iscc = $null
foreach ($cand in @(
    (Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"),
    (Join-Path $env:ProgramFiles "Inno Setup 6\ISCC.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Inno Setup 6\ISCC.exe"))) {
    if ($cand -and (Test-Path $cand)) { $iscc = $cand; break }
}
$setupPath = $null
if ($iscc) {
    Write-Host "== Установщик (Inno Setup) ==" -ForegroundColor Cyan
    $setupVersion = $appVersion -replace '^v', ''
    & $iscc "/DAppVersion=$setupVersion" (Join-Path $projectRoot "installer\Gammadrilon.iss")
    if ($LASTEXITCODE -ne 0) { throw "Установщик не собрался" }
    $setupPath = Join-Path $projectRoot "dist\Gammadrilon-Setup-$setupVersion.exe"
} else {
    Write-Host "Inno Setup не найден — установщик пропущен" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Готово:" -ForegroundColor Green
Write-Host "  портативная папка: $portableDir"
Write-Host "  zip:               $zip ($zipMb МБ)"
Write-Host "  zip с версией:     $versionedZip"
Write-Host "  релизный exe:      $exe ($sizeMb МБ)"
Write-Host "  exe с версией:     $versionedExe"
if ($setupPath -and (Test-Path $setupPath)) {
    Write-Host "  установщик:        $setupPath"
}
Write-Host "  sha256 exe:        $exeHash"
Write-Host "  sha256 zip:        $zipHash"
