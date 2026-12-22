# Builds app\native\PinDown.Native.dll with the C# compiler that is part of Windows.
$root = Split-Path $PSScriptRoot
$net = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319"
$meta = "$env:WINDIR\System32\WinMetadata"
$refs = @("Windows.Devices", "Windows.Foundation", "Windows.Security", "Windows.Networking", "Windows.Storage") | ForEach-Object { "/r:$meta\$_.winmd" }
$refs += @("System.Runtime.dll", "System.Runtime.InteropServices.WindowsRuntime.dll", "System.Runtime.WindowsRuntime.dll", "System.Threading.Tasks.dll",
           "System.Drawing.dll", "System.Windows.Forms.dll") | ForEach-Object { "/r:$net\$_" }
New-Item -ItemType Directory -Force "$root\app\native" | Out-Null
& "$net\csc.exe" /nologo /target:library /optimize+ /warn:3 /out:"$root\app\native\PinDown.Native.dll" $refs (Get-ChildItem "$PSScriptRoot\*.cs").FullName
exit $LASTEXITCODE
