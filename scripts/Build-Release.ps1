# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
param(
    [ValidatePattern('^$|^(0x)?[0-9a-fA-F]{1,4}u?$')][string]$UsbVid = '',
    [ValidatePattern('^$|^(0x)?[0-9a-fA-F]{1,4}u?$')][string]$BridgePid = '',
    [ValidatePattern('^$|^(0x)?[0-9a-fA-F]{1,4}u?$')][string]$MixerPid = '',
    [switch]$DevTestIds,
    [switch]$AllowDirty,
    [string]$DepsDir = ''
)
$ErrorActionPreference = 'Stop'

function Parse-HexId([string]$raw) {
    $clean = ($raw -replace '^0[xX]', '' -replace '[uU]$', '').Trim()
    return [Convert]::ToUInt16($clean, 16)
}

function Format-CDef([string]$raw) {
    $val = Parse-HexId $raw
    return ('0x{0:x4}u' -f $val)
}

$root = Split-Path $PSScriptRoot -Parent
$distSub = if ($DevTestIds) { 'dev' } else { 'release' }
$distDir = Join-Path (Join-Path $root 'dist') $distSub
New-Item -ItemType Directory -Force -Path $distDir | Out-Null

# Locate .deps directory (local first, then parent workspace if developing inside a fork/subproject)
$resolvedDeps = $null
$candidates = @()
if ($DepsDir) {
    $candidates += (Resolve-Path -LiteralPath $DepsDir).Path
} else {
    $candidates += (Join-Path $root '.deps')
    $parentRoot = Split-Path $root -Parent
    if ($parentRoot) {
        $candidates += (Join-Path $parentRoot '.deps')
    }
}
foreach ($cand in $candidates) {
    if (Test-Path -LiteralPath (Join-Path $cand 'bin/arm-none-eabi-gcc.exe')) {
        $resolvedDeps = $cand
        break
    }
}
if (!$resolvedDeps) {
    throw 'Could not locate .deps toolchain. Run .\scripts\Setup-Toolchain.ps1 first (or pass -DepsDir).'
}

# Read configured IDs from include/usb_ids.h for artifact checks
$usbIdsPath = Join-Path $root 'include/usb_ids.h'
$usbIdsText = Get-Content -Raw -LiteralPath $usbIdsPath
$headerVid = if ($usbIdsText -match '(?m)^#define\s+USB_VID\s+(0x[0-9a-fA-F]+u?)') { Parse-HexId $matches[1] } else { 0 }
$headerBridgePid = if ($usbIdsText -match '(?m)^#define\s+BRIDGE_USB_PID\s+(0x[0-9a-fA-F]+u?)') { Parse-HexId $matches[1] } else { 0 }
$headerMixerPid = if ($usbIdsText -match '(?m)^#define\s+MIXER_USB_PID\s+(0x[0-9a-fA-F]+u?)') { Parse-HexId $matches[1] } else { 0 }

$effVid = $headerVid
$effBridgePid = $headerBridgePid
$effMixerPid = $headerMixerPid
if ($DevTestIds) {
    $effVid = 0xcafe
    $effBridgePid = 0x401d
    $effMixerPid = 0x4026
}
if ($UsbVid)    { $effVid = Parse-HexId $UsbVid }
if ($BridgePid) { $effBridgePid = Parse-HexId $BridgePid }
if ($MixerPid)  { $effMixerPid = Parse-HexId $MixerPid }

if ($effVid -eq 0 -or $effBridgePid -eq 0 -or $effMixerPid -eq 0) {
    throw 'Authorized USB VID/PID not configured yet (0x0000). Set USB_VID, BRIDGE_USB_PID, and MIXER_USB_PID in include/usb_ids.h after official PID allocation (or pass -DevTestIds for local testing only).'
}
if (!$DevTestIds -and $effVid -eq 0xcafe) {
    throw 'Development test VID (0xCAFE) requires -DevTestIds and must never be packaged into a public release ZIP.'
}
if ($effBridgePid -eq $effMixerPid) {
    throw "BRIDGE_USB_PID and MIXER_USB_PID must be distinct (both were 0x$('{0:x4}' -f $effBridgePid))."
}
if ($effVid -ge 0xffff -or $effBridgePid -ge 0xffff -or $effMixerPid -ge 0xffff) {
    throw 'USB VID/PID must be in 0x0001..0xFFFE (0xFFFF is reserved).'
}
if (!$DevTestIds -and !$AllowDirty) {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw 'Git is required to verify a clean working tree before building a public release (install Git for Windows or pass -AllowDirty).'
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $global:LASTEXITCODE = 0
        $dirtyLines = & git -C $root status --porcelain 2>$null
        $gitRc = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($gitRc -ne 0) {
        throw "Failed to verify Git working tree status in '$root' (git status exited with code $gitRc). Ensure this is a valid Git checkout or pass -AllowDirty."
    }
    if ($dirtyLines) {
        throw 'Working tree has uncommitted modifications. Commit all changes before building a public release (or pass -AllowDirty).'
    }
}

