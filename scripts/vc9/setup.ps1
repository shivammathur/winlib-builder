$ErrorActionPreference = 'Stop'
$root = Join-Path $env:RUNNER_TEMP 'vc9'
New-Item -ItemType Directory -Path $root -Force | Out-Null
function Receive-Installer([string]$url, [string]$dest, [string]$digest) {
    if (!(Test-Path $dest) -or (Get-FileHash $dest -Algorithm SHA256).Hash -ne $digest) {
        Write-Host "Fetching $(Split-Path $dest -Leaf)"
        & curl.exe -fLsS --retry 2 --retry-delay 8 --retry-max-time 900 --connect-timeout 25 --speed-limit 8192 --speed-time 60 --max-time 840 -o $dest $url
        if ($LASTEXITCODE -ne 0) { throw "Unable to download $dest" }
    }
    if ((Get-FileHash $dest -Algorithm SHA256).Hash -ne $digest) { throw "Incorrect digest for $dest" }
    $sig = Get-AuthenticodeSignature $dest
    if ($sig.Status -ne 'Valid' -or $sig.SignerCertificate.Subject -notmatch 'CN=Microsoft Corporation') {
        throw "Microsoft signature check failed for $dest ($($sig.Status))"
    }
}
$msi = "$root\vc9.msi"
$uri = 'https://web.archive.org/web/20210106040224id_/https://download.microsoft.com/download/7/9/6/796EF2E4-801B-4FC4-AB28-B59FBF6D907B/VCForPython27.msi'
Receive-Installer $uri $msi '070474db76a2e625513a5835df4595df9324d820f9cc97eab2a596dcbc2f5cbf'
$redist = "$root\vcredist_x64.exe"
Receive-Installer 'https://download.microsoft.com/download/5/D/8/5D8C65CB-C849-4025-8E95-C3966CAFD8AE/vcredist_x64.exe' $redist 'c5e273a4a16ab4d5471e91c7477719a2f45ddadb76c7f98a38fa5074a6838654'
$p = Start-Process msiexec.exe -Wait -PassThru -ArgumentList @('/a', "`"$msi`"", '/qn', "TARGETDIR=`"$root\compiler`"")
if ($p.ExitCode -ne 0) { throw "MSI extraction failed with $($p.ExitCode)" }
$p = Start-Process $redist -Wait -PassThru -ArgumentList '/q', '/norestart'
if ($p.ExitCode -notin @(0, 1638, 3010)) { throw "VC9 runtime failed with $($p.ExitCode)" }
$vc = (Get-ChildItem "$root\compiler" -Filter vcvarsall.bat -Recurse | Select-Object -First 1).FullName
if (!$vc) { throw 'VC9 environment script not found' }
$vars = cmd /d /c "call `"$vc`" amd64 >nul && set"
if ($LASTEXITCODE -ne 0) { throw 'Could not initialize x64 compiler' }
foreach ($line in $vars) {
    if ($line -match '^(PATH|INCLUDE|LIB|LIBPATH|VCINSTALLDIR|WindowsSdkDir|VSINSTALLDIR)=(.+)$') {
        Set-Item -Path "Env:$($Matches[1])" -Value $Matches[2]
    }
}
$compiler = (Get-Command cl.exe).Source
Write-Host "VC9 compiler: $compiler"
if (!$compiler.StartsWith($root)) { throw 'Compiler does not belong to VC9 installation' }
$env:VCToolsRoot = $root
if ($args[0] -eq 'environment') { return }
$env:_CL_ = '/nologo'
if ($args[0] -in 'php53', 'php54') {
    Remove-Item Env:_CL_
    python -u scripts/vc9/consumer.py @args
} else {
    python -u scripts/vc9/build.py @args
}
if ($LASTEXITCODE -ne 0) { throw 'VC9 validation failed' }
