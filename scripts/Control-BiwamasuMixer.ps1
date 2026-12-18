# SPDX-License-Identifier: MIT
# Copyright (c) 2026 mugicha_xtx
<#
.SYNOPSIS
    Control and inspect Biwamasu Mixer (RX / TX) via Windows Vendor HID.
.DESCRIPTION
    Manages volumes, 11-band parametric EQ, profiles (RAM instant switch vs explicit Flash save),
    mic reverse-send, diagnostics, and software BOOTSEL entry without third-party drivers.
.NOTES
    Safe Firmware Update Procedure via CLI (-Bootsel):
    - Standard firmware updates should use the Web Setting Tool (web/index.html).
    - When updating via CLI / automation on a Pico Omnibus setup (all 40 pins wired in parallel),
      NEVER place both TX (Pico 1) and RX (Pico 2) into BOOTSEL mode at the same time to avoid
      flashing the wrong board and causing GPIO output contention.
    - Always update ONE board at a time:
      1) Run -Bootsel for one board (this script refuses if an RP2350 BOOTSEL device is already present).
      2) Flash the matching .uf2 (biwamasu-mixer-rx.uf2 or biwamasu-mixer-tx.uf2) via RP2350 drive or picotool.
      3) Confirm the board has rebooted back into normal HID mode before running -Bootsel on the second board.
    - Profile switches (-Slot) and mic-send toggles (-MicSend) apply immediately in RAM with zero capture dropout.
      Explicit Flash persistence (-Save, -SaveToSlot, -FactoryResetAll) should be run while OBS capture is stopped.
