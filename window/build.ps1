# Builds window\dist\ArcherWindow.exe, the companion app's own window, with the C# compiler that
# ships with Windows (.NET Framework 4.x), as installer\build.ps1 does. The exe carries WebView2's
# assemblies and loader and Archer's icon, so a PC needs only the WebView2 runtime (part of Windows 11).
#
# The WebView2 package is pinned and checksummed and shared with the installer's build through
# installer\.refs, so it is downloaded once.
param([string]$Out)
$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$root = Split-Path -Parent $here
$obj = Join-Path $here 'obj'
$dist = Join-Path $here 'dist'
New-Item -ItemType Directory -Force $obj, $dist | Out-Null

$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path $csc)) { $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe' }
if (-not (Test-Path $csc)) { throw 'The .NET Framework 4 C# compiler (csc.exe) was not found.' }

Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem

$wv2Version = '1.0.4191.47'
$wv2Sha256 = 'F492BBF547D0DA329553B6727435B677579B1E9F91CC9E4A1AD029366D5F23D0'
$wv2 = Join-Path $root "installer\.refs\webview2-$wv2Version"
if (-not (Test-Path (Join-Path $wv2 'lib\net462\Microsoft.Web.WebView2.Core.dll'))) {
    $pkg = Join-Path $obj 'webview2.nupkg'
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    Invoke-WebRequest -UseBasicParsing -OutFile $pkg "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$wv2Version/microsoft.web.webview2.$wv2Version.nupkg"
    if ((Get-FileHash $pkg -Algorithm SHA256).Hash -ne $wv2Sha256) { throw 'The WebView2 package does not match its checksum.' }
    Remove-Item -Recurse -Force $wv2 -ErrorAction SilentlyContinue
    [System.IO.Compression.ZipFile]::ExtractToDirectory($pkg, $wv2)
    Remove-Item $pkg
}
$wv2Lib = 'Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll' | ForEach-Object { Join-Path $wv2 "lib\net462\$_" }

# Archer's own icon generator, so the window matches the tray and the shortcuts. The venv's Python
# runs it when there is one (install.ps1 has just made it); otherwise uv does.
$ico = Join-Path $obj 'archer.ico'
$python = Join-Path $root '.venv\Scripts\python.exe'
Push-Location $root
try {
    if (Test-Path $python) { & $python -m archer.icon $ico } else { uv run --quiet python -m archer.icon $ico }
} finally { Pop-Location }
if (-not (Test-Path $ico)) { throw 'Could not generate archer.ico' }

# The version names the folder the loader is written to, so a new build never reuses an old loader.
$version = (Select-String -Path (Join-Path $root 'pyproject.toml') -Pattern '^version\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
Set-Content -Path (Join-Path $obj 'version.txt') -Value $version -NoNewline -Encoding ascii

$resources = @("/resource:$(Join-Path $obj 'version.txt'),version.txt", "/resource:$ico,archer.ico")
foreach ($f in $wv2Lib) { $resources += "/resource:$f,lib/$(Split-Path -Leaf $f)" }
foreach ($arch in 'x64', 'arm64', 'x86') { $resources += "/resource:$(Join-Path $wv2 "runtimes\win-$arch\native\WebView2Loader.dll"),native/$arch/WebView2Loader.dll" }

if (-not $Out) { $Out = Join-Path $dist 'ArcherWindow.exe' }
New-Item -ItemType Directory -Force (Split-Path -Parent $Out) | Out-Null
$refs = 'System.dll', 'System.Core.dll', 'System.Drawing.dll', 'System.Windows.Forms.dll' | ForEach-Object { "/reference:$_" }
$refs += $wv2Lib | ForEach-Object { "/reference:$_" }
$sources = @(Get-ChildItem (Join-Path $here 'src\*.cs') | ForEach-Object { $_.FullName })
& $csc /nologo /target:winexe /optimize+ /platform:anycpu "/out:$Out" "/win32icon:$ico" @refs @resources $sources
if ($LASTEXITCODE -ne 0) { throw 'csc failed' }
Write-Host ("Built {0} ({1:N0} KB) for Archer {2}" -f $Out, ((Get-Item $Out).Length / 1KB), $version)
