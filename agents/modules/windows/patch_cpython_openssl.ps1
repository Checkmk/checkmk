#
# CPython 3.13.18 pins OpenSSL 3.5.9; build it against 3.5.10 instead.
# Fails once CPython changes these pins: then drop this script.
#
param([Parameter(Mandatory)][string] $PCbuild)
$ErrorActionPreference = 'Stop'

foreach ($name in 'python.props', 'get_externals.bat') {
    $path = Join-Path $PCbuild $name
    $text = [IO.File]::ReadAllText($path)
    if ($text.Contains('openssl-bin-3.5.10')) { continue }
    $new = $text.Replace('openssl-3.5.9', 'openssl-3.5.10').Replace('openssl-bin-3.5.9', 'openssl-bin-3.5.10')
    if ($new -eq $text -or $new.Contains('3.5.9')) { throw "$path does not pin OpenSSL 3.5.9" }
    [IO.File]::WriteAllText($path, $new)
}

# A get_externals.bat newer than the SBOM reruns generate_sbom.py, which fails in our checkout.
$sbom = [IO.File]::GetLastWriteTimeUtc((Join-Path $PCbuild '..\Misc\externals.spdx.json'))
[IO.File]::SetLastWriteTimeUtc((Join-Path $PCbuild 'get_externals.bat'), $sbom)