#>
param(
    [ValidateRange(1, 6)][Nullable[int]]$Slot = $null,
    [ValidateRange(1, 6)][Nullable[int]]$SaveToSlot = $null,
    [string]$ProfileName = '',
    [Nullable[double]]$MasterDb = $null,
    [Nullable[double]]$GameDb = $null,
    [Nullable[double]]$PcTrimDb = $null,
    [ValidateSet('', 'On', 'Off')][string]$MicSend = '',
    [Nullable[double]]$MicSendDb = $null,
    [Nullable[double]]$PreampDb = $null,
    [ValidateSet('', 'On', 'Off')][string]$Eq = '',
    [ValidateSet('', 'All', 'GameOnly')][string]$EqTarget = '',
    [ValidateSet('', 'On', 'Off')][string]$MuteMaster = '',
    [ValidateSet('', 'On', 'Off')][string]$MuteGame = '',
    [ValidateSet('', 'On', 'Off')][string]$MutePc = '',
    [ValidateSet('', 'On', 'Off')][string]$MuteMicSend = '',
    [string]$PeaceFile = '',
    [ValidateSet('', 'On', 'Off')][string]$TestTone = '',
    [ValidateRange(0, 600)][int]$TestToneSeconds = 0,
    [ValidatePattern('^$|^(0x)?[0-9a-fA-F]{1,4}u?$')][string]$UsbVid = '',
    [ValidatePattern('^$|^(0x)?[0-9a-fA-F]{1,4}u?$')][string]$UsbPid = '',
    [switch]$TargetTx,
    [switch]$DevTestIds,
    [switch]$ListProfiles,
    [switch]$ShowEq,
    [switch]$Save,
    [switch]$ForceSaveDuringCapture,
    [switch]$Revert,
    [switch]$ResetDefaults,
    [switch]$FactoryResetAll,
    [switch]$ClearClips,
    [switch]$Bootsel,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'

function Format-IdHex([string]$raw) {
    $clean = ($raw -replace '^0[xX]', '' -replace '[uU]$', '').Trim()
    return ('{0:x4}' -f [Convert]::ToUInt16($clean, 16))
}

$root = Split-Path $PSScriptRoot -Parent
$usbIdsPath = Join-Path $root 'include/usb_ids.h'
$vidHex = '0000'
$rxPidHex = '0000'
$txPidHex = '0000'
if (Test-Path -LiteralPath $usbIdsPath) {
    $idsText = Get-Content -Raw -LiteralPath $usbIdsPath
    if ($idsText -match '#define\s+USB_VID\s+(0x[0-9a-fA-F]+u?)') { $vidHex = Format-IdHex $matches[1] }
    if ($idsText -match '#define\s+MIXER_USB_PID\s+(0x[0-9a-fA-F]+u?)') { $rxPidHex = Format-IdHex $matches[1] }
    if ($idsText -match '#define\s+BRIDGE_USB_PID\s+(0x[0-9a-fA-F]+u?)') { $txPidHex = Format-IdHex $matches[1] }
}
if ($DevTestIds) {
    $vidHex = 'cafe'
    $rxPidHex = '4026'
    $txPidHex = '401d'
}
$pidHex = if ($TargetTx) { $txPidHex } else { $rxPidHex }
if ($UsbVid) { $vidHex = Format-IdHex $UsbVid }
if ($UsbPid) { $pidHex = Format-IdHex $UsbPid }

$csharpSource = @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using Microsoft.Win32.SafeHandles;

public static class BiwamasuHid {
    [DllImport("hid.dll")] static extern void HidD_GetHidGuid(out Guid g);
    [DllImport("setupapi.dll", CharSet = CharSet.Unicode)] static extern IntPtr SetupDiGetClassDevs(ref Guid g, string e, IntPtr p, uint f);
    [DllImport("setupapi.dll")] static extern bool SetupDiEnumDeviceInterfaces(IntPtr s, IntPtr d, ref Guid g, uint n, ref IFACE i);
    [DllImport("setupapi.dll", CharSet = CharSet.Unicode)] static extern bool SetupDiGetDeviceInterfaceDetail(IntPtr s, ref IFACE i, IntPtr b, uint z, out uint needed, IntPtr d);
    [DllImport("setupapi.dll")] static extern bool SetupDiDestroyDeviceInfoList(IntPtr s);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern SafeFileHandle CreateFile(string p, uint a, uint share, IntPtr sec, uint mode, uint flags, IntPtr t);
    [DllImport("hid.dll", SetLastError = true)] static extern bool HidD_SetFeature(SafeFileHandle h, byte[] b, int n);
    [DllImport("hid.dll", SetLastError = true)] static extern bool HidD_GetFeature(SafeFileHandle h, byte[] b, int n);
    [DllImport("hid.dll", SetLastError = true)] static extern bool HidD_GetAttributes(SafeFileHandle h, ref ATTRS a);

    [StructLayout(LayoutKind.Sequential)]
    struct ATTRS {
        public int size;
        public ushort vid;
        public ushort pid;
        public ushort ver;
    }

    [StructLayout(LayoutKind.Sequential)]
    struct IFACE {
        public uint size;
        public Guid guid;
        public uint flags;
        public UIntPtr reserved;
    }

    public static SafeFileHandle OpenDevice(string vidHex, string pidHex) {
        Guid g;
        HidD_GetHidGuid(out g);
        IntPtr set = SetupDiGetClassDevs(ref g, null, IntPtr.Zero, 0x12);
        if (set == new IntPtr(-1)) throw new IOException("HID enumeration failed");
        string needle = "vid_" + vidHex + "&pid_" + pidHex;
        SafeFileHandle chosen = null;
        try {
            for (uint n = 0; ; n++) {
                IFACE iface = new IFACE();
                iface.size = (uint)Marshal.SizeOf(typeof(IFACE));
                if (!SetupDiEnumDeviceInterfaces(set, IntPtr.Zero, ref g, n, ref iface)) break;
                uint size;
                SetupDiGetDeviceInterfaceDetail(set, ref iface, IntPtr.Zero, 0, out size, IntPtr.Zero);
                if (size < 8) continue;
                IntPtr b = Marshal.AllocHGlobal((int)size);
                try {
                    Marshal.WriteInt32(b, IntPtr.Size == 8 ? 8 : 6);
                    if (!SetupDiGetDeviceInterfaceDetail(set, ref iface, b, size, out size, IntPtr.Zero)) continue;
                    string path = Marshal.PtrToStringUni(IntPtr.Add(b, 4));
                    if (path == null || path.IndexOf(needle, StringComparison.OrdinalIgnoreCase) < 0) continue;
                    SafeFileHandle h = CreateFile(path, 0x80000000, 3, IntPtr.Zero, 3, 0, IntPtr.Zero);
                    if (h.IsInvalid) { h.Dispose(); continue; }
                    if (chosen != null) { h.Dispose(); chosen.Dispose(); throw new IOException("Multiple matching Biwamasu devices connected"); }
                    chosen = h;
                } finally {
                    Marshal.FreeHGlobal(b);
                }
            }
            if (chosen == null) throw new IOException("Biwamasu device (VID_" + vidHex.ToUpperInvariant() + "&PID_" + pidHex.ToUpperInvariant() + ") not found. Connect USB to PC.");
            return chosen;
        } catch {
            if (chosen != null) chosen.Dispose();
            throw;
        } finally {
            SetupDiDestroyDeviceInfoList(set);
        }
    }

    private static ushort _tagSeq = (ushort)((Environment.TickCount & 0x7fff) | 1);
    public static ushort LastSentTag { get; private set; }

    private static uint ComputeCrc32(byte[] buf, int offset, int len) {
        uint c = 0xffffffffu;
        for (int i = 0; i < len; i++) {
            c ^= buf[offset + i];
            for (int k = 0; k < 8; k++) {
                c = ((c & 1u) != 0) ? ((c >> 1) ^ 0xedb88320u) : (c >> 1);
            }
        }
        return ~c;
    }

    private static ushort NextTag() {
        _tagSeq++;
        if (_tagSeq == 0) _tagSeq = 1;
        return _tagSeq;
    }

    public static byte[] ExchangeHandle(SafeFileHandle chosen, byte[] command, bool readBack, string expectedMagic) {
        if (command != null) {
            byte[] send = new byte[64];
            int copyLen = Math.Min(command.Length, 56);
            Array.Copy(command, 0, send, 1, copyLen);
            ushort tag = NextTag();
            send[1 + 56] = 0xb2;
            send[1 + 57] = (byte)(tag & 0xff);
            send[1 + 58] = (byte)((tag >> 8) & 0xff);
            uint crc = ComputeCrc32(send, 1, 59);
            send[1 + 59] = (byte)(crc & 0xff);
            send[1 + 60] = (byte)((crc >> 8) & 0xff);
            send[1 + 61] = (byte)((crc >> 16) & 0xff);
            send[1 + 62] = (byte)((crc >> 24) & 0xff);
            LastSentTag = tag;
            if (!HidD_SetFeature(chosen, send, 64)) {
                throw new IOException("HID SetFeature failed: " + Marshal.GetLastWin32Error());
            }
        }
        if (!readBack) return new byte[64];
        byte[] data = new byte[64];
        if (!HidD_GetFeature(chosen, data, data.Length)) {
            throw new IOException("HID GetFeature failed: " + Marshal.GetLastWin32Error());
        }
        string sig = Encoding.ASCII.GetString(data, 1, 4);
        if (!string.IsNullOrEmpty(expectedMagic) && sig != expectedMagic) {
            throw new IOException("Unexpected HID protocol signature '" + sig + "' (expected '" + expectedMagic + "')");
        }
        return data;
    }

    public static byte[] Exchange(string vidHex, string pidHex, byte[] command, bool readBack, string expectedMagic) {
        using (SafeFileHandle chosen = OpenDevice(vidHex, pidHex)) {
            return ExchangeHandle(chosen, command, readBack, expectedMagic);
        }
    }

    public static void ExchangeBatch(string vidHex, string pidHex, byte[][] commands) {
        using (SafeFileHandle chosen = OpenDevice(vidHex, pidHex)) {
            for (int i = 0; i < commands.Length; i++) {
                ExchangeHandle(chosen, commands[i], false, null);
            }
        }
    }

    public static byte[] ReadPage(string vidHex, string pidHex, int page) {
        using (SafeFileHandle chosen = OpenDevice(vidHex, pidHex)) {
            for (int retry = 0; retry < 4; retry++) {
                byte[] data = ExchangeHandle(chosen, new byte[] { 0x10, (byte)page }, true, "UAP2");
                if (data[5] == 2 && data[6] == page) return data;
                System.Threading.Thread.Sleep(5);
            }
            throw new IOException("HID page read mismatch on page " + page);
        }
    }

    public static ushort ReadFirmwareBcd(string vidHex, string pidHex) {
        using (SafeFileHandle chosen = OpenDevice(vidHex, pidHex)) {
            ATTRS a = new ATTRS();
            a.size = Marshal.SizeOf(typeof(ATTRS));
            return HidD_GetAttributes(chosen, ref a) ? a.ver : (ushort)0;
        }
    }
}
'@

if (-not ('BiwamasuHid' -as [type])) {
    Add-Type -TypeDefinition $csharpSource -Language CSharp
}

function Normalize-EqToken([string]$raw) {
    if ($null -eq $raw) { return '' }
    $sb = New-Object System.Text.StringBuilder $raw.Length
    foreach ($ch in $raw.ToCharArray()) {
        $code = [int][char]$ch
        if ($code -ge 0xFF01 -and $code -le 0xFF5E) { $ch = [char]($code - 0xFEE0); $code = [int][char]$ch }
        if ($code -in @(0x2212, 0x2013, 0x2014, 0x2010, 0x2011, 0xFE63)) { $ch = '-' }
        elseif ($code -eq 0x3000) { $ch = ' ' }
        [void]$sb.Append($ch)
    }
    return $sb.ToString().Trim()
}

function Parse-StrictDouble([string]$raw, [string]$desc) {
    $s = Normalize-EqToken $raw
    if ($s.Contains(',')) {
        if ($s -notmatch '^[+-]?[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?$') {
            throw "Invalid decimal comma in $desc ('$raw'); use '.' as decimal separator."
        }
        $s = $s.Replace(',', '')
    }
    $val = 0.0
    if (-not [double]::TryParse($s, [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$val) -or
        [double]::IsNaN($val) -or [double]::IsInfinity($val)) {
        throw "Invalid numeric value in $desc ('$raw')"
    }
    return $val
}

function Convert-BwOctToQ([double]$bw, [string]$desc) {
    if ([double]::IsNaN($bw) -or [double]::IsInfinity($bw) -or $bw -le 0.02 -or $bw -gt 20.0) {
        throw "Out-of-range BW Oct in $desc"
    }
    $pow2 = [Math]::Pow(2.0, $bw)
    return [Math]::Sqrt($pow2) / ($pow2 - 1.0)
}

# P2-04: Exact Equalizer APO BiQuadFilter shelf conversion (slope dB/oct and corner-to-center frequency)
function Convert-ShelfToRbjCenterQ {
    param(
        [bool]$IsLow,
        [double]$Freq,
        [double]$GainDb,
        [Nullable[double]]$Q = $null,
        [Nullable[double]]$SlopeDb = $null,
        [bool]$IsCorner = $false,
        [string]$Desc = 'Filter'
    )
    $A = [Math]::Pow(10.0, $GainDb / 40.0)
    $aInv = $A + (1.0 / $A)
    [double]$outQ = 0.0
    [double]$S = 0.9
    if ($null -ne $Q) {
        $outQ = [double]$Q
        if ([double]::IsNaN($outQ) -or [double]::IsInfinity($outQ) -or $outQ -le 0.0) {
            throw "${Desc}: invalid Q value ($outQ)"
        }
        if ($IsCorner) {
            $sInv = (1.0 / ($outQ * $outQ) - 2.0) / $aInv + 1.0
            if ([double]::IsNaN($sInv) -or [double]::IsInfinity($sInv) -or $sInv -le 0.0) {
                throw "${Desc}: corner-frequency shelf with Q=$outQ cannot be represented as center-frequency LSC/HSC."
            }
            $S = 1.0 / $sInv
        }
    } else {
        $S = if ($null -eq $SlopeDb) { 0.9 } else { [double]$SlopeDb / 12.0 }
        if ([double]::IsNaN($S) -or [double]::IsInfinity($S) -or $S -le 0.0) {
            throw "${Desc}: invalid shelf slope ($SlopeDb dB)"
        }
        $rad = $aInv * (1.0 / $S - 1.0) + 2.0
        if ([double]::IsNaN($rad) -or [double]::IsInfinity($rad) -or $rad -le 0.0) {
            throw "${Desc}: shelf slope ($SlopeDb dB at Gain $GainDb dB) is mathematically unrepresentable in RBJ shelf."
        }
        $outQ = 1.0 / [Math]::Sqrt($rad)
    }
    [double]$outFc = $Freq
    if ($IsCorner) {
        $factor = [Math]::Pow(10.0, [Math]::Abs($GainDb) / (80.0 * $S))
        if ([double]::IsNaN($factor) -or [double]::IsInfinity($factor) -or $factor -le 0.0) {
            throw "${Desc}: corner-to-center frequency shift overflow."
        }
        $outFc = if ($IsLow) { $Freq * $factor } else { $Freq / $factor }
    }
    return [PSCustomObject]@{ Fc = $outFc; Q = $outQ }
}

function Parse-PeaceBandDefs {
    param([string]$Path)
    if (!(Test-Path -LiteralPath $Path)) { throw "Peace file not found: $Path" }
    $lines = @(Get-Content -Encoding UTF8 -LiteralPath $Path)
    $isIni = $Path.EndsWith('.peace', [StringComparison]::OrdinalIgnoreCase)
    $presetCommentName = ''
    foreach ($line in $lines) {
        if ($line -match '^\s*FilterCurve:') {
            throw 'Audacity FilterCurve export is not supported. Load your .peace file or EqualizerAPO .txt directly.'
        }
        if ($line -match '^\s*\[(Frequencies|General)\]\s*$') { $isIni = $true }
        if (!$presetCommentName -and $line -match '^\s*#\s*Preset\s*:\s*(.+)$') {
            $presetCommentName = $matches[1].Trim()
        }
    }

    $preampDb = 0.0
    $specs = @()
    if ($isIni) {
        $peaceUnsupported = @{
            1 = 'LPQ (Low-Pass)'; 2 = 'HPQ (High-Pass)'; 3 = 'BP (Band-Pass)';
            6 = 'NO (Notch)'; 7 = 'AP (All-Pass)';
            10 = 'BWLP (Butterworth LP)'; 11 = 'BWHP (Butterworth HP)';
            12 = 'LRLP (Linkwitz-Riley LP)'; 13 = 'LRHP (Linkwitz-Riley HP)'
        }
        $sec = ''
        $freqs = @{}; $gains = @{}; $quals = @{}; $filts = @{}; $dis = @{}; $chPreAmps = @{}
        for ($ln = 0; $ln -lt $lines.Count; $ln++) {
            $t = $lines[$ln].Trim()
            if (!$t -or $t.StartsWith(';') -or $t.StartsWith('#')) { continue }
            if ($t -match '^\[([^\]]+)\]$') { $sec = $matches[1].Trim(); continue }
            # #18: Reject GraphicEQ=1 and asymmetric [Speakers] / per-channel PreAmp in .peace INI files.
            if ($t -match '^GraphicEQ\s*=\s*(.+)$') {
                $gv = (Normalize-EqToken $matches[1]).ToLowerInvariant()
                if ($gv -and $gv -notin @('0', 'false', 'off')) {
                    throw "Line $($ln + 1): GraphicEQ mode .peace presets are not supported (parametric EQ only)."
                }
                continue
            }
            if ($sec -ieq 'Speakers' -and $t -match '^[^=]+=\s*(.*)$') {
                $sv = (Normalize-EqToken $matches[1]).ToUpperInvariant()
                if ($sv -notin @('', '0', 'ALL', 'L R', 'R L', '1 2', 'FL FR', 'STEREO', 'ALL SPEAKERS')) {
                    throw "Line $($ln + 1): Asymmetric or per-speaker [Speakers] setting ('$t') in .peace file is not supported."
                }
                continue
            }
            if ($sec -ieq 'General' -and $t -match '^PreAmp(\d*)\s*=\s*(.+)$') {
                if ($matches[1]) {
                    $chPreAmps[[int]$matches[1]] = Parse-StrictDouble $matches[2] "Line $($ln + 1) PreAmp$($matches[1])"
                } else {
                    $preampDb = Parse-StrictDouble $matches[2] "Line $($ln + 1) PreAmp"
                }
            } elseif ($sec -ieq 'Frequencies' -and $t -match '^(?:Frequency)?(\d+)\s*=\s*(.+)$') {
                $freqs[[int]$matches[1]] = Parse-StrictDouble $matches[2] "Line $($ln + 1) Frequency"
            } elseif ($sec -ieq 'Gains' -and $t -match '^(?:Gain)?(\d+)\s*=\s*(.+)$') {
                $gains[[int]$matches[1]] = Parse-StrictDouble $matches[2] "Line $($ln + 1) Gain"
            } elseif ($sec -ieq 'Qualities' -and $t -match '^(?:Quality)?(\d+)\s*=\s*(.+)$') {
                $quals[[int]$matches[1]] = Parse-StrictDouble $matches[2] "Line $($ln + 1) Quality"
            } elseif ($sec -ieq 'Filters' -and $t -match '^(?:Filter)?(\d+)\s*=\s*([+-]?\d+)$') {
                $filts[[int]$matches[1]] = [int]$matches[2]
            } elseif ($sec -ieq 'Disabled' -and $t -match '^(?:Disabled)?(\d+)\s*=\s*(\d+)$') {
                if ([int]$matches[2] -ne 0) { $dis[[int]$matches[1]] = $true }
            }
        }
        if ($chPreAmps.Count -gt 1) {
            $firstPre = $null
            foreach ($pv in $chPreAmps.Values) {
                if ($null -eq $firstPre) { $firstPre = $pv }
                elseif ([Math]::Abs($pv - $firstPre) -gt 0.001) {
                    throw "Asymmetric per-channel PreAmp values in .peace file are not supported."
                }
            }
        }
        foreach ($sIdx in ($freqs.Keys | Sort-Object)) {
            $desc = "Peace slider $sIdx"
            $rawFc = $freqs[$sIdx]
            $gdb = if ($gains.ContainsKey($sIdx)) { $gains[$sIdx] } else { 0.0 }
            $fcode = if ($filts.ContainsKey($sIdx)) { $filts[$sIdx] } else { 0 }
            $enabled = (-not $dis.ContainsKey($sIdx))
            if ($fcode -lt 0) { continue }

            $kind = 'PK'
            [double]$outFc = $rawFc
            [double]$outQ = 1.41
            if ($fcode -eq 0) {
                $kind = 'PK'
                $outQ = if ($quals.ContainsKey($sIdx)) { $quals[$sIdx] } else { 1.41 }
            } elseif ($fcode -eq 4 -or $fcode -eq 5) {
                $kind = if ($fcode -eq 4) { 'LSC' } else { 'HSC' }
                if ($enabled) {
                    $conv = Convert-ShelfToRbjCenterQ -IsLow ($kind -eq 'LSC') -Freq $rawFc -GainDb $gdb -SlopeDb 10.8 -IsCorner $false -Desc $desc
                    $outFc = $conv.Fc; $outQ = $conv.Q
                } else { $outQ = 0.71 }
            } elseif ($fcode -eq 8 -or $fcode -eq 9) {
                $kind = if ($fcode -eq 8) { 'LSC' } else { 'HSC' }
                if ($enabled) {
                    $slopeDb = if ($quals.ContainsKey($sIdx)) { $quals[$sIdx] } else { 10.8 }
                    $conv = Convert-ShelfToRbjCenterQ -IsLow ($kind -eq 'LSC') -Freq $rawFc -GainDb $gdb -SlopeDb $slopeDb -IsCorner $false -Desc $desc
                    $outFc = $conv.Fc; $outQ = $conv.Q
                } else { $outQ = 0.71 }
            } elseif ($fcode -eq 14 -or $fcode -eq 15) {
                $kind = if ($fcode -eq 14) { 'LSC' } else { 'HSC' }
                $outQ = if ($quals.ContainsKey($sIdx)) { $quals[$sIdx] } else { 0.7071 }
            } elseif ($fcode -eq 16 -or $fcode -eq 17) {
                $kind = if ($fcode -eq 16) { 'LSC' } else { 'HSC' }
                $qVal = if ($quals.ContainsKey($sIdx)) { $quals[$sIdx] } else { 0.7071 }
                if ($enabled) {
                    $conv = Convert-ShelfToRbjCenterQ -IsLow ($kind -eq 'LSC') -Freq $rawFc -GainDb $gdb -Q $qVal -IsCorner $true -Desc $desc
                    $outFc = $conv.Fc; $outQ = $conv.Q
                } else { $outQ = $qVal }
            } else {
                # P2-04: Never silently drop active unsupported filters (including Gain=0 LPF/HPF).
                if (-not $enabled) { continue }
                $fname = if ($peaceUnsupported.ContainsKey($fcode)) { $peaceUnsupported[$fcode] } else { "code $fcode" }
                throw "${desc}: unsupported Peace filter type ($fname). Only PK / LSC / HSC are supported."
            }
            $specs += [PSCustomObject]@{ Kind = $kind; Enabled = $enabled; Fc = $outFc; Gain = $gdb; Q = $outQ; Desc = $desc }
        }
    } else {
        for ($ln = 0; $ln -lt $lines.Count; $ln++) {
            $lineDesc = "Line $($ln + 1)"
            $rawLine = Normalize-EqToken $lines[$ln]
            if (!$rawLine -or $rawLine.StartsWith('```') -or $rawLine.StartsWith('#') -or $rawLine.StartsWith(';') -or $rawLine.StartsWith('//')) { continue }
            $norm = ($rawLine -replace '^([-*>・•])\s*', '').Trim('`').Trim()
            $norm = ($norm -replace '\*\*|__', '') -replace '\s+(?:#|;|//).*$', ''
            $norm = $norm.Trim()
            if (!$norm) { continue }

            if ($norm -match '^Channel\s*:\s*(.+)$') {
                $chSpec = $matches[1].Trim().ToUpperInvariant()
                if ($chSpec -notin @('ALL', 'L R', 'R L', '1 2', 'FL FR')) {
                    throw "${lineDesc}: Per-channel EQ ('$rawLine') is not supported; use stereo/ALL filters."
                }
                continue
            }
            # #18: Allow benign 'Device: all' emitted by Peace, while rejecting specific Device selectors.
            if ($norm -match '^Device\s*:\s*(.+)$') {
                if ($matches[1].Trim().ToLowerInvariant() -eq 'all') { continue }
                throw "${lineDesc}: Specific Device directive ('$rawLine') is not supported; only 'Device: all' is allowed."
            }
            if ($norm -match '^(GraphicEQ|Include|Convolution|If|ElseIf|Eval|Stage|Copy|Delay|LoudnessCorrection|VSTPlugin)\s*:' -or
                $norm -match '^(Else|EndIf)\s*:?\s*$') {
                throw "${lineDesc}: Unsupported Equalizer APO directive ('$rawLine') in $Path"
            }
            if ($norm -match '^Pre-?\s*amp(?:\s*:|\s+)') {
                if ($norm -notmatch '^Preamp\s*:\s*([^\s]+)\s*dB\s*$') {
                    throw "${lineDesc}: Malformed Preamp directive ('$rawLine')"
                }
                $preampDb += Parse-StrictDouble $matches[1] "$lineDesc Preamp"
                continue
            }
            if ($norm -match '^Filter(?:\s*\d*)?(?:\s*:|\s+(?:ON|OFF)\b)') {
                if ($norm -notmatch '^Filter\s*\d*\s*:\s*(ON|OFF)\s+([A-Za-z0-9]+)(?:\s+(.*))?$') {
                    throw "${lineDesc}: Malformed Filter directive ('$rawLine')"
                }
                $isOn = ($matches[1].ToUpperInvariant() -eq 'ON')
                $rawKind = $matches[2].ToUpperInvariant()
                $rest = if ($matches[3]) { $matches[3].Trim() } else { '' }
                if ($rawKind -eq 'NONE') { continue }
                if ($rawKind -notin @('PK', 'PEQ', 'LSC', 'LS', 'LSQ', 'HSC', 'HS', 'HSQ')) {
                    if (-not $isOn) { continue }
                    throw "${lineDesc}: Unsupported active filter type '$rawKind' ('$rawLine'). Only PK / LSC / HSC are supported."
                }
                $isShelf = ($rawKind -notin @('PK', 'PEQ'))
                $kind = if ($rawKind -in @('LSC', 'LS', 'LSQ')) { 'LSC' } elseif ($rawKind -in @('HSC', 'HS', 'HSQ')) { 'HSC' } else { 'PK' }

                # P2-04: Support Equalizer APO shelf slope syntax, e.g. 'ON LSC 10.8 dB Fc 300 Hz Gain 5.0 dB'
                [Nullable[double]]$slopeDb = $null
                if ($rest -match '^([+-]?\d+(?:\.\d+)?)\s*dB(?:\s+(.*))?$') {
                    if (-not $isShelf) {
                        if (-not $isOn) { continue }
                        throw "${lineDesc}: Slope parameter is not valid for PK filter ('$rawLine')"
                    }
                    $slopeDb = Parse-StrictDouble $matches[1] "$lineDesc Slope"
                    $rest = if ($matches[2]) { $matches[2].Trim() } else { '' }
                }

                if ($rest -notmatch '^Fc\s+([^\s]+)\s*Hz\s+Gain\s+([^\s]+)\s*dB(?:\s+(?:Q\s+([^\s]+)|BW\s+Oct\s+([^\s]+)))?\s*$') {
                    if (-not $isOn) { continue }
                    throw "${lineDesc}: Malformed Filter parameters ('$rawLine')"
                }
                $rawFc = Parse-StrictDouble $matches[1] "$lineDesc Fc"
                $gdb = Parse-StrictDouble $matches[2] "$lineDesc Gain"
                $qTok = $matches[3]
                $bwTok = $matches[4]

                if ($null -ne $slopeDb -and ($qTok -or $bwTok)) {
                    if (-not $isOn) { continue }
                    throw "${lineDesc}: Cannot combine slope (dB) with Q / BW Oct ('$rawLine')"
                }
                if ($isShelf -and $bwTok) {
                    if (-not $isOn) { continue }
                    throw "${lineDesc}: BW Oct is not supported for shelf filter '$rawKind' ('$rawLine'); use Q or slope (dB)."
                }

                [double]$outFc = $rawFc
                [double]$outQ = if ($kind -eq 'PK') { 1.41 } else { 0.71 }
                if (-not $isShelf) {
                    if ($qTok) { $outQ = Parse-StrictDouble $qTok "$lineDesc Q" }
                    elseif ($bwTok) { $outQ = Convert-BwOctToQ (Parse-StrictDouble $bwTok "$lineDesc BW Oct") $lineDesc }
                } else {
                    $hasExplicitShape = ($null -ne $slopeDb) -or [bool]$qTok
                    $isCorner = ($rawKind -in @('LS', 'HS', 'LSQ', 'HSQ')) -and $hasExplicitShape
                    if ($isOn) {
                        [Nullable[double]]$qVal = if ($qTok) { Parse-StrictDouble $qTok "$lineDesc Q" } else { $null }
                        $conv = Convert-ShelfToRbjCenterQ -IsLow ($kind -eq 'LSC') -Freq $rawFc -GainDb $gdb -Q $qVal -SlopeDb $slopeDb -IsCorner $isCorner -Desc $lineDesc
                        $outFc = $conv.Fc; $outQ = $conv.Q
                    } elseif ($qTok) {
                        $outQ = Parse-StrictDouble $qTok "$lineDesc Q"
                    }
                }
                $specs += [PSCustomObject]@{ Kind = $kind; Enabled = $isOn; Fc = $outFc; Gain = $gdb; Q = $outQ; Desc = $lineDesc }
                continue
            }
        }
    }

    if ($preampDb -lt -36.0 -or $preampDb -gt 12.0) {
        throw "Preamp ($preampDb dB) is out of supported range (-36.0 .. +12.0 dB)"
    }
    if ($specs.Count -eq 0) { throw "No active PK/LSC/HSC filters found in $Path" }
    if ($specs.Count -gt 11) {
        $nonZero = @($specs | Where-Object { $_.Enabled -and [Math]::Abs($_.Gain) -gt 0.001 })
        $rest    = @($specs | Where-Object { -not ($_.Enabled -and [Math]::Abs($_.Gain) -gt 0.001) })
        if ($nonZero.Count -gt 11) { throw "Found $($nonZero.Count) non-zero filters, maximum supported is 11" }
        $specs = @($nonZero + $rest) | Select-Object -First 11
    }

    foreach ($s in $specs) {
        if (-not $s.Enabled) { continue }
        if ($s.Fc -lt 10.0 -or $s.Fc -gt 23500.0 -or $s.Gain -lt -30.0 -or $s.Gain -gt 24.0 -or $s.Q -lt 0.10 -or $s.Q -gt 20.0) {
            throw "$($s.Desc): Filter out of supported range (Fc=$([Math]::Round($s.Fc, 2)) Hz, Gain=$($s.Gain) dB, Q=$([Math]::Round($s.Q, 4)))"
        }
    }

    $defaultFc = @(31.5, 63.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 12000.0, 16000.0)
    while ($specs.Count -lt 11) {
        $idx = $specs.Count
        $specsKind = if ($idx -eq 0) { 'LSC' } elseif ($idx -eq 10) { 'HSC' } else { 'PK' }
        $specs += [PSCustomObject]@{
            Kind = $specsKind
            Enabled = $false
            Fc = $defaultFc[$idx]
            Gain = 0.0
            Q = if ($specsKind -eq 'PK') { 1.41 } else { 0.71 }
        }
    }

    return [ordered]@{
        PresetName = $presetCommentName
        PreampDb = [Math]::Round($preampDb, 2)
        Bands = $specs
    }
}

function Clamp-Int32([double]$val, [int]$minVal, [int]$maxVal) {
    if ([double]::IsNaN($val)) { throw 'Numeric value is NaN' }
    # Clamp as double first so [int] never overflows on extreme input.
    if ($val -le $minVal) { return $minVal }
    if ($val -ge $maxVal) { return $maxVal }
    return [int][Math]::Round($val, [MidpointRounding]::AwayFromZero)
}

function Format-UsbBcdVersion([uint16]$bcd) {
    if ($bcd -eq 0) { return $null }
    $majHi = ($bcd -shr 12) -band 0xF
    $majLo = ($bcd -shr 8) -band 0xF
    $min = ($bcd -shr 4) -band 0xF
    $pat = $bcd -band 0xF
    $maj = if ($majHi -gt 9 -or $majLo -gt 9 -or $min -gt 9 -or $pat -gt 9) { ($bcd -shr 8) -band 0xFF } else { $majHi * 10 + $majLo }
    return "v$maj.$min.$pat"
}

function Peak-ToDbfs([uint16]$peak) {
    if ($peak -eq 0) { return -120.0 }
    return [Math]::Round(20.0 * [Math]::Log10([double]$peak / 32768.0), 1)
}

function Clamp-Double([double]$val, [double]$minVal, [double]$maxVal, [double]$fallback) {
    if ([double]::IsNaN($val) -or [double]::IsInfinity($val)) { return $fallback }
    if ($val -lt $minVal) { return $minVal }
    if ($val -gt $maxVal) { return $maxVal }
    return $val
}

function Clamp-TrimDbX100([double]$dbVal) {
    return Clamp-Int32 ($dbVal * 100.0) -2500 2500
}

function Encode-Band12B($band) {
    $b = New-Object byte[] 12
    $b[0] = switch ($band.Kind) { 'LSC' { 1 } 'HSC' { 2 } default { 0 } }
    $b[1] = if ($band.Enabled) { [byte]1 } else { [byte]0 }
    # #19: Clamp Fc/Q/Gain even on disabled bands so RX 0x42 batch validation never rejects the whole batch.
    $gVal = Clamp-Double ([double]$band.Gain) -30.0 24.0 0.0
    $fcVal = Clamp-Double ([double]$band.Fc) 10.0 23500.0 1000.0
    $defQ = if ($band.Kind -eq 'PK') { 1.41 } else { 0.71 }
    $qVal = Clamp-Double ([double]$band.Q) 0.10 20.0 $defQ
    $gX100 = Clamp-Int32 ($gVal * 100.0) -3000 2400
    [Array]::Copy([BitConverter]::GetBytes([int16]$gX100), 0, $b, 2, 2)
    [Array]::Copy([BitConverter]::GetBytes([single]$fcVal), 0, $b, 4, 4)
    [Array]::Copy([BitConverter]::GetBytes([single]$qVal), 0, $b, 8, 4)
    return $b
}

function Decode-Band12B([byte[]]$raw, [int]$offset, [int]$bandNum) {
    $typeCode = $raw[$offset]
    $kind = switch ($typeCode) { 1 { 'LSC' } 2 { 'HSC' } default { 'PK' } }
    $enabled = ($raw[$offset + 1] -ne 0)
    $gainDb = [Math]::Round([BitConverter]::ToInt16($raw, $offset + 2) / 100.0, 2)
    $fcHz = [Math]::Round([double][BitConverter]::ToSingle($raw, $offset + 4), 2)
    $qVal = [Math]::Round([double][BitConverter]::ToSingle($raw, $offset + 8), 3)
    return [ordered]@{
        Band = $bandNum
        Type = $kind
        Enabled = $enabled
        FcHz = $fcHz
        GainDb = $gainDb
        Q = $qVal
    }
}

function Decode-NullTermUtf8([byte[]]$raw, [int]$offset, [int]$maxLen) {
    $len = 0
    while ($len -lt $maxLen -and $raw[$offset + $len] -ne 0) { $len++ }
    if ($len -eq 0) { return '' }
    return [Text.Encoding]::UTF8.GetString($raw, $offset, $len)
}

# P2-05: Prevent entering BOOTSEL on a second board when an RP2350 BOOTSEL device is already attached (Omnibus safety).
function Find-ExistingRp2350BootselDevices {
    $found = New-Object System.Collections.Generic.List[string]
    try {
        $pnp = @(Get-CimInstance -ClassName Win32_PnPEntity -Filter "PNPDeviceID LIKE '%VID_2E8A&PID_000F%'" -ErrorAction SilentlyContinue)
        foreach ($d in $pnp) {
            if ($d -and $d.PNPDeviceID) { $found.Add("USB:$($d.PNPDeviceID)") }
        }
    } catch {}
    try {
        $vols = @(Get-CimInstance -ClassName Win32_LogicalDisk -Filter "VolumeName = 'RP2350'" -ErrorAction SilentlyContinue)
        foreach ($v in $vols) {
            if ($v -and $v.DeviceID) { $found.Add("VOL:$($v.DeviceID) (RP2350)") }
        }
    } catch {}
    return $found.ToArray()
}

function Assert-NoExistingRp2350Bootsel([string[]]$ExistingDevices) {
    if ($ExistingDevices -and $ExistingDevices.Count -gt 0) {
        $list = $ExistingDevices -join ', '
        throw "Refusing -Bootsel: an RP2350 BOOTSEL device is already present on this PC ($list). Never place both TX and RX into BOOTSEL simultaneously on Pico Omnibus. Flash and reboot the first board back to normal mode before entering BOOTSEL on the second board."
    }
}

if ($CheckOnly) {
    $samplePeace = Join-Path $root 'presets/sample-peace.txt'
    $parsed = if (Test-Path -LiteralPath $samplePeace) { Parse-PeaceBandDefs -Path $samplePeace } else { $null }

    # #18 / #19 / P2-04 / P2-05 self-checks: disabled band clamping, shared EQ import fixture parity, and BOOTSEL guard
    $clampedRaw = Encode-Band12B ([PSCustomObject]@{ Kind = 'PK'; Enabled = $false; Fc = 0.0; Gain = 99.0; Q = 0.0 })
    $clampedFc = [BitConverter]::ToSingle($clampedRaw, 4)
    $clampedQ  = [BitConverter]::ToSingle($clampedRaw, 8)
    $clampedOk = ($clampedFc -ge 10.0 -and $clampedFc -le 23500.0 -and $clampedQ -ge 0.10 -and $clampedQ -le 20.0)

    $tmpDir = Join-Path ([IO.Path]::GetTempPath()) ("biwamasu-cli-check-" + [Guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
    $parserParityOk = $true
    $sharedFixtureCount = 0
    try {
        $fGood = Join-Path $tmpDir 'good.txt'
        [IO.File]::WriteAllText($fGood, "Device: all`nPreamp: -3.0 dB // comment`nFilter 1: ON PK Fc 1000 Hz Gain 2.0 dB Q 1.41 // note`n", [Text.UTF8Encoding]::new($false))
        $pgGood = Parse-PeaceBandDefs -Path $fGood
        if ($pgGood.PreampDb -ne -3.0 -or $pgGood.Bands[0].Fc -ne 1000.0) { $parserParityOk = $false }

        foreach ($badCase in @(
            @{ Name = 'bad-dev.txt'; Body = "Device: Headphones`nFilter 1: ON PK Fc 1000 Hz Gain 2.0 dB Q 1.41`n" },
            @{ Name = 'bad-pre.txt'; Body = "Preamp -6.0 dB`nFilter 1: ON PK Fc 1000 Hz Gain 2.0 dB Q 1.41`n" },
            @{ Name = 'bad-geq.peace'; Body = "[General]`nGraphicEQ=1`n[Frequencies]`nFrequency1=1000`n[Gains]`nGain1=3`n" },
            @{ Name = 'bad-spk.peace'; Body = "[Speakers]`nSpeakerId0=L`n[Frequencies]`nFrequency1=1000`n[Gains]`nGain1=3`n" }
        )) {
            $fp = Join-Path $tmpDir $badCase.Name
            [IO.File]::WriteAllText($fp, $badCase.Body, [Text.UTF8Encoding]::new($false))
            $threw = $false
            try { $null = Parse-PeaceBandDefs -Path $fp } catch { $threw = $true }
            if (-not $threw) { $parserParityOk = $false }
        }

        $sharedPath = Join-Path $root 'tests/eq_import_cases.json'
        if (Test-Path -LiteralPath $sharedPath) {
            $shared = Get-Content -Raw -Encoding UTF8 -LiteralPath $sharedPath | ConvertFrom-Json
            foreach ($vc in $shared.valid) {
                $ext = if ($vc.isIni) { '.peace' } else { '.txt' }
                $fp = Join-Path $tmpDir ("valid_" + $vc.name + $ext)
                [IO.File]::WriteAllText($fp, [string]$vc.body, [Text.UTF8Encoding]::new($false))
                $res = Parse-PeaceBandDefs -Path $fp
                if ([Math]::Abs($res.PreampDb - [double]$vc.preampDb) -gt 0.01) { $parserParityOk = $false }
                for ($bi = 0; $bi -lt $vc.expectBands.Count; $bi++) {
                    $eb = $vc.expectBands[$bi]
                    $gb = $res.Bands[$bi]
                    if ($gb.Kind -ne $eb.kind -or $gb.Enabled -ne [bool]$eb.enabled) { $parserParityOk = $false }
                    if ([Math]::Abs($gb.Fc - [double]$eb.fc) -gt [double]$eb.fcTol) { $parserParityOk = $false }
                    if ([Math]::Abs($gb.Gain - [double]$eb.gain) -gt 0.01) { $parserParityOk = $false }
                    if ([Math]::Abs($gb.Q - [double]$eb.q) -gt [double]$eb.qTol) { $parserParityOk = $false }
                }
                $sharedFixtureCount++
            }
            foreach ($ic in $shared.invalid) {
                $ext = if ($ic.isIni) { '.peace' } else { '.txt' }
                $fp = Join-Path $tmpDir ("invalid_" + $ic.name + $ext)
                [IO.File]::WriteAllText($fp, [string]$ic.body, [Text.UTF8Encoding]::new($false))
                $threw = $false
                try { $null = Parse-PeaceBandDefs -Path $fp } catch { $threw = $true }
                if (-not $threw) { $parserParityOk = $false }
                $sharedFixtureCount++
            }
        }
    } finally {
        Remove-Item -Recurse -Force -LiteralPath $tmpDir -ErrorAction SilentlyContinue
    }

    $bootselGuardOk = $true
    try { Assert-NoExistingRp2350Bootsel @() } catch { $bootselGuardOk = $false }
    $bootselBlocked = $false
    try { Assert-NoExistingRp2350Bootsel @('USB:USB\VID_2E8A&PID_000F\0001') } catch { $bootselBlocked = $true }
    if (-not $bootselBlocked) { $bootselGuardOk = $false }

    $trimClampOk = ((Clamp-TrimDbX100 -60.0) -eq -2500) -and ((Clamp-TrimDbX100 -25.0) -eq -2500) -and ((Clamp-TrimDbX100 25.0) -eq 2500) -and ((Clamp-TrimDbX100 30.0) -eq 2500)

    $passed = ($null -ne ('BiwamasuHid' -as [type])) -and ($null -ne $parsed) -and $clampedOk -and $parserParityOk -and $trimClampOk -and $bootselGuardOk
    [ordered]@{
        CheckOnlyPassed = $passed
        HidClassCompiled = ($null -ne ('BiwamasuHid' -as [type]))
        SamplePeaceLoaded = ($null -ne $parsed)
        DisabledBandClampOk = $clampedOk
        ParserParityOk = $parserParityOk
        SharedEqFixtures = $sharedFixtureCount
        BootselGuardOk = $bootselGuardOk
        TrimClampOk = $trimClampOk
        SamplePreampDb = if ($parsed) { $parsed.PreampDb } else { $null }
        SampleBandCount = if ($parsed) { $parsed.Bands.Count } else { 0 }
        TargetUsbVid = "0x$vidHex"
        TargetUsbPid = "0x$pidHex"
    } | ConvertTo-Json -Depth 3
    exit $(if ($passed) { 0 } else { 1 })
}

if ($vidHex -eq '0000' -or $pidHex -eq '0000') {
    throw 'USB VID/PID in include/usb_ids.h is still 0x0000. Configure your official IDs in include/usb_ids.h, or pass -DevTestIds (or -UsbVid / -UsbPid) when testing development firmware.'
}

if ($Bootsel) {
    Assert-NoExistingRp2350Bootsel (Find-ExistingRp2350BootselDevices)
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x7f, 0xa5), $false, $null)
    $roleMsg = if ($TargetTx) { 'Switch 2 side (Pico 1 / TX)' } else { 'PC side (Pico 2 / RX)' }
    Write-Host "Sent BOOTSEL command to $roleMsg. Flash the matching .uf2 and verify normal-mode reboot before switching the other board."
    exit 0
}

if ($TargetTx) {
    $rxOnlyParams = @('Slot', 'SaveToSlot', 'ProfileName', 'MasterDb', 'GameDb', 'PcTrimDb', 'MicSend', 'MicSendDb', 'PreampDb',
        'Eq', 'EqTarget', 'MuteMaster', 'MuteGame', 'MutePc', 'MuteMicSend', 'PeaceFile', 'TestTone', 'TestToneSeconds', 'ListProfiles',
        'ShowEq', 'Save', 'Revert', 'ResetDefaults', 'FactoryResetAll', 'ClearClips')
    $ignored = @($PSBoundParameters.Keys | Where-Object { $_ -in $rxOnlyParams })
    if ($ignored.Count -gt 0) {
        throw "-TargetTx only reads Pico1 status; these PC-side (Pico2) options cannot be combined with it: $($ignored -join ', ')"
    }
    $txRaw = [BiwamasuHid]::Exchange($vidHex, $pidHex, $null, $true, 'S2B5')
    $txBcd = [uint16]($txRaw[8] -bor ([uint16]$txRaw[61] -shl 8))
    $lbits = $txRaw[7]
    [ordered]@{
        Device = 'Biwamasu Mixer TX (Pico1)'
        FirmwareVersion = Format-UsbBcdVersion $txBcd
        TxSpeakerState = $txRaw[6]
        ReverseUartLinkOk = (($lbits -band 1) -ne 0)
        Switch2UsbMicEnabled = (($lbits -band 4) -ne 0)
        Switch2MicStreaming = (($lbits -band 2) -ne 0)
        CallbackMaxUs = [BitConverter]::ToUInt32($txRaw, 9)
        LoopMaxUs = [BitConverter]::ToUInt32($txRaw, 13)
        QueueAgeMaxUs = [BitConverter]::ToUInt32($txRaw, 17)
        SpeakerBadPackets = [BitConverter]::ToUInt32($txRaw, 25)
        SpeakerDrops = [BitConverter]::ToUInt32($txRaw, 29)
        MicUartAudioPkts = [BitConverter]::ToUInt32($txRaw, 41)
        MicUartHeartbeats = [BitConverter]::ToUInt32($txRaw, 45)
        MicUartCrcErrors = [BitConverter]::ToUInt32($txRaw, 49)
        MicUsbPackets = [BitConverter]::ToUInt32($txRaw, 53)
        MicUnderflows = [BitConverter]::ToUInt32($txRaw, 57)
    } | ConvertTo-Json
    exit 0
}

# #19: Retry-tolerant HID reads so Flash sector erase stalls (W25Q32RV up to ~400 ms) never crash the CLI.
function Read-PageWithRetry([int]$Page, [int]$MaxAttempts = 25, [int]$DelayMs = 60) {
    $lastErr = $null
    for ($i = 0; $i -lt $MaxAttempts; $i++) {
        try {
            return [BiwamasuHid]::ReadPage($vidHex, $pidHex, $Page)
        } catch {
            $lastErr = $_
            Start-Sleep -Milliseconds $DelayMs
        }
    }
    throw $lastErr
}

function Wait-FlashOpComplete([uint32]$BeforeSaves, [uint16]$ExpectedOpId, [string]$OpLabel) {
    $deadline = [DateTime]::UtcNow.AddMilliseconds(2500)
    $lastErr = $null
    while ([DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 50
        try {
            $p0 = [BiwamasuHid]::ReadPage($vidHex, $pidHex, 0)
            $curSaves = [BitConverter]::ToUInt32($p0, 49)
            $curOpId  = [BitConverter]::ToUInt16($p0, 11)
            if ($curSaves -gt $BeforeSaves -and $curOpId -eq $ExpectedOpId) {
                return $p0
            }
        } catch {
            $lastErr = $_
        }
    }
    if ($null -ne $lastErr) { throw "Flash operation '$OpLabel' timed out after HID error: $($lastErr.Exception.Message)" }
    throw "Flash operation '$OpLabel' verification failed (FlashSaves remained $BeforeSaves, expected opId $ExpectedOpId)."
}

function Wait-Page0Condition([scriptblock]$Predicate, [string]$OpLabel) {
    $deadline = [DateTime]::UtcNow.AddMilliseconds(1500)
    $lastErr = $null
    while ([DateTime]::UtcNow -lt $deadline) {
        Start-Sleep -Milliseconds 30
        try {
            $p0 = [BiwamasuHid]::ReadPage($vidHex, $pidHex, 0)
            if (& $Predicate $p0) { return $p0 }
        } catch {
            $lastErr = $_
        }
    }
    if ($null -ne $lastErr) { throw "Operation '$OpLabel' timed out after HID error: $($lastErr.Exception.Message)" }
    throw "Operation '$OpLabel' did not reflect on device Page 0 within timeout."
}

function Assert-CaptureSafeForFlash([byte[]]$Page0, [string]$OpLabel) {
    $obsActive = (($Page0[7] -band 1) -ne 0)
    if ($obsActive -and -not $ForceSaveDuringCapture) {
        throw "Refusing Flash write '$OpLabel' while OBS/Line IN capture is active (would cause a ~35-40 ms capture dropout). Stop recording first, or pass -ForceSaveDuringCapture to override."
    }
}

if ($FactoryResetAll) {
    $preFr = Read-PageWithRetry 0
    Assert-CaptureSafeForFlash $preFr 'FactoryResetAll'
    $beforeFr = [BitConverter]::ToUInt32($preFr, 49)
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x52, 0xa5, 0x01), $false, $null)
    $null = Wait-FlashOpComplete $beforeFr ([BiwamasuHid]::LastSentTag) 'FactoryResetAll'
}

# #19 / P1-02: Only send 0x30 when switching to a DIFFERENT slot; 0x30 applies immediately in RAM with zero Flash write.
if ($null -ne $Slot) {
    $preSw = Read-PageWithRetry 0
    $curActiveSlot = ($preSw[8] -band 0x07) + 1
    if ($Slot -ne $curActiveSlot) {
        $targetZero = [byte]($Slot - 1)
        [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x30, $targetZero), $false, $null)
        $null = Wait-Page0Condition { param($p) (($p[8] -band 0x07) -eq $targetZero) } "SwitchSlot($Slot)"
    }
}

