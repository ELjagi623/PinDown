# Builds app\native\PinDown.apk, and app\native\relay.dex for torrents through a phone on the cable, with the Android SDK, without Gradle.
# The signing key lives outside this folder. Without one, a new key is made; phones only accept updates signed with the same key.
param([string]$Key = "$HOME\.pindown\android.p12", [switch]$RelayOnly)       # the relay needs no key
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot      # relative paths: aapt2 cannot open folders with, say, Chinese names
$out = "out"
$sdk = @($env:ANDROID_HOME, $env:ANDROID_SDK_ROOT, "$env:LOCALAPPDATA\Android\Sdk") | Where-Object { $_ -and (Test-Path "$_\build-tools") } | Select-Object -First 1
if (-not $sdk) { throw "Android SDK not found. Set ANDROID_HOME." }
$newest = { param($p) (Get-ChildItem $p -Directory | Sort-Object { [version](($_.Name -replace '^android-', '') + $(if ($_.Name -match '\.') { '' } else { '.0' })) } | Select-Object -Last 1).FullName }
$tools = & $newest "$sdk\build-tools"; $platform = "$(& $newest "$sdk\platforms")\android.jar"
function Run { $exe, $rest = $args | ForEach-Object { $_ }; & $exe $rest; if ($LASTEXITCODE) { throw "$exe failed" } }
New-Item -ItemType Directory -Force "$out\relay", "..\app\native" | Out-Null
Run "$env:JAVA_HOME\bin\javac.exe" -nowarn -encoding UTF-8 --release 11 -cp $platform -d "$out\relay" relay\Relay.java
Run "$env:JAVA_HOME\bin\java.exe" -cp "$tools\lib\d8.jar" com.android.tools.r8.D8 --release --min-api 26 --lib $platform --output "$out\relay" (Get-ChildItem "$out\relay" -Filter *.class | Resolve-Path -Relative)
Copy-Item "$out\relay\classes.dex" ..\app\native\relay.dex -Force
if ($RelayOnly) { return }
if (-not (Test-Path "$Key.txt")) {
    New-Item -ItemType Directory -Force (Split-Path $Key) | Out-Null
    -join ((1..24) | ForEach-Object { [char](Get-Random -InputObject (97..122)) }) | Set-Content "$Key.txt" -Encoding ascii
    & "$env:JAVA_HOME\bin\keytool.exe" -genkeypair -keystore $Key -storetype PKCS12 -storepass:file "$Key.txt" -alias pindown -keyalg RSA -keysize 3072 -validity 20000 -dname "CN=PinDown"
}
New-Item -ItemType Directory -Force "$out\classes", "$out\gen" | Out-Null
# One version for everything: 1.2.3 becomes 10203, because Android compares numbers.
$version = [regex]::Match((Get-Content ..\app\__init__.py -Raw), '"([\d.]+)"').Groups[1].Value
$v = [version]$version; $code = $v.Major * 10000 + $v.Minor * 100 + $v.Build
Run "$tools\aapt2.exe" compile --dir res -o "$out\res.zip"
Run "$tools\aapt2.exe" link -o "$out\base.apk" -I $platform --manifest AndroidManifest.xml -A assets --java "$out\gen" `
    --min-sdk-version 26 --target-sdk-version 35 --version-code $code --version-name $version "$out\res.zip"
$java = (Get-ChildItem src, "$out\gen" -Recurse -Filter *.java | Resolve-Path -Relative)
Run "$env:JAVA_HOME\bin\javac.exe" -nowarn -encoding UTF-8 --release 11 -cp $platform -d "$out\classes" $java
Run "$env:JAVA_HOME\bin\java.exe" -cp "$tools\lib\d8.jar" com.android.tools.r8.D8 --release --min-api 26 --lib $platform --output $out (Get-ChildItem "$out\classes" -Recurse -Filter *.class | Resolve-Path -Relative)
Run "$tools\aapt.exe" add -k "$out\base.apk" "$out\classes.dex" | Out-Null
Run "$tools\zipalign.exe" -f 4 "$out\base.apk" "$out\aligned.apk"
Run "$env:JAVA_HOME\bin\java.exe" -jar "$tools\lib\apksigner.jar" sign --v4-signing-enabled false --ks $Key --ks-pass "file:$Key.txt" --out ..\app\native\PinDown.apk "$out\aligned.apk"
