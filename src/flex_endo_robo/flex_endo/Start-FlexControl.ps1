param(
    [switch]$NoFlexEndo,
    [switch]$NoLLM,
    [switch]$NoSCOPE,
    [switch]$VoiceOnly
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../..')).ProviderPath
$python = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (!$python) {
    throw 'Python was not found. Activate the crf Conda environment before starting CRF.'
}
if ($env:CONDA_DEFAULT_ENV -ne 'crf') {
    throw 'Activate the crf Conda environment before running this script.'
}

$configValidator = Join-Path $repoRoot 'src/utilities/config.py'
& $python.Source $configValidator --validate
if ($LASTEXITCODE -ne 0) {
    throw 'Flex-Endo settings validation failed; no hardware was started.'
}

$configDir = Join-Path $repoRoot 'config'
$localConfig = Join-Path $configDir 'flex-endo.local.json'
$configPath = if (Test-Path -LiteralPath $localConfig -PathType Leaf) {
    $localConfig
} else {
    Join-Path $configDir 'flex-endo.example.json'
}
try {
    $settings = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
} catch {
    throw "Could not read the flex-endo settings at '$configPath': $_"
}
$gasPort = [string]$settings.flex_driver.gas_port
$waterVelocity = [double]$settings.flex_driver.water_velocity
$webPort = [int]$settings.web.port

if ($VoiceOnly) {
    if ($NoLLM -or !$settings.components.llm) {
        throw 'VoiceOnly requires ASR+LLM. Enable components.llm and omit -NoLLM.'
    }
    Write-Host "CRF Voice Only: http://$($settings.web.host):$webPort"
    Write-Host 'LISTEN enables remote commands. Ctrl+C exits locally.'
    & $python.Source (Join-Path $repoRoot 'src/voice_only.py')
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1073741510) {
        throw "Voice Only exited with code $LASTEXITCODE."
    }
    return
}

$runFlexEndo = !$NoFlexEndo -and $settings.components.flex_endo
$runLLM = !$NoLLM -and $settings.components.llm
$runSCOPE = !$NoSCOPE -and $settings.components.scope

if (Get-Process -Name 'FlexEndoscopeDriver' -ErrorAction SilentlyContinue) {
    throw 'Close the current Flex driver before starting this control session.'
}

$driver = $null
$buildFolder = Join-Path $PSScriptRoot "build/Win32/$($settings.flex_driver.configuration)"
$driverPath = Join-Path $buildFolder 'FlexEndoscopeDriver.exe'
$appOptions = @()
if (!$runFlexEndo) { $appOptions += '--no-flex-endo' }
if (!$runLLM) { $appOptions += '--no-llm' }
if (!$runSCOPE) { $appOptions += '--no-scope' }

try {
    if ($runFlexEndo) {
        if (!(Test-Path -LiteralPath $driverPath -PathType Leaf)) {
            throw "Driver executable missing at '$driverPath'. Build the Visual Studio solution in $($settings.flex_driver.configuration) | x86."
        }

        # Fail before starting the native driver if the Python environment was moved.
        & $python.Source -c "import sys; sys.path.insert(0, sys.argv[1]); from flex_endo_robo.kinematics import HAS_KDL; sys.exit(0 if HAS_KDL else 1)" (Join-Path $repoRoot 'src')
        if ($LASTEXITCODE -ne 0) {
            throw "KDL unavailable. Check PyKDL in crf and reinstall the local parser with python -m pip install --no-deps --no-build-isolation --force-reinstall '$repoRoot/dependencies/kdl_parser'."
        }

        $driverOptions = @{
            FilePath = $driverPath
            WorkingDirectory = $buildFolder
            NoNewWindow = $true
            PassThru = $true
            ArgumentList = @('--managed-session', '--gas-port', $gasPort,
                '--water-velocity', $waterVelocity.ToString([Globalization.CultureInfo]::InvariantCulture))
        }
        switch ($settings.flex_driver.feedback) {
            'Planned' { $driverOptions.ArgumentList += '--planned-full' }
            'Simulated' { $driverOptions.ArgumentList += '--simulate' }
        }
        $driver = Start-Process @driverOptions
        if ($driver.WaitForExit(400)) {
            throw "The Flex driver exited during startup (code $($driver.ExitCode)). See its console output."
        }
    }

    Write-Host "CRF Web UI: http://$($settings.web.host):$webPort"
    if (!$settings.streaming -or $settings.streaming.enabled) {
        Write-Host 'Scrub Nurse streaming starts with the dashboard. Check the streams indicator for connection status.'
    }
    Write-Host 'Use Ctrl+C to stop the session.'
    & $python.Source (Join-Path $repoRoot 'src/app.py') @appOptions
    if ($LASTEXITCODE -ne 0 -and $LASTEXITCODE -ne -1073741510) {
        throw "The Web UI exited with code $LASTEXITCODE."
    }
} finally {
    if ($null -ne $driver) {
        # Heartbeat expiry stops motion. Closing the app ends the managed driver session.
        [void]$driver.WaitForExit(21000)
        $driver.Dispose()
    }
}