if ($ResetDefaults -and -not $FactoryResetAll) {
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x52, 0xa5, 0x00), $false, $null)
    Start-Sleep -Milliseconds 30
}

if ($Revert) {
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x51, 0xa5), $false, $null)
    Start-Sleep -Milliseconds 30
}

if ($ClearClips) {
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x53, 0xa5), $false, $null)
}

if ($TestTone -ne '') {
    $m = if ($TestTone -eq 'On') { [byte]1 } else { [byte]0 }
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x20, $m), $false, $null)
    if ($TestTone -eq 'On' -and $TestToneSeconds -eq 0) {
        Write-Warning 'Firmware test-tone safety timer auto-mutes after ~2.0 s without HID polling. Pass -TestToneSeconds <1..600> to sustain playback.'
    }
}

if ($MicSend -ne '') {
    # P1-02: 0x21 applies immediately in RAM with zero Flash erase; pass -Save when capture is stopped to persist.
    $ms = if ($MicSend -eq 'On') { [byte]1 } else { [byte]0 }
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x21, $ms), $false, $null)
    $null = Wait-Page0Condition { param($p) ((($p[63] -shr 1) -band 1) -eq $ms) } "MicSend($MicSend)"
}

if ($PeaceFile -ne '') {
    $eqData = Parse-PeaceBandDefs -Path $PeaceFile
    $preX100 = Clamp-Int32 ($eqData.PreampDb * 100.0) -3600 1200
    $batch = New-Object System.Collections.Generic.List[byte[]]

    $txId = [uint32]([DateTime]::UtcNow.Ticks -band 0x7fffffff)
    if ($txId -eq 0) { $txId = 1 }
    foreach ($chunk in @(@(0, 4, $false), @(4, 4, $false), @(8, 3, $true))) {
        $startB = $chunk[0]
        $cntB   = $chunk[1]
        $commit = $chunk[2]
        $cmd = New-Object byte[] 56
        $cmd[0] = 0x42
        $cmd[1] = [byte]($startB -bor ($cntB -shl 4) -bor $(if ($commit) { 0x80 } else { 0 }))
        [Array]::Copy([BitConverter]::GetBytes([int16]$preX100), 0, $cmd, 2, 2)
        for ($k = 0; $k -lt $cntB; $k++) {
            $bBytes = Encode-Band12B $eqData.Bands[$startB + $k]
            [Array]::Copy($bBytes, 0, $cmd, 4 + $k * 12, 12)
        }
        [Array]::Copy([BitConverter]::GetBytes([uint32]$txId), 0, $cmd, 52, 4)
        $batch.Add($cmd)
    }

    if ($ProfileName -eq '' -and $eqData.PresetName -ne '') {
        $ProfileName = $eqData.PresetName
    }
    [BiwamasuHid]::ExchangeBatch($vidHex, $pidHex, $batch.ToArray())
}

