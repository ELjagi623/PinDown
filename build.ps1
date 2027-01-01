# Builds the program into dist\PinDown. Run from this folder.
param([string]$Dist = "dist", [string]$Work = "build")
if (-not (Test-Path .venv)) { python -m venv .venv }
$python = if (Test-Path .venv\Scripts\python.exe) { ".venv\Scripts\python.exe" } else { "python" }
& $python -m pip install -q --disable-pip-version-check -r requirements.txt pyinstaller==6.22.3
if ($LASTEXITCODE) { exit 1 }
# The floating ball, the sliding card and phones without a cable. PinDown works without them, just with less.
if (-not (Test-Path app\native\PinDown.Native.dll)) { & native\build.ps1 }
if (-not (Test-Path app\native\PinDown.apk)) { Write-Warning "app\native\PinDown.apk is missing. Run android\build.ps1 first to include it." }
if (-not (Test-Path app\native\relay.dex)) { Write-Warning "app\native\relay.dex is missing, so phones will not take part in torrents. Run android\build.ps1 -RelayOnly first to include it." }
$native = if (Test-Path app\native) { "--add-data", "app\native;app\native" } else { @() }
# What Windows shows in the properties of the program.
$version = [regex]::Match((Get-Content app\__init__.py -Raw), '"([\d.]+)"').Groups[1].Value
$four = ($version -replace '\.', ', ') + ", 0"
New-Item -ItemType Directory -Force $Work | Out-Null
@"
VSVersionInfo(ffi=FixedFileInfo(filevers=($four), prodvers=($four)), kids=[
  StringFileInfo([StringTable('040904B0', [StringStruct('FileDescription', 'PinDown'), StringStruct('ProductName', 'PinDown'),
    StringStruct('FileVersion', '$version'), StringStruct('ProductVersion', '$version'), StringStruct('OriginalFilename', 'PinDown.exe')])]),
  VarFileInfo([VarStruct('Translation', [1033, 1200])])])
"@ | Set-Content "$Work\version.txt" -Encoding utf8
& $python -m PyInstaller --noconfirm --clean --windowed --log-level ERROR --name PinDown --icon app\ui\icon.ico --distpath $Dist --workpath $Work --version-file "$Work\version.txt" `
  --add-data "app\ui;app\ui" --add-data "app\strings.json;app" --add-data "app\libtorrent-license.txt;app" --add-data "extension;app\extension" @native --collect-submodules app.netdisk --exclude-module PIL --exclude-module tkinter pindown.py
exit $LASTEXITCODE