$mappedDrives = @()
function Map-AsciiPath([string]$path) {
    if ($path -notmatch '[^\x00-\x7f]') { return $path }
    $used = [IO.Directory]::GetLogicalDrives()
    $letter = @('R','S','T','U','V','W','X','Y','Z') | Where-Object { $used -notcontains "${_}:\" } | Select-Object -First 1
    if ($letter) {
        $drive = "${letter}:"
        $null = & subst.exe $drive $path 2>&1
        if ($LASTEXITCODE -eq 0) {
            $script:mappedDrives += $drive
            return "$drive\"
        }
    }
    $fso = New-Object -ComObject Scripting.FileSystemObject
    $short = $fso.GetFolder($path).ShortPath
    if ($short -and ($short -notmatch '[^\x00-\x7f]')) {
        return $short
    }
    throw "Could not map non-ASCII path to ASCII drive: $path"
}

$beforeTestRoot = $env:BRIDGE_TEST_ROOT
$beforeDepsDir = $env:BRIDGE_DEPS_DIR
$oldPath = $env:PATH

try {
    $asciiRoot = Map-AsciiPath $root
    $rootWithSep = $root.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar
    if ($resolvedDeps.Equals($root, [StringComparison]::OrdinalIgnoreCase) -or
        $resolvedDeps.StartsWith($rootWithSep, [StringComparison]::OrdinalIgnoreCase)) {
        $relDeps = $resolvedDeps.Substring($root.Length).TrimStart('\', '/')
        $asciiDeps = Join-Path $asciiRoot $relDeps
    } else {
        $depsParent = Split-Path $resolvedDeps -Parent
        $depsLeaf = Split-Path $resolvedDeps -Leaf
        $asciiDepsParent = Map-AsciiPath $depsParent
        $asciiDeps = Join-Path $asciiDepsParent $depsLeaf
    }

    $posixRoot = ($asciiRoot.TrimEnd('\')) -replace '\\', '/'
    $posixDeps = ($asciiDeps.TrimEnd('\')) -replace '\\', '/'
    $cmake = "$posixDeps/cmake-3.31.6-windows-x86_64/bin/cmake.exe"
    $ninja = "$posixDeps/ninja/ninja.exe"
    $arm = "$posixDeps/bin"
    $python = "$posixDeps/python/python.exe"
    $pioasmDir = "$posixDeps/sdk-tools/pioasm"
    $picotoolDir = "$posixDeps/picotool/picotool"
    $picoSdkDir = "$posixDeps/pico-sdk"
    $tinyUsbDir = "$posixDeps/tinyusb"
    $nodeDir = "$posixDeps/node-v22.14.0-win-x64"

    foreach ($p in @($cmake, $ninja, "$arm/arm-none-eabi-gcc.exe", $python, $picoSdkDir, $tinyUsbDir)) {
        if (!(Test-Path -LiteralPath $p)) {
            throw "Missing required dependency: $p. Run .\scripts\Setup-Toolchain.ps1 first."
        }
    }

    $extraNodePath = if (Test-Path -LiteralPath $nodeDir) { "$nodeDir;" } else { '' }
    $env:PATH = "$arm;$posixDeps/python;$pioasmDir;$extraNodePath$oldPath"
    $env:BRIDGE_TEST_ROOT = $asciiRoot
    $env:BRIDGE_DEPS_DIR = $asciiDeps

    Write-Host 'Running tx-bridge & rx-mixer ARM unit tests, WebHID JS checks & repository hygiene audit...'
    & $python "$posixRoot/tests/test_tx_bridge_arm.py"
    if ($LASTEXITCODE) { throw 'test_tx_bridge_arm.py failed' }
    & $python "$posixRoot/tests/test_rx_dsp_arm.py"
    if ($LASTEXITCODE) { throw 'test_rx_dsp_arm.py failed' }
    & $python "$posixRoot/tests/test_web_tool.py"
    if ($LASTEXITCODE) { throw 'test_web_tool.py failed' }
    # Validate the header only when it actually carries configured IDs; CLI-supplied IDs never touch the source tree.
    $headerHasIds = ($headerVid -ne 0 -or $headerBridgePid -ne 0 -or $headerMixerPid -ne 0)
    $cleanArgs = @('--allow-build-dirs')
    if ($headerHasIds) { $cleanArgs += '--allow-configured-usb-ids' }
    & $python "$posixRoot/tests/verify_release_clean.py" @cleanArgs
    if ($LASTEXITCODE) { throw 'verify_release_clean.py failed' }

    $cmakeDefs = @(
        "-DPICO_SDK_PATH=$picoSdkDir",
        "-DPICO_TINYUSB_PATH=$tinyUsbDir",
        "-DCMAKE_MAKE_PROGRAM=$ninja",
        "-DPICO_TOOLCHAIN_PATH=$arm",
        "-DPython3_EXECUTABLE=$python",
        "-DPython_EXECUTABLE=$python",
        "-Dpicotool_DIR=$picotoolDir",
        "-Dpioasm_DIR=$pioasmDir",
        '-DPICO_BOARD=pico2',
        '-DCMAKE_BUILD_TYPE=Release'
    )
    if ($DevTestIds) {
        $cmakeDefs += '-DALLOW_DEV_USB_IDS=1'
        $cmakeDefs += "-DUSB_VID=$(Format-CDef ('0x{0:x4}' -f $effVid))"
        $cmakeDefs += "-DBRIDGE_USB_PID=$(Format-CDef ('0x{0:x4}' -f $effBridgePid))"
        $cmakeDefs += "-DMIXER_USB_PID=$(Format-CDef ('0x{0:x4}' -f $effMixerPid))"
    } else {
        if ($UsbVid)    { $cmakeDefs += "-DUSB_VID=$(Format-CDef $UsbVid)" }
        if ($BridgePid) { $cmakeDefs += "-DBRIDGE_USB_PID=$(Format-CDef $BridgePid)" }
        if ($MixerPid)  { $cmakeDefs += "-DMIXER_USB_PID=$(Format-CDef $MixerPid)" }
    }

    # 1. Build Switch-side TX bridge (Pico 2 H)
    $txBin = "$posixRoot/build-tx-bridge"
    Write-Host 'Configuring & building tx-bridge (switch2_usb_bridge)...'
    & $cmake --fresh -S "$posixRoot/firmware/tx-bridge" -B $txBin -G Ninja @cmakeDefs
    if ($LASTEXITCODE) { throw 'CMake configure failed for tx-bridge' }
    & $cmake --build $txBin --parallel 4
    if ($LASTEXITCODE) { throw 'Build failed for tx-bridge' }

    $vidHex = ('{0:x4}' -f $effVid)
    $txPidHex = ('{0:x4}' -f $effBridgePid)
    & $python "$posixRoot/tests/check_tx_artifact.py" "$txBin/switch2_usb_bridge.elf" "$txBin/switch2_usb_bridge.uf2" $vidHex $txPidHex
    if ($LASTEXITCODE) { throw 'tx-bridge artifact check failed' }

    # 2. Build PC-side RX Audio Pack Mixer (Pico 2 H)
    $rxBin = "$posixRoot/build-rx-mixer"
    Write-Host 'Configuring & building rx-mixer (pico_audio_pack)...'
    & $cmake --fresh -S "$posixRoot/firmware/rx-mixer" -B $rxBin -G Ninja @cmakeDefs
    if ($LASTEXITCODE) { throw 'CMake configure failed for rx-mixer' }
    & $cmake --build $rxBin --parallel 4
    if ($LASTEXITCODE) { throw 'Build failed for rx-mixer' }

    $rxPidHex = ('{0:x4}' -f $effMixerPid)
    & $python "$posixRoot/tests/check_rx_artifact.py" "$rxBin/pico_audio_pack.elf" "$rxBin/pico_audio_pack.uf2" $vidHex $rxPidHex
    if ($LASTEXITCODE) { throw 'rx-mixer artifact check failed' }

    $txUf2 = Join-Path $distDir 'biwamasu-mixer-tx.uf2'
    $rxUf2 = Join-Path $distDir 'biwamasu-mixer-rx.uf2'
    $webHtml = Join-Path $root 'web/index.html'
    Copy-Item -LiteralPath "$txBin/switch2_usb_bridge.uf2" -Destination $txUf2 -Force
    Copy-Item -LiteralPath "$rxBin/pico_audio_pack.uf2"    -Destination $rxUf2 -Force

    # Stage self-contained GitHub Pages directory (index.html + same-origin .uf2 binaries + full OSS license notices)
    $distWeb = Join-Path $distDir 'web'
    if (Test-Path -LiteralPath $distWeb) {
        Remove-Item -Recurse -Force -LiteralPath $distWeb
    }
    New-Item -ItemType Directory -Force -Path (Join-Path $distWeb 'licenses') | Out-Null
    Copy-Item -LiteralPath $webHtml -Destination (Join-Path $distWeb 'index.html') -Force
    Copy-Item -LiteralPath $txUf2, $rxUf2 -Destination $distWeb -Force
    Copy-Item -LiteralPath (Join-Path $root 'LICENSE'), (Join-Path $root 'THIRD_PARTY_NOTICES.md') -Destination $distWeb -Force
    Get-ChildItem -LiteralPath (Join-Path $root 'licenses') -File |
        Copy-Item -Destination (Join-Path $distWeb 'licenses') -Force

    # Package self-contained GitHub Releases archive (zero .exe binaries, POSIX forward-slash ZIP paths)
    $bundleRoot = Join-Path $distDir 'bundle'
    if (Test-Path -LiteralPath $bundleRoot) {
        Remove-Item -Recurse -Force -LiteralPath $bundleRoot
    }
    $bundleDir = Join-Path $bundleRoot 'biwamasu-mixer'
    foreach ($sub in @('web', 'web/licenses', 'scripts', 'include', 'presets', 'images', 'hardware', 'licenses', 'docs')) {
        New-Item -ItemType Directory -Force -Path (Join-Path $bundleDir $sub) | Out-Null
    }
    Copy-Item -LiteralPath $txUf2, $rxUf2, (Join-Path $root 'README.md'), (Join-Path $root 'LICENSE'), (Join-Path $root 'THIRD_PARTY_NOTICES.md'), (Join-Path $root 'SECURITY.md') -Destination $bundleDir -Force
    Copy-Item -LiteralPath $webHtml -Destination (Join-Path $bundleDir 'web/index.html') -Force
    Copy-Item -LiteralPath $txUf2, $rxUf2, (Join-Path $root 'LICENSE'), (Join-Path $root 'THIRD_PARTY_NOTICES.md') -Destination (Join-Path $bundleDir 'web') -Force
    Copy-Item -LiteralPath (Join-Path $root 'scripts/Control-BiwamasuMixer.ps1') -Destination (Join-Path $bundleDir 'scripts') -Force
    Copy-Item -LiteralPath (Join-Path $root 'presets/sample-peace.txt') -Destination (Join-Path $bundleDir 'presets') -Force
    Copy-Item -LiteralPath (Join-Path $root 'docs/USB_PID_APPLICATION.md') -Destination (Join-Path $bundleDir 'docs') -Force
    Get-ChildItem -LiteralPath (Join-Path $root 'images') -File |
        Where-Object { $_.Extension -in @('.jpg', '.png', '.svg') } |
        Copy-Item -Destination (Join-Path $bundleDir 'images') -Force
    Copy-Item -LiteralPath (Join-Path $root 'hardware/schematic.svg'), (Join-Path $root 'hardware/README.md') -Destination (Join-Path $bundleDir 'hardware') -Force
    $licFiles = Get-ChildItem -LiteralPath (Join-Path $root 'licenses') -File
    $licFiles | Copy-Item -Destination (Join-Path $bundleDir 'licenses') -Force
    $licFiles | Copy-Item -Destination (Join-Path $bundleDir 'web/licenses') -Force

    # Stamp only the first (default) #define of each ID so the ALLOW_DEV_USB_IDS block keeps its dev values.
    function Set-FirstUsbDefine([string]$text, [string]$name, [int]$value) {
        $rx = [regex]::new("(?m)^(#define\s+$name\s+)0x[0-9a-fA-F]+u?")
        return $rx.Replace($text, ('${1}' + ('0x{0:x4}u' -f $value)), 1)
    }
    $stampedUsbIds = Set-FirstUsbDefine $usbIdsText 'USB_VID' $effVid
    $stampedUsbIds = Set-FirstUsbDefine $stampedUsbIds 'BRIDGE_USB_PID' $effBridgePid
    $stampedUsbIds = Set-FirstUsbDefine $stampedUsbIds 'MIXER_USB_PID' $effMixerPid
    [IO.File]::WriteAllText((Join-Path $bundleDir 'include/usb_ids.h'), $stampedUsbIds, [Text.UTF8Encoding]::new($false))

    $txHash = (Get-FileHash -LiteralPath $txUf2 -Algorithm SHA256).Hash.ToLowerInvariant()
    $rxHash = (Get-FileHash -LiteralPath $rxUf2 -Algorithm SHA256).Hash.ToLowerInvariant()
    $webHash = (Get-FileHash -LiteralPath (Join-Path $distWeb 'index.html') -Algorithm SHA256).Hash.ToLowerInvariant()
    $webTxHash = (Get-FileHash -LiteralPath (Join-Path $distWeb 'biwamasu-mixer-tx.uf2') -Algorithm SHA256).Hash.ToLowerInvariant()
    $webRxHash = (Get-FileHash -LiteralPath (Join-Path $distWeb 'biwamasu-mixer-rx.uf2') -Algorithm SHA256).Hash.ToLowerInvariant()
    $cliHash = (Get-FileHash -LiteralPath (Join-Path $root 'scripts/Control-BiwamasuMixer.ps1') -Algorithm SHA256).Hash.ToLowerInvariant()
    $sumsLines = @(
        "$txHash  biwamasu-mixer-tx.uf2",
        "$rxHash  biwamasu-mixer-rx.uf2",
        "$webHash  web/index.html",
        "$webTxHash  web/biwamasu-mixer-tx.uf2",
        "$webRxHash  web/biwamasu-mixer-rx.uf2",
        "$cliHash  scripts/Control-BiwamasuMixer.ps1"
    ) -join "`n"
    [IO.File]::WriteAllText((Join-Path $bundleDir 'SHA256SUMS.txt'), "$sumsLines`n", [Text.UTF8Encoding]::new($false))

    $zipName = if ($DevTestIds) { 'biwamasu-mixer-dev-do-not-distribute.zip' } else { 'biwamasu-mixer-release.zip' }
    $zipPath = Join-Path $distDir $zipName
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -Force -LiteralPath $zipPath }

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zipStream = [IO.File]::Open($zipPath, [IO.FileMode]::Create)
    try {
        $archive = New-Object System.IO.Compression.ZipArchive($zipStream, [IO.Compression.ZipArchiveMode]::Create, $false)
        try {
            $bundleBaseLen = $bundleRoot.TrimEnd('\', '/').Length + 1
            foreach ($file in (Get-ChildItem -LiteralPath $bundleRoot -Recurse -File | Sort-Object FullName)) {
                $entryRel = $file.FullName.Substring($bundleBaseLen) -replace '\\', '/'
                [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($archive, $file.FullName, $entryRel, [IO.Compression.CompressionLevel]::Optimal)
            }
        } finally {
            $archive.Dispose()
        }
    } finally {
        $zipStream.Dispose()
    }
    Remove-Item -Recurse -Force -LiteralPath $bundleRoot

    $zipHash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $distDir 'SHA256SUMS.txt'), "$sumsLines`n$zipHash  $zipName`n", [Text.UTF8Encoding]::new($false))

    if ($DevTestIds) {
        Write-Warning 'Built with -DevTestIds (0xCAFE test IDs) into dist/dev/. Do NOT distribute these UF2 binaries or dev ZIP publicly.'
    }

    Get-FileHash -LiteralPath $txUf2, $rxUf2, (Join-Path $distWeb 'index.html'), $zipPath -Algorithm SHA256 |
        Format-Table -AutoSize
} finally {
    $env:PATH = $oldPath
    $env:BRIDGE_TEST_ROOT = $beforeTestRoot
    $env:BRIDGE_DEPS_DIR = $beforeDepsDir
    foreach ($d in $mappedDrives) {
        & subst.exe $d /D | Out-Null
    }
}