$doSave = $Save -or ($null -ne $SaveToSlot)
$utf8Name = $null
if ($ProfileName -ne '') {
    $encObj = [Text.Encoding]::UTF8
    $accBytes = New-Object System.Collections.Generic.List[byte]
    $enum = [Globalization.StringInfo]::GetTextElementEnumerator($ProfileName)
    while ($enum.MoveNext()) {
        $elemBytes = $encObj.GetBytes($enum.GetTextElement())
        if ($accBytes.Count + $elemBytes.Length -gt 31) { break }
        $accBytes.AddRange($elemBytes)
    }
    $utf8Name = $accBytes.ToArray()
    # When saving, the name travels with the 0x50 save command (applies to the destination slot atomically).
    # Otherwise rename only the live (RAM) name of the active profile.
    if (-not $doSave) {
        $ncmd = New-Object byte[] (2 + $utf8Name.Length)
        $ncmd[0] = 0x31
        $ncmd[1] = 0xff
        [Array]::Copy($utf8Name, 0, $ncmd, 2, $utf8Name.Length)
        [void][BiwamasuHid]::Exchange($vidHex, $pidHex, $ncmd, $false, $null)
    }
}

$needParamWrite = ($null -ne $MasterDb) -or
                  ($null -ne $GameDb) -or ($null -ne $PcTrimDb) -or ($null -ne $MicSendDb) -or
                  ($null -ne $PreampDb) -or ($Eq -ne '') -or ($EqTarget -ne '') -or
                  ($MuteMaster -ne '') -or ($MuteGame -ne '') -or ($MutePc -ne '') -or ($MuteMicSend -ne '')

