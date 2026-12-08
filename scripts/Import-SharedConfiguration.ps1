param(
    [string]$SharedRoot
)

$ErrorActionPreference = 'Stop'

if (!$SharedRoot) {
    $base = $env:OneDriveConsumer
    if (!$base) { $base = $env:OneDrive }
    if (!$base) { $base = Join-Path $HOME 'OneDrive' }

    $SharedRoot = Join-Path $base 'Programmieren\Octoprint'
}

$file = Join-Path $SharedRoot 'config\network.local.json'

if (!(Test-Path -LiteralPath $file -PathType Leaf)) {
    throw 'Shared network configuration not found.'
}

$config = Get-Content -LiteralPath $file -Raw |
    ConvertFrom-Json

foreach ($property in $config.PSObject.Properties) {

    if (
        $property.Name -notmatch '^MV_[A-Z0-9_]+$' -or
        $property.Value -isnot [string] -or
        [string]::IsNullOrWhiteSpace($property.Value)
    ) {
        throw 'Invalid configuration entry.'
    }

    [Environment]::SetEnvironmentVariable(
        $property.Name,
        $property.Value,
        'Process'
    )
}

Write-Host 'Private network configuration loaded.'
