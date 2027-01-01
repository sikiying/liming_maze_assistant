param([Parameter(Mandatory = $true)][string]$Destination)
$ErrorActionPreference = 'Stop'

# Explicit inputs take precedence over DLLs discovered on PATH (e.g. a JDK's
# older VC runtime). ONNX Runtime requires the modern C++ runtime ABI.
if (![Environment]::Is64BitProcess) { throw 'Build with 64-bit PowerShell.' }
$source = Join-Path $env:SystemRoot 'System32'
$names = @('msvcp140.dll', 'msvcp140_1.dll', 'msvcp140_2.dll',
           'vcruntime140.dll', 'vcruntime140_1.dll')
$files = foreach ($name in $names) {
    $file = Get-Item -LiteralPath (Join-Path $source $name) -ErrorAction Stop
    $info = $file.VersionInfo
    if ($info.FileMajorPart -ne 14 -or $info.FileMinorPart -lt 40) {
        throw "Update the Microsoft Visual C++ x64 Redistributable on this build machine: $name $($info.FileVersion)"
    }
    $file
}
New-Item -ItemType Directory -Path $Destination -Force | Out-Null
foreach ($file in $files) {
    Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $Destination $file.Name) -Force
    Write-Host "VC runtime: $($file.Name) $($file.VersionInfo.FileVersion)"
}