if ($needParamWrite) {
    $cur0 = Read-PageWithRetry 0
    $curEqOn   = (($cur0[8] -band 0x80) -ne 0)
    $curTarget = ($cur0[63] -band 1)
    $curMute   = (($cur0[63] -shr 2) -band 0x0f)

    $curMaster = [BitConverter]::ToInt16($cur0, 9)
    $curGame   = [BitConverter]::ToInt16($cur0, 13)
    $curPc     = [BitConverter]::ToInt16($cur0, 15)
    $curMic    = [BitConverter]::ToInt16($cur0, 17)
    $curPre    = [BitConverter]::ToInt16($cur0, 19)

    $nextEqOn = if ($Eq -eq 'On') { $true } elseif ($Eq -eq 'Off') { $false } else { $curEqOn }
    $nextTarget = if ($EqTarget -eq 'GameOnly') { 1 } elseif ($EqTarget -eq 'All') { 0 } else { $curTarget }

    $nextMute = $curMute
    if ($MuteMaster -eq 'On') { $nextMute = $nextMute -bor 1 } elseif ($MuteMaster -eq 'Off') { $nextMute = $nextMute -band (-bnot 1) }
    if ($MuteGame -eq 'On')   { $nextMute = $nextMute -bor 2 } elseif ($MuteGame -eq 'Off')   { $nextMute = $nextMute -band (-bnot 2) }
    if ($MutePc -eq 'On')     { $nextMute = $nextMute -bor 4 } elseif ($MutePc -eq 'Off')     { $nextMute = $nextMute -band (-bnot 4) }
    if ($MuteMicSend -eq 'On'){ $nextMute = $nextMute -bor 8 } elseif ($MuteMicSend -eq 'Off'){ $nextMute = $nextMute -band (-bnot 8) }

    $masterX100 = if ($null -ne $MasterDb)  { Clamp-Int32 ($MasterDb * 100.0)  -8000 600  } else { [int]$curMaster }
    $gameX100   = if ($null -ne $GameDb)    { Clamp-TrimDbX100 $GameDb } else { [int]$curGame }
    $pcX100     = if ($null -ne $PcTrimDb)  { Clamp-TrimDbX100 $PcTrimDb } else { [int]$curPc }
    $micX100    = if ($null -ne $MicSendDb) { Clamp-TrimDbX100 $MicSendDb } else { [int]$curMic }
    $preX100    = if ($null -ne $PreampDb)  { Clamp-Int32 ($PreampDb * 100.0)  -3600 1200 } else { [int]$curPre }

    $flg = [byte]($(if ($nextEqOn) { 1 } else { 0 }) -bor
                  $(if ($nextTarget -eq 1) { 2 } else { 0 }) -bor 0x80)

    $cmd = New-Object byte[] 13
    $cmd[0] = 0x40
    $cmd[1] = $flg
    [Array]::Copy([BitConverter]::GetBytes([int16]$masterX100), 0, $cmd, 2, 2)
    [Array]::Copy([BitConverter]::GetBytes([int16]$gameX100),   0, $cmd, 4, 2)
    [Array]::Copy([BitConverter]::GetBytes([int16]$pcX100),     0, $cmd, 6, 2)
    [Array]::Copy([BitConverter]::GetBytes([int16]$micX100),    0, $cmd, 8, 2)
    [Array]::Copy([BitConverter]::GetBytes([int16]$preX100),    0, $cmd, 10, 2)
    $cmd[12] = [byte]($nextMute -band 0x0f)
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, $cmd, $false, $null)
}

