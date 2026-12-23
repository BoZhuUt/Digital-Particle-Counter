param(
    [string]$CubeIde = 'C:\ST\STM32CubeIDE_1.15.1\STM32CubeIDE\stm32cubeidec.exe',
    [ValidateSet('Debug', 'Release')][string]$Configuration = 'Debug',
    [ValidateSet('DevBoard', 'PCBA')][string]$Board = 'DevBoard'
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $CubeIde)) { throw 'Please set -CubeIde to stm32cubeidec.exe.' }
$repoRoot = Split-Path -Parent $PSScriptRoot
$projectName = if ($Board -eq 'PCBA') { 'DigitalParticleCounterPCBA' } else { 'DigitalParticleCounter' }
$project = Join-Path $repoRoot "firmware\$projectName"
$workspace = Join-Path $repoRoot ".build\cubeide-$Board"
& $CubeIde --launcher.suppressErrors -nosplash -application org.eclipse.cdt.managedbuilder.core.headlessbuild -data $workspace -import $project -build "$projectName/$Configuration"
if ($LASTEXITCODE -ne 0) { throw "CubeIDE build failed: $LASTEXITCODE" }
$elf = Join-Path $project "$Configuration\$projectName.elf"
if (-not (Test-Path -LiteralPath $elf)) { throw 'Build did not produce an ELF.' }
Write-Output "ELF: $elf"
