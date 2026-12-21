# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
# Portable build toolchain setup under .deps/ only. No installers, registry edits, or system PATH changes.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
# git rev-parse legitimately exits 1 on an unborn HEAD; never let PowerShell 7.4+ turn that into a terminating error.
$PSNativeCommandUseErrorActionPreference = $false
$root = Split-Path $PSScriptRoot -Parent
Push-Location $root
try {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        throw 'Git is required to fetch pinned Pico SDK and TinyUSB commits. Install Git for Windows and retry.'
    }
    New-Item -ItemType Directory -Force .deps | Out-Null
    $downloads = @(
        @('cmake.zip',     'https://github.com/Kitware/CMake/releases/download/v3.31.6/cmake-3.31.6-windows-x86_64.zip', '.deps',               '.deps/cmake-3.31.6-windows-x86_64/bin/cmake.exe'),
        @('ninja.zip',     'https://github.com/ninja-build/ninja/releases/download/v1.12.1/ninja-win.zip',                  '.deps/ninja',         '.deps/ninja/ninja.exe'),
        @('arm.zip',       'https://developer.arm.com/-/media/Files/downloads/gnu/14.2.rel1/binrel/arm-gnu-toolchain-14.2.rel1-mingw-w64-x86_64-arm-none-eabi.zip', '.deps', '.deps/bin/arm-none-eabi-gcc.exe'),
        @('python.zip',    'https://www.python.org/ftp/python/3.13.2/python-3.13.2-embed-amd64.zip',                        '.deps/python',        '.deps/python/python.exe'),
        @('picotool.zip',  'https://github.com/raspberrypi/pico-sdk-tools/releases/download/v2.2.0-4/picotool-2.2.0-a4-x64-win.zip', '.deps/picotool', '.deps/picotool/picotool/picotool.exe'),
        @('sdk-tools.zip', 'https://github.com/raspberrypi/pico-sdk-tools/releases/download/v2.2.0-4/pico-sdk-tools-2.2.0-x64-win.zip', '.deps/sdk-tools', '.deps/sdk-tools/pioasm/pioasm.exe'),
        @('unicorn.zip',   'https://files.pythonhosted.org/packages/70/3d/de7be9bd1addabe6d8a1369381f8a080400c349850e978689c5e18287957/unicorn-2.1.4-cp37-abi3-win_amd64.whl', '.deps/boundary-test', '.deps/boundary-test/unicorn/__init__.py'),
        @('node.zip',      'https://nodejs.org/dist/v22.14.0/node-v22.14.0-win-x64.zip',                                    '.deps',               '.deps/node-v22.14.0-win-x64/node.exe')
    )
    $lockPath = Join-Path $root 'tools/downloads.sha256.json'
    if (!(Test-Path -LiteralPath $lockPath)) {
        throw "Required SHA-256 lock file missing: $lockPath"
    }
    $lock = Get-Content -Raw -LiteralPath $lockPath | ConvertFrom-Json
    foreach ($d in $downloads) {
        $zip = Join-Path '.deps' $d[0]
        $stamp = "$zip.extracted.sha256"
        $expected = $lock.($d[0])
        if (!$expected) {
            throw "Missing SHA-256 lock entry for $($d[0]) in $lockPath"
        }
        if ((Test-Path -LiteralPath $zip) -and ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected)) {
            Write-Host "Removing incomplete or corrupt $($d[0]) and downloading again..."
            Remove-Item -Force -LiteralPath $zip
            if (Test-Path -LiteralPath $stamp) { Remove-Item -Force -LiteralPath $stamp }
        }
        if (!(Test-Path -LiteralPath $zip)) {
            Write-Host "Downloading $($d[0])..."
            $part = "$zip.part"
            Invoke-WebRequest -UseBasicParsing $d[1] -OutFile $part
            Move-Item -Force -LiteralPath $part -Destination $zip
            if ((Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash -ne $expected) {
                throw "Checksum mismatch: $zip. Delete the incomplete file and retry."
            }
            if (Test-Path -LiteralPath $stamp) { Remove-Item -Force -LiteralPath $stamp }
        }
        $alreadyExtracted = (Test-Path -LiteralPath $stamp) -and
                            (Test-Path -LiteralPath $d[3]) -and
                            ((Get-Content -Raw -LiteralPath $stamp).Trim() -eq $expected)
        if (-not $alreadyExtracted) {
            Expand-Archive -LiteralPath $zip -DestinationPath $d[2] -Force
            [IO.File]::WriteAllText((Join-Path $PWD.Path $stamp), "$expected`n", [Text.UTF8Encoding]::new($false))
        }
    }

    $repos = @(
        @('pico-sdk', 'https://github.com/raspberrypi/pico-sdk.git', 'a1438dff1d38bd9c65dbd693f0e5db4b9ae91779'),
        @('tinyusb',  'https://github.com/hathach/tinyusb.git',       '8692556e335a0bf3b0a054a959efd2a3ee677cb6')
    )
    foreach ($r in $repos) {
        $dir = ".deps/$($r[0])"
        if (!(Test-Path -LiteralPath "$dir/.git")) {
            git init $dir
            if ($LASTEXITCODE) { throw "git init failed for $dir" }
            git -C $dir remote add origin $r[1]
        }
        if (git -C $dir status --porcelain) { throw "Local dependency edits detected in $dir" }
        $head = git -C $dir rev-parse --verify -q HEAD
        if ($head -ne $r[2]) {
            git -C $dir fetch --depth 1 origin $r[2]
            if ($LASTEXITCODE) { throw "Dependency fetch failed for $dir" }
            git -C $dir checkout --detach $r[2]
            if ($LASTEXITCODE) { throw "Dependency checkout failed for $dir" }
        }
    }

    Write-Host 'Toolchain ready. Configure include/usb_ids.h, then run: .\scripts\Build-Release.ps1'
} finally {
    Pop-Location
}
