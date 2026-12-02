[CmdletBinding(SupportsShouldProcess)]
param(
    [string]$Destination = (Join-Path $HOME '.gemini\config\plugins\latex-studio')
)

$ErrorActionPreference = 'Stop'
$source = [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\', '/')
$target = [IO.Path]::GetFullPath($Destination)
if ($target.TrimEnd('\', '/').Equals($source, [StringComparison]::OrdinalIgnoreCase) -or
    $target.StartsWith($source + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Choose a destination outside the source directory.'
}

if ($PSCmdlet.ShouldProcess($target, 'Install LaTeX Studio plugin files')) {
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    foreach ($item in @('plugin.json', 'mcp_config.json', 'README.md', 'assets', 'agents', 'rules', 'skills', 'dist')) {
        $srcItem = Join-Path $source $item
        if (Test-Path -LiteralPath $srcItem) {
            Copy-Item -LiteralPath $srcItem -Destination $target -Recurse -Force
        }
    }
    $server = Join-Path $target 'server'
    New-Item -ItemType Directory -Path $server -Force | Out-Null
    Get-ChildItem -LiteralPath (Join-Path $source 'server') -File -Filter '*.py' |
        Copy-Item -Destination $server -Force
    Write-Output "Installed LaTeX Studio plugin to: $target"
}