$p0 = $null
if ($doSave) {
    $pre0 = Read-PageWithRetry 0
    Assert-CaptureSafeForFlash $pre0 'Save'
    $beforeSaves = [BitConverter]::ToUInt32($pre0, 49)
    $targetSlotByte = if ($null -ne $SaveToSlot) {
        [byte]($SaveToSlot - 1)
    } elseif ($null -ne $Slot) {
        [byte]($Slot - 1)
    } else {
        [byte]($pre0[8] -band 0x07)
    }
    $saveCmd = New-Object System.Collections.Generic.List[byte]
    $saveCmd.AddRange([byte[]]@(0x50, 0xa5, $targetSlotByte))
    if ($null -ne $utf8Name -and $utf8Name.Length -gt 0) {
        $saveCmd.Add([byte]1)
        $saveCmd.AddRange($utf8Name)
    } else {
        $saveCmd.Add([byte]0)
    }
    [void][BiwamasuHid]::Exchange($vidHex, $pidHex, $saveCmd.ToArray(), $false, $null)
    $expectedSaveTag = [BiwamasuHid]::LastSentTag
    $p0 = Wait-FlashOpComplete $beforeSaves $expectedSaveTag "Save(slot=$($targetSlotByte + 1))"
}

if ($TestTone -eq 'On' -and $TestToneSeconds -gt 0) {
    # #19: Sustain test tone by sending periodic HID keepalive reads, then cleanly stop on completion or Ctrl+C.
    $endAt = [DateTime]::UtcNow.AddSeconds($TestToneSeconds)
    try {
        while ([DateTime]::UtcNow -lt $endAt) {
            Start-Sleep -Milliseconds 500
            $null = Read-PageWithRetry 0 4 50
        }
    } finally {
        try { [void][BiwamasuHid]::Exchange($vidHex, $pidHex, [byte[]]@(0x20, 0x00), $false, $null) } catch {}
    }
    $p0 = Read-PageWithRetry 0
} elseif ($null -eq $p0) {
    $p0 = Read-PageWithRetry 0
}
$p1  = Read-PageWithRetry 1
$p11 = Read-PageWithRetry 11
$p12 = $null
try { $p12 = Read-PageWithRetry 12 2 20 } catch {}

