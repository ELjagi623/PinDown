# Builds everything for a release into <Out>\<version>: installer, portable zip, Android app, source.
# Needs Inno Setup, the Android SDK (ANDROID_HOME) and a JDK (JAVA_HOME). Commit first: the source is taken from the last commit.
param([string]$Out = "release", [switch]$Extension)    # -Extension: only the package for the Edge store, which needs none of that
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$version = [regex]::Match((Get-Content app\__init__.py -Raw), '"([\d.]+)"').Groups[1].Value
$folder = New-Item -ItemType Directory -Force "$Out\$version" | ForEach-Object FullName

# The extension for Microsoft Edge Add-ons, named after its own version: everything in its folder, its manifest without
# "key", because the store gives its copy an address of its own (app\bridge.py, STORE).
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
$manifest = [IO.File]::ReadAllText("$PSScriptRoot\extension\manifest.json") -replace '(?m)^\s*"key":\s*"[^"]*",\r?\n', ''
$read = $manifest | ConvertFrom-Json
if ($read.key -or $read.update_url) { throw "The manifest for the store must have neither key nor update_url." }
$edge = "$folder\PinDown-$($read.version)-edge.zip"
[IO.File]::Delete($edge)
$zip = [IO.Compression.ZipFile]::Open($edge, 'Create')
try {
    $source = (Resolve-Path extension).Path
    foreach ($file in Get-ChildItem $source -Recurse -File) {
        $name = $file.FullName.Substring($source.Length + 1).Replace('\', '/')
        if ($name -ne 'manifest.json') { [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file.FullName, $name) }
    }
    $writer = New-Object IO.StreamWriter($zip.CreateEntry('manifest.json').Open())     # UTF-8 without a mark
    $writer.Write($manifest); $writer.Dispose()
} finally { $zip.Dispose() }
if ($Extension) { Get-Item $edge | ForEach-Object FullName; return }

$iscc = @("$env:ProgramFiles\Inno Setup 7\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Inno Setup not found." }
& native\build.ps1; if ($LASTEXITCODE) { throw "native" }
& android\build.ps1; if ($LASTEXITCODE) { throw "android" }
Set-Location $PSScriptRoot
& .\build.ps1 -Dist build\package -Work build\work; if ($LASTEXITCODE) { throw "build" }
Copy-Item LICENSE build\package\PinDown\LICENSE.txt -Force
Copy-Item app\netdisk\LICENSE build\package\PinDown\LICENSE-AGPL.txt -Force
Copy-Item THIRD_PARTY_NOTICES.md build\package\PinDown\THIRD_PARTY_NOTICES.txt -Force
Copy-Item app\native\PinDown.apk "$folder\PinDown-$version-android.apk" -Force
& $iscc /Qp "/DVersion=$version" "/DSource=$PSScriptRoot\build\package\PinDown" "/DOut=$folder" installer.iss; if ($LASTEXITCODE) { throw "installer" }
Remove-Item "$folder\PinDown-$version-portable.zip" -ErrorAction SilentlyContinue
& "$env:SystemRoot\System32\tar.exe" -a -c -f "$folder\PinDown-$version-portable.zip" -C build\package PinDown; if ($LASTEXITCODE) { throw "zip" }
git archive --format=zip "--prefix=PinDown-$version/" -o "$folder\PinDown-$version-source.zip" HEAD; if ($LASTEXITCODE) { throw "source" }
# What running copies of PinDown read to learn about this version, see app\update.py.
$entry = { param($name) $f = Get-Item "$folder\$name"; [ordered]@{ name = $f.Name; size = $f.Length; sha256 = (Get-FileHash $f -Algorithm SHA256).Hash.ToLower() } }
$v = [version]$version
$feed = [ordered]@{ version = $version; code = $v.Major * 10000 + $v.Minor * 100 + $v.Build
                    setup = & $entry "PinDown-$version-setup.exe"; android = & $entry "PinDown-$version-android.apk" }
[IO.File]::WriteAllText("$folder\update.json", ($feed | ConvertTo-Json))
Get-ChildItem $folder | ForEach-Object { "{0,10:N1} MB  {1}" -f ($_.Length / 1MB), $_.Name }
