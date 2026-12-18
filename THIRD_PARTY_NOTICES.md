# Third-Party Notices and Redistribution Terms

Project-owned source code, self-contained WebHID/WebUSB configuration app, hardware design/schematics, wiring photos, scripts, presets, and documentation (`firmware/`, `include/`, `web/`, `hardware/`, `images/`, `presets/`, `scripts/`, `tests/`, `docs/`) are licensed under the **MIT License** (`Copyright (c) 2026 mugicha_xtx`; see `LICENSE`).

Third-party libraries and toolchains retain their own licenses and copyright notices. When redistributing compiled `.uf2` firmware binaries (for example via GitHub Releases or GitHub Pages), include `LICENSE`, `THIRD_PARTY_NOTICES.md`, and the `licenses/` directory alongside the binaries.

## Firmware & Build Dependencies

| Component | Pinned Version / Commit | Role | License & Notice File |
|---|---|---|---|
| **Raspberry Pi Pico SDK** | `2.2.0` (`a1438dff1d38bd9c65dbd693f0e5db4b9ae91779`) | RP2350 runtime, GPIO/UART/PIO/DMA/Multicore/Flash HAL (`PICO_BOARD=pico2`) | **BSD-3-Clause** (`Copyright (c) 2019-2025 Raspberry Pi (Trading) Ltd.; 2024 Raspberry Pi Ltd.`) — `licenses/pico-sdk-BSD-3-Clause.txt` |
| **ARM CMSIS Headers** (via Pico SDK) | Bundled with Pico SDK `2.2.0` | Cortex-M33 intrinsics / core headers | **Apache-2.0** (`Copyright (c) 2009-2024 Arm Limited. All rights reserved.`) — `licenses/cmsis-Apache-2.0.txt` |
| **pico_printf** (via Pico SDK) | Bundled with Pico SDK `2.2.0` | Minimal printf support if referenced by SDK runtime | **MIT** (`Copyright (c) 2014-2019 Marco Paland, PALANDesign Hannover, Germany`) — `licenses/pico-printf-MIT.txt` |
| **TinyUSB** | `8692556e335a0bf3b0a054a959efd2a3ee677cb6` | UAC1 / Dual-UAC2 / HID USB device stack, RP2040/RP2350 DCD driver, and descriptor macros | **MIT** (`Copyright (c) 2012-2026 Ha Thach; 2020 Reinhard Panhuber, Jerzy Kasenberg; 2023-2026 HiFiPhile (Zixun LI); 2026 Zhenjiang Zhang; 2020 Raspberry Pi (Trading) Ltd.`) — `licenses/tinyusb-MIT.txt` |
| **Arm GNU Toolchain (`libgcc` + `newlib`)** | `14.2.Rel1` (GCC `14.2.1`, Newlib `4.4.0`) | Cross-compiler and linked compiler/C runtime (`libgcc`, `newlib`) | **`libgcc`: GPL-3.0-or-later WITH GCC-exception-3.1**; **`newlib`: verbatim upstream `COPYING.NEWLIB` (`4.4.0`)** — `licenses/newlib-COPYING.txt` |
| **CMake / Ninja / Python / picotool / pioasm / Unicorn / Node.js** | `3.31.6` / `1.12.1` / `3.13.2` / `2.2.0-a4` / `2.2.0` / `2.1.4` / `22.14.0` | Local build, ARM Cortex-M33 emulation test & UF2 packaging tools | Upstream open-source licenses; downloaded locally into ignored `.deps/`, not vendored or relicensed |

### Notes & Attributions
- **Linked Pico SDK & `pico_printf` Notices**: `licenses/pico-sdk-BSD-3-Clause.txt` and `licenses/pico-printf-MIT.txt` aggregate the individual file copyright notices linked from pinned Pico SDK `2.2.0` (`2019-2025 Raspberry Pi (Trading) Ltd.`, `2024 Raspberry Pi Ltd.`, and `2014-2019 Marco Paland`). Both GitHub Releases bundles and GitHub Pages artifacts ship `LICENSE`, `THIRD_PARTY_NOTICES.md`, and `licenses/`.
- **TinyUSB Audio & RP2040/RP2350 Modules**: Compiled TinyUSB audio class and device controller sources carry MIT notices by Ha Thach, Reinhard Panhuber, Jerzy Kasenberg, HiFiPhile (Zixun LI), Zhenjiang Zhang, and Raspberry Pi (Trading) Ltd., all included in `licenses/tinyusb-MIT.txt`.
- **Wireless / Bluetooth Exclusion**: Neither `firmware/tx-bridge` nor `firmware/rx-mixer` links `cyw43-driver`, `pico_btstack`, or `lwIP`. Both binaries target the wired `Raspberry Pi Pico 2 H` (`PICO_BOARD=pico2`).
- **USB Identifiers**: `include/usb_ids.h` ships with `0x0000` placeholders and a compile-time `#error` guard so unauthorized test IDs (`0xCAFE`) are never built into public releases by accident. Public `.uf2` binaries must be built with authorized open-source VID/PID values (e.g., allocated via `raspberrypi/usb-pid` or `pid.codes`).
- **Non-Affiliation**: This is an independent community open-source hardware/firmware project and is not affiliated with or endorsed by Nintendo Co., Ltd., Raspberry Pi Ltd, or Pimoroni Ltd.