$stFlags  = $p0[7]
$slotByte = $p0[8]
$extFlags = $p0[63]
$rxBcd = [BitConverter]::ToUInt16($p0, 61)
$txBcd = [BitConverter]::ToUInt16($p0, 27)
$txSt  = [BitConverter]::ToUInt16($p0, 43)
$uartLocked = (($stFlags -band 8) -ne 0)

if ($PeaceFile -ne '' -and (($slotByte -band 0x80) -eq 0)) {
    Write-Warning 'Peace filter bands were loaded, but EqEnabled is False. Pass -Eq On (and -Save to persist) to enable the EQ.'
}

$outObj = [ordered]@{
    RxFirmwareVersion = Format-UsbBcdVersion $rxBcd
    TxFirmwareVersion = if ($uartLocked -and $txBcd -ne 0) { Format-UsbBcdVersion $txBcd } else { 'Unreceived' }
    ActiveSlot        = ($slotByte -band 0x07) + 1
    ActiveProfileName = Decode-NullTermUtf8 $p1 9 32
    MicSendEnabled    = ((($extFlags -shr 1) -band 1) -ne 0)
    UnsavedChanges    = (($stFlags -band 128) -ne 0)
    FlashLoaded       = (($stFlags -band 64) -ne 0)
    Links = [ordered]@{
        Switch2ToMixerRxOk   = $uartLocked
        MixerToSwitch2TxOk   = (($stFlags -band 16) -ne 0)
        Switch2UsbMicEnabled = ($uartLocked -and (($txSt -band 0x0400) -ne 0))
        Switch2MicActive     = (($stFlags -band 32) -ne 0)
        ObsCaptureActive     = (($stFlags -band 1) -ne 0)
        PcMixSpeakerActive   = (($stFlags -band 2) -ne 0)
        PcMicToSw2Active     = (($stFlags -band 4) -ne 0)
    }
    Volumes = [ordered]@{
        MasterDb          = [Math]::Round([BitConverter]::ToInt16($p0, 9)  / 100.0, 2)
        GameDb            = [Math]::Round([BitConverter]::ToInt16($p0, 13) / 100.0, 2)
        PcTrimDb          = [Math]::Round([BitConverter]::ToInt16($p0, 15) / 100.0, 2)
        MicSendDb         = [Math]::Round([BitConverter]::ToInt16($p0, 17) / 100.0, 2)
        PreampDb          = [Math]::Round([BitConverter]::ToInt16($p0, 19) / 100.0, 2)
        WindowsMixVolDb   = [Math]::Round([BitConverter]::ToInt16($p0, 21) / 100.0, 2)
        WindowsChatVolDb  = [Math]::Round([BitConverter]::ToInt16($p0, 23) / 100.0, 2)
    }
    Eq = [ordered]@{
        Enabled  = (($slotByte -band 0x80) -ne 0)
        Target   = if (($extFlags -band 1) -ne 0) { 'GameOnly' } else { 'All' }
        PreampDb = [Math]::Round([BitConverter]::ToInt16($p0, 19) / 100.0, 2)
    }
    Mutes = [ordered]@{
        MasterMuted      = ((($extFlags -shr 2) -band 1) -ne 0)
        GameMuted        = ((($extFlags -shr 2) -band 2) -ne 0)
        PcMuted          = ((($extFlags -shr 2) -band 4) -ne 0)
        MicSendMuted     = ((($extFlags -shr 2) -band 8) -ne 0)
        WindowsMixMuted  = (($p0[25] -band 1) -ne 0)
        WindowsObsMuted  = (($p0[25] -band 2) -ne 0)
        WindowsChatMuted = (($p0[25] -band 4) -ne 0)
    }
    MetersDbfs = [ordered]@{
        Switch2L = Peak-ToDbfs ([BitConverter]::ToUInt16($p0, 29))
        Switch2R = Peak-ToDbfs ([BitConverter]::ToUInt16($p0, 31))
        PcL      = Peak-ToDbfs ([BitConverter]::ToUInt16($p0, 33))
        PcR      = Peak-ToDbfs ([BitConverter]::ToUInt16($p0, 35))
        MicSend  = Peak-ToDbfs ([BitConverter]::ToUInt16($p0, 37))
        OutL     = Peak-ToDbfs ([BitConverter]::ToUInt16($p0, 39))
        OutR     = Peak-ToDbfs ([BitConverter]::ToUInt16($p0, 41))
    }
    Diagnostics = [ordered]@{
        SelfTestFailureLine = [BitConverter]::ToUInt32($p0, 57)
        ClipCount           = [BitConverter]::ToUInt32($p0, 45)
        FlashSaves          = [BitConverter]::ToUInt32($p0, 49)
        UartTotalErrors     = [BitConverter]::ToUInt32($p0, 53)
        UartAudioPackets    = [BitConverter]::ToUInt32($p11, 9)
        UartStatusPackets   = [BitConverter]::ToUInt32($p11, 13)
        S2MicAudioPackets   = [BitConverter]::ToUInt32($p11, 21)
        S2MicHeartbeats     = [BitConverter]::ToUInt32($p11, 25)
        SwUnderflows        = [BitConverter]::ToUInt32($p11, 37)
        PcUnderflows        = [BitConverter]::ToUInt32($p11, 41)
        ChatUnderflows      = [BitConverter]::ToUInt32($p11, 45)
        I2sIsrMaxUs         = [BitConverter]::ToUInt32($p1, 53)
        MainLoopMaxUs       = [BitConverter]::ToUInt32($p1, 57)
        MicDiscardedFrames  = if ($null -ne $p12) { [BitConverter]::ToUInt32($p12, 9) } else { $null }
        MicMissingFrames    = if ($null -ne $p12) { [BitConverter]::ToUInt32($p12, 13) } else { $null }
        MicOverflows        = if ($null -ne $p12) { [BitConverter]::ToUInt32($p12, 17) } else { $null }
        FlashStallMaxUs     = if ($null -ne $p12) { [BitConverter]::ToUInt32($p12, 21) } else { $null }
        FlashCaptureDrops   = if ($null -ne $p12) { [BitConverter]::ToUInt32($p12, 25) } else { $null }
        UartDmaOverruns     = if ($null -ne $p12) { [BitConverter]::ToUInt32($p12, 29) } else { $null }
        I2sDeadlineMisses   = if ($null -ne $p12) { [BitConverter]::ToUInt32($p12, 33) } else { $null }
        TestToneOn          = (($slotByte -band 0x40) -ne 0)
    }
}

