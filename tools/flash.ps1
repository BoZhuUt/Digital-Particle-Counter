param(
    [string]$Programmer = 'C:\Program Files\STMicroelectronics\STM32Cube\STM32CubeProgrammer\bin\STM32_Programmer_CLI.exe',
    [ValidateSet('Debug', 'Release')][string]$Configuration = 'Debug',
    [string]$StLinkSerial = '',
    [ValidateSet('DevBoard', 'PCBA')][string]$Board = 'DevBoard'
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
$projectName = if ($Board -eq 'PCBA') { 'DigitalParticleCounterPCBA' } else { 'DigitalParticleCounter' }
$elf = Join-Path $repoRoot "firmware\$projectName\$Configuration\$projectName.elf"
if (-not (Test-Path -LiteralPath $Programmer)) { throw 'Please set -Programmer to STM32_Programmer_CLI.exe.' }
if (-not (Test-Path -LiteralPath $elf)) { throw 'Build the firmware first with tools/build.ps1.' }
$connection = if ($Board -eq 'PCBA') { @('-c', 'port=SWD', 'mode=NORMAL', 'reset=SWrst', 'freq=1000') } else { @('-c', 'port=SWD', 'mode=UR', 'reset=HWrst') }
if ($StLinkSerial) { $connection += "sn=$StLinkSerial" }
# CubeProgrammer 2.16 cannot open ELF paths containing Chinese characters.
$downloadPath = Join-Path $env:TEMP ("dpc-flash-" + [guid]::NewGuid().ToString('N') + '.elf')
Copy-Item -LiteralPath $elf -Destination $downloadPath
try {
    $result = & $Programmer @connection -w $downloadPath -v -rst 2>&1
    $result | Write-Output
    if ($LASTEXITCODE -ne 0 -or ($result -join "`n") -notmatch 'Download verified successfully') {
        throw 'Firmware download or verification failed.'
    }
} finally {
    Remove-Item -LiteralPath $downloadPath -ErrorAction SilentlyContinue
}
