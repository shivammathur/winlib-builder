param(
    [int] $Vs,
    [string] $Toolset,
    [string] $Platform,
    [string] $Sdk
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$root = (Get-Location).Path
$source = Join-Path $root 'libiconv'
$results = New-Item -ItemType Directory -Force (Join-Path $root 'results')
$consumer = Join-Path $PSScriptRoot 'consumer.c'
$compiler = (Get-Command cl.exe).Source
$rows = [System.Collections.Generic.List[object]]::new()

function Invoke-Logged {
    param([string] $Name, [string] $Exe, [string[]] $Arguments, [switch] $ExpectEncodingFailure)
    $output = & $Exe @Arguments 2>&1 | Out-String
    $code = $LASTEXITCODE
    $output | Set-Content "$results/$Name.log"
    Write-Host $output
    $rows.Add([pscustomobject]@{ name = $Name; exitCode = $code; expectedEncodingFailure = [bool]$ExpectEncodingFailure })
    if ($ExpectEncodingFailure) {
        if ($code -eq 0 -or $output -notmatch 'C48(?:19|28)') { throw "$Name did not reproduce a source-encoding error" }
    } elseif ($code -ne 0) { throw "$Name exited $code" }
    return $output
}

function Test-Header {
    param([string] $Name, [string] $Include, [string] $Charset, [switch] $Fail, [string] $Cl = $compiler)
    $args = @('/nologo', '/c', '/W4', '/WX', '/we4819', '/we4828', "/I$Include", "/Fo$results/$Name.obj", $consumer)
    if ($Charset) { $args += "/source-charset:$Charset" }
    Invoke-Logged $Name $Cl $args -ExpectEncodingFailure:$Fail
}

function Build-Variant {
    param([string] $Name, [string] $Charset)
    $env:CL = "/source-charset:$Charset /we4819 /we4828"
    try {
        Invoke-Logged "$Name-build" 'msbuild' @("$source/MSVC$Vs/libiconv.sln", '/t:Rebuild', '/m', '/v:minimal', '/nologo', '/p:Configuration=Release', "/p:Platform=$Platform", "/p:PlatformToolset=$Toolset", "/p:WindowsTargetPlatformVersion=$Sdk", "/bl:$results/$Name.binlog")
    } finally { Remove-Item Env:CL }
    $dest = New-Item -ItemType Directory -Force "$results/$Name"
    foreach ($dir in 'bin', 'lib', 'include') { New-Item -ItemType Directory -Force "$dest/$dir" | Out-Null }
    Copy-Item "$source/MSVC$Vs/$Platform/bin/*.dll" "$dest/bin"
    Copy-Item "$source/MSVC$Vs/$Platform/bin/*.pdb" "$dest/bin"
    Copy-Item "$source/MSVC$Vs/$Platform/lib/*.lib" "$dest/lib"
    Copy-Item "$source/MSVC$Vs/$Platform/lib/*.pdb" "$dest/lib"
    Copy-Item "$source/source/include/iconv.h" "$dest/include"
    foreach ($file in 'bin/libiconv.dll', 'lib/libiconv.lib', 'lib/libiconv_a.lib', 'include/iconv.h') {
        if (!(Test-Path "$dest/$file") -or (Get-Item "$dest/$file").Length -eq 0) { throw "Missing artifact $dest/$file" }
    }
    Invoke-Logged "$Name-exports" 'dumpbin' @('/nologo', '/exports', "$dest/bin/libiconv.dll")
    Invoke-Logged "$Name-headers" 'dumpbin' @('/nologo', '/headers', "$dest/bin/libiconv.dll")
    Invoke-Logged "$Name-imports" 'dumpbin' @('/nologo', '/dependents', "$dest/bin/libiconv.dll")
    foreach ($linkage in 'static', 'dll') {
        $exe = "$dest/bin/consumer-$linkage.exe"
        $lib = if ($linkage -eq 'static') { 'libiconv_a.lib' } else { 'libiconv.lib' }
        $args = @('/nologo', '/W4', '/WX', '/MD', "/source-charset:$Charset", "/I$dest/include", $consumer, "/Fo$dest/consumer-$linkage.obj", "/Fe$exe", "$dest/lib/$lib")
        if ($linkage -eq 'dll') { $args += '/DLIBICONV_DLL=1' }
        Invoke-Logged "$Name-$linkage-compile" $compiler $args
        Invoke-Logged "$Name-$linkage-runtime" $exe @()
    }
}

try {
    & $compiler /Bv 2>&1 | Out-String | Set-Content "$results/compiler.log"
    Get-ComputerInfo -Property WindowsProductName, OsVersion, OsBuildNumber | Out-String | Set-Content "$results/host.log"
    Test-Header 'baseline-cp936' "$source/source/include" '.936' -Fail
    Test-Header 'baseline-utf8' "$source/source/include" 'utf-8'

    # A process manifest gives a private compiler copy a real ACP of 936 on
    # Windows 11/Server 2025. No machine locale or console-code-page changes.
    $nativeCompiler = $null
    if ($env:TEST_NATIVE_CODE_PAGE -eq 'true') {
        $native = New-Item -ItemType Directory -Force (Join-Path $env:RUNNER_TEMP 'cl-cp936')
        Copy-Item "$(Split-Path $compiler)/*" $native -Recurse -Force
        $manifest = "$results/cp936.manifest"
        @'
<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0" xmlns:asmv3="urn:schemas-microsoft-com:asm.v3">
  <asmv3:application><asmv3:windowsSettings xmlns="http://schemas.microsoft.com/SMI/2019/WindowsSettings"><activeCodePage>zh-CN</activeCodePage></asmv3:windowsSettings></asmv3:application>
</assembly>
'@ | Set-Content $manifest -Encoding utf8NoBOM
        $nativeCompiler = "$native/cl.exe"
        Invoke-Logged 'manifest-compiler' 'mt.exe' @('-nologo', '-manifest', $manifest, "-inputresource:$nativeCompiler;#1", "-outputresource:$nativeCompiler;#1")
        '#include <windows.h>
#include <stdio.h>
int main(void) { unsigned int cp = GetACP(); printf("GetACP=%u\n", cp); return cp == 936 ? 0 : 1; }' | Set-Content "$results/acp.c" -Encoding ascii
        Invoke-Logged 'acp-compile' $compiler @('/nologo', "$results/acp.c", "/Fo$results/acp.obj", "/Fe$results/acp.exe", '/link', '/manifest:embed', "/manifestinput:$manifest")
        Invoke-Logged 'acp-runtime' "$results/acp.exe" @()
        Test-Header 'baseline-native-cp936' "$source/source/include" '' -Cl $nativeCompiler -Fail
        Test-Header 'utf8-native-cp936' "$source/source/include" 'utf-8' -Cl $nativeCompiler
    }

    Build-Variant 'source-utf8' 'utf-8'
    # The project's compiler option does not propagate to header consumers.
    Test-Header 'source-utf8-consumer-cp936' "$results/source-utf8/include" '.936' -Fail
    Invoke-Logged 'apply-ascii-patch' 'git' @('-C', $source, 'apply', "$root/winlib-builder/patches/libiconv-ascii-header.patch")
    foreach ($header in 'iconv.h', 'iconv.h.in', 'iconv.h.build.in') {
        if ([IO.File]::ReadAllBytes("$source/source/include/$header").Where({ $_ -gt 127 }).Count) { throw "$header is not ASCII" }
    }
    Test-Header 'ascii-cp936' "$source/source/include" '.936'
    Test-Header 'ascii-utf8' "$source/source/include" 'utf-8'
    if ($nativeCompiler) { Test-Header 'ascii-native-cp936' "$source/source/include" '' -Cl $nativeCompiler }
    Build-Variant 'ascii-header' '.936'
    Test-Header 'ascii-installed-cp936' "$results/ascii-header/include" '.936'

    $exports = @{}
    foreach ($name in 'source-utf8', 'ascii-header') {
        $exports[$name] = @(Get-Content "$results/$name-exports.log" | ForEach-Object { if ($_ -match '^\s+\d+\s+[0-9A-F]+\s+[0-9A-F]+\s+(\S+)') { $Matches[1] } } | Sort-Object)
    }
    if ($exports['source-utf8'].Count -eq 0 -or (Compare-Object $exports['source-utf8'] $exports['ascii-header'])) { throw 'DLL exports changed' }
    $exports['ascii-header'] | Set-Content "$results/verified-exports.txt"
    Get-ChildItem "$results/ascii-header" -Recurse -File | Get-FileHash | Select-Object Path, Hash | ConvertTo-Json | Set-Content "$results/artifact-sha256.json"
    "PASS: $Toolset $Platform; source-encoding failure reproduced; both fixes built; ASCII installed header compiles under CP936; static/DLL conversions pass; exports unchanged." | Tee-Object -FilePath "$results/summary.txt" | Out-File $env:GITHUB_STEP_SUMMARY -Append
} finally {
    $rows | ConvertTo-Json -Depth 4 | Set-Content "$results/checks.json"
}