if ($ListProfiles) {
    $profs = @()
    for ($s = 0; $s -lt 6; $s++) {
        $ps = [BiwamasuHid]::ReadPage($vidHex, $pidHex, 2 + $s)
        $pf = $ps[10]
        $profs += [ordered]@{
            Slot      = $s + 1
            Name      = Decode-NullTermUtf8 $ps 25 32
            EqEnabled = (($pf -band 1) -ne 0)
            EqTarget  = if (($pf -band 2) -ne 0) { 'GameOnly' } else { 'All' }
            MasterDb  = [Math]::Round([BitConverter]::ToInt16($ps, 11) / 100.0, 2)
            GameDb    = [Math]::Round([BitConverter]::ToInt16($ps, 13) / 100.0, 2)
            PcTrimDb  = [Math]::Round([BitConverter]::ToInt16($ps, 15) / 100.0, 2)
            MicSendDb = [Math]::Round([BitConverter]::ToInt16($ps, 17) / 100.0, 2)
            PreampDb  = [Math]::Round([BitConverter]::ToInt16($ps, 19) / 100.0, 2)
        }
    }
    $outObj['Profiles'] = $profs
}

if ($ShowEq) {
    $p8  = [BiwamasuHid]::ReadPage($vidHex, $pidHex, 8)
    $p9  = [BiwamasuHid]::ReadPage($vidHex, $pidHex, 9)
    $p10 = [BiwamasuHid]::ReadPage($vidHex, $pidHex, 10)
    $bandsOut = @()
    for ($k = 0; $k -lt 4; $k++) { $bandsOut += Decode-Band12B $p8  (9 + $k * 12) ($k + 1) }
    for ($k = 0; $k -lt 4; $k++) { $bandsOut += Decode-Band12B $p9  (9 + $k * 12) ($k + 5) }
    for ($k = 0; $k -lt 3; $k++) { $bandsOut += Decode-Band12B $p10 (9 + $k * 12) ($k + 9) }
    $outObj.Eq['Bands'] = $bandsOut
}

$outObj | ConvertTo-Json -Depth 5
