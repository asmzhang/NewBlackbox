param(
    [ValidateSet("baseline", "engine", "fixture", "native")]
    [string]$Target = "baseline",
    [string]$JavaHome = $env:JAVA_HOME,
    [string]$SdkRoot = $env:ANDROID_HOME,
    [string]$NdkVersion = "28.2.13676358",
    [switch]$Offline,
    [switch]$Probe,
    [switch]$Control,
    [switch]$Instrumentation,
    [switch]$StandardGadget,
    [string]$FridaRoot = (Join-Path $PSScriptRoot '..\..\frida-c')
)
$ErrorActionPreference = "Stop"
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
if (-not $SdkRoot) {
    $adbCommand = Get-Command adb -ErrorAction Stop
    $SdkRoot = Split-Path -Parent (Split-Path -Parent $adbCommand.Source)
}
if (-not (Test-Path -LiteralPath (Join-Path $SdkRoot "platform-tools"))) {
    throw "Provide -SdkRoot pointing at an installed Android SDK."
}
if (($Probe -or $Control) -and $Target -ne "engine") {
    throw "-Probe and -Control apply to -Target engine."
}
if ($Instrumentation -and $Target -notin @('engine', 'fixture')) {
    throw '-Instrumentation applies to -Target engine or fixture.'
}
if ($StandardGadget -and (-not $Instrumentation -or $Target -ne 'engine')) {
    throw '-StandardGadget requires -Target engine -Instrumentation.'
}
Push-Location $projectRoot
try {
    if (-not (Test-Path -LiteralPath "local.properties")) {
        Set-Content -LiteralPath "local.properties" -Encoding ascii -Value (
            "sdk.dir=" + $SdkRoot.Replace("\", "/"))
    }
    if ($Target -ne "baseline") {
        & python tools/bootstrap.py
        if ($LASTEXITCODE -ne 0) { throw "Dependency bootstrap failed." }
    }
    if ($Instrumentation) {
        $env:ANDROID_SDK_ROOT = $SdkRoot
        $env:ANDROID_NDK_ROOT = Join-Path $SdkRoot 'ndk/25.2.9519653'
        $env:PATH = (Join-Path $SdkRoot 'cmake/3.31.6/bin') + ';' + $env:PATH
        $instrumentationCmake = Join-Path $SdkRoot 'cmake/3.31.6/bin/cmake.exe'
        $instrumentationNinja = Join-Path $SdkRoot 'cmake/3.31.6/bin/ninja.exe'
        $instrumentationToolchain = Join-Path $env:ANDROID_NDK_ROOT 'build/cmake/android.toolchain.cmake'
        $fridaSource = [IO.Path]::GetFullPath($FridaRoot)
        $instrumentationDirectory = if ($StandardGadget) { 'artifacts/instrumentation-standard-arm64' } else { 'artifacts/instrumentation-arm64' }
        & $instrumentationCmake -S native-instrumentation -B $instrumentationDirectory -G Ninja `
            "-DCMAKE_TOOLCHAIN_FILE=$instrumentationToolchain" "-DCMAKE_MAKE_PROGRAM=$instrumentationNinja" `
            '-DANDROID_ABI=arm64-v8a' '-DANDROID_PLATFORM=android-26' '-DANDROID_STL=c++_static' `
            '-DCMAKE_BUILD_TYPE=Release' "-DFRIDA_C_ROOT=$fridaSource" "-DENGINE_STANDARD_GADGET=$($StandardGadget.IsPresent.ToString().ToUpperInvariant())"
        if ($LASTEXITCODE -ne 0) { throw 'Instrumentation configuration failed.' }
        & $instrumentationCmake --build $instrumentationDirectory --target engine_instrumentation --parallel 4
        if ($LASTEXITCODE -ne 0) { throw 'Instrumentation build failed.' }
        New-Item -ItemType Directory -Path artifacts/instrumentation-jni/arm64-v8a -Force | Out-Null
        Copy-Item -LiteralPath (Join-Path $instrumentationDirectory 'libengine_instrumentation.so') `
            -Destination artifacts/instrumentation-jni/arm64-v8a/libengine_instrumentation.so
    }
    if ($Target -eq "native") {
        $cmake = Join-Path $SdkRoot "cmake/3.22.1/bin/cmake.exe"
        $ninja = Join-Path $SdkRoot "cmake/3.22.1/bin/ninja.exe"
        $toolchain = Join-Path $SdkRoot ("ndk/" + $NdkVersion + "/build/cmake/android.toolchain.cmake")
        $cmakeArgs = @("-S", "native-engine", "-B", "artifacts/native-arm64", "-G", "Ninja",
            "-DCMAKE_TOOLCHAIN_FILE=$toolchain", "-DCMAKE_MAKE_PROGRAM=$ninja",
            "-DANDROID_ABI=arm64-v8a", "-DANDROID_PLATFORM=android-26",
            "-DANDROID_STL=c++_static", "-DENGINE_BUILD_JNI=OFF",
            "-DENGINE_BUILD_SMOKE=ON", "-DCMAKE_BUILD_TYPE=Debug")
        & $cmake @cmakeArgs
        if ($LASTEXITCODE -ne 0) { throw "Native configuration failed." }
        & $cmake --build artifacts/native-arm64 --parallel 2
        if ($LASTEXITCODE -ne 0) { throw "Native build failed." }
    } else {
        if (-not $JavaHome) {
            $candidate = Join-Path $env:LOCALAPPDATA "mise/installs/java/21.0.2"
            if (Test-Path -LiteralPath (Join-Path $candidate "bin/java.exe")) { $JavaHome = $candidate }
        }
        if (-not $JavaHome -or -not (Test-Path -LiteralPath (Join-Path $JavaHome "bin/java.exe"))) {
            throw "Provide -JavaHome pointing at JDK 21."
        }
        $env:JAVA_HOME = $JavaHome
        $gradleArgs = @("--no-daemon", "--max-workers=2", "--console=plain",
            "-Dorg.gradle.jvmargs=-Xmx3g -Dfile.encoding=UTF-8", "-PengineNdkVersion=$NdkVersion")
        $gradleArgs += ('-PengineInstrumentation=' + $Instrumentation.IsPresent.ToString().ToLowerInvariant())
        $gradleArgs += ('-PengineStandardGadget=' + $StandardGadget.IsPresent.ToString().ToLowerInvariant())
        if ($Offline) { $gradleArgs += "--offline" }
        switch ($Target) {
            "baseline" { $gradleArgs += @(":app:assembleDebug", "-PengineModules=false") }
            "engine" {
                $gradleArgs += @(":app:assembleDebug", "-PengineModules=true",
                    ("-PengineProbe=" + $Probe.IsPresent.ToString().ToLowerInvariant()),
                    ("-PengineControl=" + $Control.IsPresent.ToString().ToLowerInvariant()))
            }
            "fixture" { $gradleArgs += @(":engine-fixture:assembleDebug", "-PengineModules=true") }
        }
        & ./gradlew.bat @gradleArgs
        if ($LASTEXITCODE -ne 0) { throw "Gradle build failed." }
    }
} finally { Pop-Location }

