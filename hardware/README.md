# Hardware Design & Pinout Schematic

This project uses off-the-shelf open hardware modules assembled **without soldering** using a **Pimoroni Pico Omnibus (Dual Expander)** and three short (`<= 20 cm`) female-to-female jumper wires — no breadboard, external resistor, or custom PCB is required.

![Hardware Schematic](schematic.svg)

---

## Bill of Materials (BOM)

| Ref | Part | Description |
|---|---|---|
| `U1` | **Raspberry Pi Pico 2 H** (`RP2350`) | Console-side USB Audio 1.0 Headset bridge (`firmware/tx-bridge`, standalone outside Omnibus) |
| `U2` | **Raspberry Pi Pico 2 H** (`RP2350`) | PC-side Dual-UAC 2.0 composite mixer & Core 1 SRAM 11-band DSP (`firmware/rx-mixer`, plugged into Omnibus center socket) |
| `U3` | **Pimoroni Pico Audio Pack** (`PIM544`) | `PCM5100A` I2S DAC + `PAM8908JER` headphone amp (`GAIN` switch = `LO GAIN`, plugged into Omnibus Deck 2) |
| `B1` | **Pimoroni Pico Omnibus** (Dual Expander) | Connects `U2` and `U3` directly with 0 loose I2S wires and exposes `GP0`/`GP1`/`GND` on Deck 1 |
| `W1..W3` | Female-to-female jumper wires (3x, `<= 20 cm`) | Short 3-wire link connecting `U1` (`GP0`, `GP1`, `GND`) to Omnibus Deck 1 (`GP1`, `GP0`, `GND`) |
| `OPT1` | **ADuM3160 USB Isolator** (12 Mbps Full-Speed, optional) | Plugged into Switch 2 Dock USB-A port to eliminate HDMI capture card ground-loop hum |

> **Why both `U1` and `U2` must be Pico 2 H (`RP2350`)**: RP2350 digital GPIOs (`GP0`, `GP1`) are 3.3V failsafe even when one board is unpowered (`IOVDD = 0 V`), and both `tx-bridge` and `rx-mixer` configure `2 mA` drive strength + `SLOW` slew rate on `GP0` for clean 3 Mbps signaling over `<= 20 cm` direct jumpers without external series resistors. Both boards also drive `GPIO23` (`PICO_SMPS_MODE_PIN = HIGH`) to lock the onboard 3.3V SMPS in fixed-PWM mode for low audio-rail ripple.

---

## Netlist (Pin-to-Pin Wiring)

### 1. Pimoroni Pico Omnibus Direct Plug-in (`U2` + `U3`)

- Plug **`U2` (PC-side Pico 2 H)** into the **center female socket** of `Pico Omnibus`.
- Plug **`U3` (Pimoroni Pico Audio Pack)** into **the right male deck** (`DECK 2`) of `Pico Omnibus`.
- **Align the `"USB"` silkscreen orientation** on every board so Pin 1 matches Pin 1.
- Set the `GAIN` slide switch on `U3` to **`LO GAIN`**.

Because all three decks of `Pico Omnibus` are wired 1:1 in parallel on the PCB, `U2` and `U3` share `VSYS` (Pin 39), `GND`, `GP9` (`DATA`, Pin 12), `GP10` (`BCK`, Pin 14), `GP11` (`LRCK`, Pin 15), and `GP22` (`MUTE`, Pin 29) automatically with zero jumper wires.

### 2. Inter-MCU 3 Mbps Full-Duplex UART Link (`U1` Console <-> Omnibus Empty Deck)

Place **`U1` (Switch 2-side Pico 2 H)** beside `Pico Omnibus` and connect **three short female-to-female jumper wires (`<= 20 cm`)** (crossing Pins 1 & 2 for UART TX/RX, while keeping Pin 3 `GND` straight):

| Net Name | From (`U1` TX Bridge) | Direction | To (Omnibus `DECK 1` Inner-Right Row -> `U2`) | Notes |
|---|---|---|---|---|
| `GAME_UART_TX_RX` | Physical Pin `1` (`GP0` TX) | `──▶` | Silkscreen **`1`** / Physical Pin `2` (`GP1` RX) | 3 Mbps 8N1 DMA (`S2AUD002`: 48 kHz 16-bit stereo game PCM + TX status) |
| `MIC_UART_RX_TX` | Physical Pin `2` (`GP1` RX) | `◀──` | Silkscreen **`0`** / Physical Pin `1` (`GP0` TX) | 3 Mbps 8N1 DMA (`S2MIC001`: 48 kHz 16-bit mono voice-chat mic + 500 ms idle heartbeat) |
| `GND_LINK` | Physical Pin `3` (`GND`) | `────` | Silkscreen **`[-]`** / Physical Pin `3` (`GND`) | Common logic reference adjacent to `GP0`/`GP1` |

- **Boot & Link-Loss Contention Guard**: Always assemble jumper wiring while all USB cables are unplugged. As an additional software safeguard, `U2` boots with `GP0` held as a high-impedance input (pull-up), only enables `UART0 TX` (`2 mA` / `SLOW` slew) after valid `S2AUD002` frames lock on `GP1`, and automatically disarms `GP0` back to high-impedance input if valid packets stop for `> 1.2 s`.
- **2-Wire Backward Fallback**: If you do not use Switch 2 in-console GameChat voice reverse-send, leaving `MIC_UART_RX_TX` (`Pin 2` <-> `"0"`) disconnected still allows full Switch 2 stereo game audio + OBS raw capture to operate normally.

> **CRITICAL Power Isolation Rule**: **NEVER plug `U1` directly into the empty deck of `Pico Omnibus`**, and never connect `VBUS` (`Pin 40`), `VSYS` (`Pin 39`), or `3V3(OUT)` (`Pin 36`) between `U1` and `Pico Omnibus`/`U2`. All 40 pins on `Pico Omnibus` are shorted in parallel across its three decks, so plugging `U1` directly in would short Switch 2's 5V USB rail against PC's 5V USB rail. Each Pico 2 H must be powered solely by its own USB host.

### 3. Optional USB Isolator Placement (`OPT1`)

If your Switch 2 and PC are also linked via an HDMI capture card and you hear ground-loop hum or GPU coil whine, insert a commercial **ADuM3160** (12 Mbps Full-Speed) USB isolator at the console dock:

`Switch 2 Dock USB-A` -> **`ADuM3160 USB Isolator`** -> `Micro-USB Cable` -> **`U1` (TX Bridge)**

Placing the isolator on the console side keeps its internal isolated DC-DC switching noise physically separated from the PC-powered analog DAC (`U3`).

For step-by-step Japanese assembly instructions, 100-yen PP enclosure tips, and WebHID browser configuration, see [README.md](../README.md).
