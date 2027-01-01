# Getting Started

This guide walks through installing the PRU Simulator and running each example program in `source/` from scratch.

## 1. Install

**Prerequisites:** Python 3.9 or later.

```bash
cd pru_simulator
pip install -r requirements.txt
```

## 2. Start the Dashboard

```bash
python ui/server.py
```

Open `http://localhost:8080` in your browser. You should see the PRU Simulator dashboard.

> Hover over **PRU SIM** in the top-left to confirm the version.

## 3. Dashboard Overview

The dashboard is divided into resizable panels. You can drag panel title bars to rearrange them or split the window. Layouts are saved automatically per session mode (Single-core / Multi-core).

| Panel | Purpose |
|---|---|
| **Source / Disassembly** | Paste assembly source; shows assembled instructions with addresses |
| **Editor** | Text editor for writing or loading `.asm` files |
| **Registers** | R0–R31 live values; double-click any value to edit inline |
| **Memory** | Hex dump of DRAM0/DRAM1/ICSS_SHARED; double-click a cell to edit |
| **IO** | GPO (R30) and GPI (R31) pin controls; loopback strip; UART decoder; SD filter panel |
| **Signal Graph** | Logic analyzer + analog scope; records GPO/GPI (GP mode), Peripheral Interface out/out_en/clock lanes (perif mode), and memory channels |
| **Memory Graph** | Analog waveform view for memory buffer channels |
| **Counters** | Cycle count, instruction count, stall cycles, IPC |

**Toolbar buttons:**

| Button | Action |
|---|---|
| Step | Execute one instruction |
| Step Back | Reverse the last instruction (full machine state restored) |
| Run | Execute continuously at the configured interval |
| Reset | Reset PC and registers to 0, and clear this core's Peripheral Interface status/FIFOs |
| HW Reset | Full hardware reset — clears all SPAD banks, all cores, and every core's Peripheral Interface state (TX/RX FIFOs, overrun/underrun, RX valid/overflow, busy). Perif config registers, GP Mux and loopback settings are kept |
| Multi-core | Toggle dual-core (PRU0 + RTU0) debug view |

**Load & Assemble** installs the new instructions only; it does not reset the core. Click **Reset** before running a newly loaded program, especially after the previous one halted or faulted.

---

## Example 1 — Running LED (`running_led.asm`)

**What it does:** Shifts a single bit through the GPO pins on each LOOP iteration — simulates a running LED on a GPIO port.

**Source:**
```asm
start:
     ldi r30, 1
     loop endloop, 19
     lsl r30, r30, 1
endloop:
     qba start
```

**Steps:**

1. Open the Editor panel and paste the source above (or click **Open** and select `source/running_led.asm`).
2. Click **Load & Assemble**. The Source / Disassembly panel shows the assembled instructions.
3. Open the **IO** panel. GPO pins 0–19 are shown as indicators.
4. Click **Step** repeatedly and watch bit 0 of R30 shift left through the GPO pins on each loop iteration.
5. Set the **SIM step interval** to `0.1` (seconds) and click **Run** to see the LED pattern animate automatically.
6. Click **Reset** to stop and return to the start.

**What to observe:**
- R30 in the Registers panel updates with each step: `0x00000001` → `0x00000002` → `0x00000004` → …
- GPO pin 0 lights, then pin 1, then pin 2, and so on across the row.
- After pin 19 the program jumps back to `start` and resets to pin 0.

---

## Example 2 — Memory Copy (`mem_copy.asm`)

**What it does:** Writes values 1–100 into ICSS_SHARED using SBCO, then copies the first 25 of them to DRAM0 using LBCO+SBCO. Demonstrates the constant table addressing for data memory access.

**Source:**
```asm
start:
    ldi   r0, 0x100              ; CTPPR0.blk_ptr = 0x100: C28 -> Shared RAM (0x10000)
    sbco &r0, c11, 0x28, 4       ; C11 = this core's CTRL block, CTPPR0 at +0x28
    ldi   r2, 1
    loop endloop, 100
    sbco &r2, c28, r2.b0, 1      ; write r2 → ICSS_SHARED[r2.b0]
    add  r2, r2, 1
endloop:
    ldi   r2, 1
    loop endloop1, 25
    lbco &r3, c28, r2.b0, 1      ; read  ICSS_SHARED[r2.b0] → r3
    sbco &r3, c24, r2.b0, 1      ; write r3 → DRAM0[r2.b0]
    add  r2, r2, 1
endloop1:
    halt
```

> `c24` = DRAM0 base (`0x00000000`). `c28` follows CTPPR0 and is `0` out of reset, as on silicon; the first two instructions program `blk_ptr = 0x100`, which makes it the ICSS_SHARED base (`0x00010000`). See `config/constants_am243x.cfg` for the full PRU constant table.

**Steps:**

1. Paste the source (or open `source/mem_copy.asm`) and click **Load & Assemble**.
2. Clear both target areas so the result is easy to see. **Reset** and **HW Reset** do not clear data memory. In the **Memory** panel, click **Fill**, set **Start** = `0x00000000`, **Length** = `256` and **Value** = `0x00` on the Pattern tab, then click **Fill**. Repeat with **Start** = `0x00010000`.
3. Use the two Memory panels: the first one opens at DRAM0 (`0x00000000`), the second at ICSS_SHARED (`0x00010000`). Switch both to the **Byte** view.
4. Click **Run** and let the program reach `halt` (the Run button stops automatically on HALT).
5. Observe ICSS_SHARED: bytes at offsets 0x01–0x64 should read `01 02 03 … 64`.
6. Observe DRAM0: offsets 0x01–0x19 should be a copy of ICSS_SHARED[0x01–0x19], and offset 0x1A onward stays `00`.

**What to observe:**
- R2 counts from 1 upward in the Registers panel during execution.
- The write loop fills ICSS_SHARED; the copy loop copies the first 25 values to DRAM0.
- Counters panel shows 282 instructions and 458 cycles at HALT. The extra cycles are the memory access latencies set in `memory.cfg`.

---

## Example 3 — XFR Scratchpad (`xfr_test.asm`)

**What it does:** Writes a value (`0xCAFE`) into PRU scratchpad bank 0 via XOUT, clears the register, reads it back via XIN, then distributes the value to all three SPAD banks. Demonstrates the XFR transfer mechanism.

**Source:**
```asm
    fill &r2, 32
    ldi r2, 0xCAFE
    xout 10, &r2, 32        ; write r2 → SPAD Bank0  (device 10)
    zero &r2, 32            ; clear r2
    xin  10, &r2, 32        ; read  SPAD Bank0 → r2
    xout 11, &r2, 32        ; copy → Bank1 (device 11)
    xout 12, &r2, 32        ; copy → Bank2 (device 12)
    xout 15, &r2, 32        ; copy → system events (device 15)
    mov  r10, r2
    ldi  r0.b0, 4
    xout 10, &r2, 32
    ldi  r0.b0, 0
    xin  10, &r2, 32
    halt
```

> Device IDs: 10 = SPAD Bank0, 11 = Bank1, 12 = Bank2, 15 = System Events.

**Steps:**

1. Open `source/xfr_test.asm` and click **Load & Assemble**.
2. Click **Reset**.
3. Click **Step** once — `fill &r2, 32` sets R2–R9 to `0xFFFFFFFF`.
4. Step again — `ldi r2, 0xCAFE` sets R2 = `0x0000CAFE`.
5. Step through `xout 10, &r2, 32` — R2's value is latched into SPAD Bank0.
6. Step through `zero &r2, 32` — R2 returns to `0x00000000`.
7. Step through `xin 10, &r2, 32` — R2 restores to `0x0000CAFE`. XFR round-trip confirmed.
8. Continue stepping to HALT. Final state: R2 = `0x0000CAFE`, R10 = `0x0000CAFE`.

**What to observe:**
- After `zero`, R2 = 0 — the scratchpad is the only copy of the value.
- After `xin`, R2 = `0x0000CAFE` — retrieved from SPAD Bank0.
- R10 = `0x0000CAFE` after `mov r10, r2`.

---

## Example 4 — MAC Accelerator (`mac_example.asm`)

**What it does:** Demonstrates the ICSSG broadside multiplier (device_id=0) in two modes:
1. **MPY mode** — single multiply: 50 × 25 = 1250 (`0x000004E2`)
2. **MAC mode** — dot product: (1,2,3) · (4,5,6) = 4 + 10 + 18 = 32 (`0x00000020`)

The result is read back via XIN into R26 (low 32 bits) and R27 (high 32 bits).

**Register map used:**

| Register | Role |
|---|---|
| R25 | MAC_CTRL_STATUS (bit0 = MAC_MODE, bit1 = clear ACC_CARRY) |
| R26 | Result low 32 bits |
| R27 | Result high 32 bits |
| R28 | Operand A (auto-sampled on each XOUT R25) |
| R29 | Operand B (auto-sampled on each XOUT R25) |

**Steps:**

1. Open `source/mac_example.asm` and click **Load & Assemble**.
2. Click **Reset**.

**Part 1 — MPY mode:**

3. Step through the `mpy_demo` section (lines up to the first `xin DEVICE_ID, &r27, 4`).
4. After these steps, check the Registers panel:
   - R26 = `0x000004E2` (1250 = 50 × 25)
   - R27 = `0x00000000`
   - R28 = `0x00000032` (50)
   - R29 = `0x00000019` (25)

**Part 2 — MAC mode:**

5. Continue stepping through `mac_demo`. Watch R28/R29 load successive vector elements.
6. Each `xout DEVICE_ID, &r25, 1` triggers an accumulate: the hardware adds R28×R29 to the running total.
7. After the final `xin DEVICE_ID, &r27, 4` (just before HALT), check:
   - R26 = `0x00000020` (32 = dot product)
   - R27 = `0x00000000`

8. Click **Run** (or continue stepping) to reach HALT.

**Dashboard tip:** The Registers panel shows a **MAC** indicator row (near the Carry flag) that displays the current MAC mode and whether ACC_CARRY is set — useful for tracking accumulator state without stepping through every instruction.

---

## Example 5 — UART Transmitter + Decoder (`uart_tx.asm`)

**What it does:** Bit-bangs a single UART byte (`'A'` = 0x41) on GPO pin 0 at 115200 baud (8N1 framing). The IO panel's UART decoder reconstructs the byte from the recorded GPO transitions.

**Steps:**

1. Open `source/uart_tx.asm` and click **Load & Assemble**.
2. Open the **Signal Graph** panel and click **REC** to arm recording.
3. Click **Run** — the program completes and halts automatically.
4. Open the **IO** panel. In the **UART Decoder** section, verify:
   - **GPO** selector is set to `GPO0`
   - **Mode** is `8N1`
5. Click **▶ Decode**. The decoded result appears as: `41  A`

**What to observe:**
- The Signal Graph shows the start bit (LOW), 8 data bits LSB-first, and stop bit (HIGH) on the GPO0 lane.
- The UART decoder auto-detects the bit period from the recorded transitions.
- Edit `TX_CHAR` in the source to transmit any ASCII character.

---

## Example 6 — UART Receiver + Frame Injection (`uart_rx_11frame.asm`)

**What it does:** Receives 11-byte UART frames at 4 Mbaud on GPI pin 0 (R31 bit 0). The IO panel's **UART RX Inject** section generates the stimulus waveform. Received bytes are stored to DRAM0, verifiable in the Memory panel.

**Steps:**

1. Open `source/uart_rx_11frame.asm` and click **Load & Assemble**.
2. Open the **IO** panel. Scroll down to the **UART RX Inject** section (below UART Decoder).
3. Enter a payload in the hex field, e.g. `48 65 6C 6C 6F 57 6F 72 6C 64 21` (or switch to ASCII and type `HelloWorld!`).
4. Verify settings: **Pin** = GPI0, **Baud** = 4.00 Mb, **Frames** = 1.
5. Click **▶ Inject**. The status line shows: `✓ Armed: 11 bytes × 1 frame · trigger cycle N · run to receive`.
6. Click **Run** (or step ~8000 instructions). The firmware detects the start bit, samples all 11 bytes, and stores them via SBCO.
7. Open the **Memory** panel. Set address to `0x00000000` and refresh. The 11 injected bytes appear at offset 0.

**What to observe:**
- The firmware polls GPI0 for a falling edge (start bit), then samples at mid-bit intervals.
- Each received byte is accumulated LSB-first and packed into registers R2–R4.
- After 11 bytes, a single `SBCO &R2, c24, R1, 11` stores the frame to DRAM0.
- R20 (frame counter) increments by 1 after each successful frame.
- If a framing error occurs (invalid stop bit), DRAM0[0x0FFE] is set to 1 and the frame is discarded.

**Variations:**
- Change baudrate to test tolerance (receiver handles down to ~3.75 Mbaud).
- Set **Frames** > 1 to inject multiple consecutive frames — each is stored sequentially in DRAM0.
- Use the MCP tool `pru_uart_inject` for automated testing from Claude.

---

## Example 7 — MVI GPIO Loopback (`mvi_gpio_loopback.asm`)

**What it does:** Drives a walking-bit pattern on GPO (R30.b0) via MVIB register-file indirect, then reads the looped-back value from GPI (R31.b0) into a capture buffer. Demonstrates MVIB addressing and the IO panel's loopback feature.

**Setup:**

1. Open `source/mvi_gpio_loopback.asm` and click **Load & Assemble**.
2. Open the **IO** panel. Between the GPO and GPI rows you will see five labeled loopback toggle buttons: `3:0  7:4  11:8  15:12  19:16`.
3. Enable groups **3:0** and **7:4** (both amber).

**Steps:**

4. Click **Run** (or step through the inner loop 16 times).
5. After the program completes, check the Registers panel:
   - R2–R5 hold the TX pattern (walking bits)
   - R10–R13 hold the RX capture and should mirror R2–R5

**What to observe:**
- Each MVIB write drives one byte of R30 (GPO), and the loopback immediately feeds it back to R31 (GPI).
- The next MVIB read captures the GPI byte into the RX buffer.
- Without loopback enabled, R10–R13 will remain zero (GPI pins not driven).

---

## Example 8 — SDFM SINC3 Demo (`source/sdfm_sinc3_demo/`)

**What it does:** Free-running SINC3 (3rd-order CIC) sigma-delta filter, adapted from real AM261x ICSS-M firmware. Configures the SD peripheral via memory-mapped registers, then reads filtered accumulator values in a loop.

See `source/sdfm_sinc3_demo/README.md` for full setup instructions, expected register values, and notes on differences from hardware.

**Quick steps:**

1. Open the project: click **Project** in the Editor panel and select `source/sdfm_sinc3_demo/`.
2. Click **Load & Assemble**.
3. Open the **IO** panel. The SD panel appears automatically once the firmware writes `sd_en=1` to R30.
4. Set the step interval to `0.01` s and click **Run**.
5. In the SD panel, watch the **acc3** (SINC3) shadow values update every OSR ticks. With the default DC=0.5 input and OSR=64, acc3 should stabilise around `0x200000`.

**What to observe:**
- The SD panel shows R30 decode fields (ch_sel, sd_en, data_sel) updating as firmware runs.
- Each channel card shows live accumulator values and the shadow latch with the valid flag.
- The pattern generator controls let you switch between DC and sine inputs in real time.

---

## Example 9 — Peripheral Interface TX Test Patterns (`perif_tx_patterns.asm`)

**What it does:** Streams the classic bit patterns out of Peripheral Interface channel 0 so the Signal Graph shows a waveform you can check by eye. Self-configuring — it writes the GP Mux, `TXCFG` and `CH0CFG0` itself.

Edit `PATTERN` at the top of the file and reload to pick one:

| `PATTERN` | transmits |
|---|---|
| `0` (default) | the sequence below, then the counter forever |
| `1` / `2` | `0x00` / `0xFF` — line held low / high |
| `3` / `4` | `0xAA` / `0x55` — alternating bits, opposite phases |
| `5` / `6` | walking 1 (`01 02 04 … 80`) / walking 0 (`FE FD FB … 7F`) |
| `7` | counter only, same stream as `perif_tx_pattern.asm` |

The `PATTERN = 0` sequence is one byte of each, twenty bytes total:

```
00 FF AA 55 | 01 02 04 08 10 20 40 80 | FE FD FB F7 EF DF BF 7F | 00 01 02 ...
```

**Steps:**

1. Open `source/perif_tx_patterns.asm` and click **Load & Assemble**.
2. Set the Signal Graph window to **2048** — the sequence spans about 1280 samples.
3. Click **● REC**, then **Run**. The capture is single-shot in peripheral mode: it fills the window once and REC switches itself off.

**What to observe:**
- Three lanes: `perif0_out`, `perif0_out_en` and `perif0_clk`. The GPO/GPI lanes are hidden — those pads belong to the Peripheral Interface now.
- `0xAA` and `0x55` toggle the data line on every bit, so `perif0_out` runs at half the `perif0_clk` rate. `0x00` and `0xFF` are flat — the widest low and high runs the link will ever see.
- Walking 1 and walking 0 sweep a single edge across the byte, one bit later each time.
- Byte boundaries sit **one bit after** the first rising edge: the firmware pre-shifts the payload behind a start bit that the RX consumes (same framing as `perif_tx_pattern.asm`). The clock toggles once per bit, so *every* clock edge is a bit boundary, not just the rising ones.
- To receive it, enable the ch0 loopback and run `perif_rx_capture.asm` on PRU1.

---

## Example 10 — I2C Master + TCA9538 Running LED (`i2c_tca9538_running_led.asm`)

**What it does:** Bit-bangs I2C at 1 Mbit/s on SCL=R30/R31 bit0, SDA=bit1
(open-drain: writing 1 releases the line, writing 0 drives it low) against
a simulated TCA9538 8-bit IO expander at address 0x23. Configures all 8
ports as outputs, then walks a single bit 0x01→0x80 into the Output Port
register forever — a running LED across the expander's 8 physical pins.

**Steps:**

1. Open `source/i2c_tca9538_running_led.asm` and click **Load & Assemble**.
2. In the IO panel, click **Attach TCA9538 @ 0x23 (SCL=bit0, SDA=bit1)**.
3. Set the SIM step interval to `0.01` (seconds) and click **Run**.
4. The **I2C · TCA9538** section appears once the firmware issues its
   first START condition.

**What to observe:**
- `CONFIG=0x00` in the I2C section's mode bar once the init transaction
  (address, Configuration register 0x03, data 0x00) completes.
- The 8 LED indicators show one lit LED walking left to right, wrapping
  from P7 back to P0, in step with each completed Output Port write.
- The transaction log line under the LEDs shows the address, register
  pointer, data byte and ACK/NACK of the most recently completed
  transaction.
- Detaching the toggle hides the section and restores bits 0/1 to plain
  GPIO — safe to then load `spi_master_tx.asm` or `mvi_gpio_loopback.asm`,
  which use those same bits for SCLK/MOSI and loopback respectively.
- DRAM0 offset `0x0FFE` (visible in the Memory panel) is a soft error flag:
  the firmware sets it to 1 whenever a `run_loop` write gets NACKed. It's
  sticky — once set it stays 1 even after a later successful transaction —
  so it only tells you a NACK happened at some point, not whether the bus
  is currently healthy.

---

## Example 11 — UART Print String (`uart_print.asm`)

**What it does:** Writes the string `Hello 2026` to DRAM0 offset 0 itself,
then bit-bangs it out of GPO pin 0 at 115200 baud (8N1), one byte at a time,
until it reaches the `0x00` terminator. It is the multi-byte version of
Example 5. You don't need to prepare any memory first.

**Steps:**

1. Open `source/uart_print.asm` and click **Load & Assemble**.
2. In the **Signal Graph** panel, set the window to **2048** (or larger), then
   click **● REC**.
3. Click **Run**. The program halts on its own after about 174,000
   instructions.
4. In the **IO** panel's **UART Decoder**, check that **GPO** = `GPO0` and
   **Mode** = `8N1`, then click **▶ Decode**. The output reads
   `Auto-detected: 1700 steps/bit · 10 bytes decoded` followed by
   `Hello 2026`.

**What to observe:**
- The first instructions load the string into R10–R12 with `ldi32` and store
  all 12 bytes to DRAM0 with a single `sbco`. In the **Memory** panel at
  `0x00000000` (32b / LSB view) you can see `6C6C6548 3032206F 00003632`,
  which is `H e l l`, `o ␣ 2 0`, `2 6 \0 \0`.
- R4 counts up through the string offsets. R0 holds the character being
  shifted out, and it moves one bit right after each data bit.
- Each character takes about 17,400 instructions: 10 bits × 868 delay loops
  × 2 instructions.
- In Run mode the Signal Graph records every 100th instruction, so each
  character takes about 174 samples. The 10-character string needs about
  1740 samples. With the default 1024 window the start scrolls out and the
  decoder shows only ` 2026`.

**Change the string:** Edit the three `ldi32` values. Each 32-bit word holds
four characters with the first one in the low byte, so `"ABCD"` is
`0x44434241`. Keep a `00` byte after the last character. For a longer string,
add more `ldi32` registers (R13, R14, …) and raise the `sbco` byte count to
match. The window must cover about 174 samples per character (8192 holds about
47), and the offset is the 8-bit `r4.b0`, so strings can be at most 255 bytes.

---

## Signal Graph

The Signal Graph panel records GPO/GPI pin states and optional memory addresses over time.

**To record a running_led trace:**

1. Load `running_led.asm` and click Reset.
2. Open the Signal Graph panel. The **GPO** and **GPI** channels are added by default.
3. Set the step interval to `0.05` s and click **Run**.
4. The graph draws a digital lane per pin — pin 0 through pin 7 shift in sequence.
5. Click **Export CSV** to save the trace for further analysis.

**To read a Peripheral Interface trace:**

In peripheral mode the GPO/GPI lanes are **not** drawn: the GP Mux has handed
those pads to the Peripheral Interface, so R30/R31 bits no longer describe
anything on the wire. The graph shows three lanes per active channel instead —
`perifN_out` (the serial data line), `perifN_out_en` (asserted while the channel
is actually driving the pad) and `perifN_clk` (its bit clock). A channel appears
as soon as any one of its three signals toggles, and then all three lanes are
drawn, so a steady `out_en` stays visible next to the data it qualifies.

The perif serializer sends raw MSB-first bits with no framing of its own, so use
the clock lane to find bit boundaries — there is one clock edge per bit, and the
data line is stable across each half-period. At the usual `TXCFG` divider
(`div=7` → core/8) one bit is 8 samples wide, since the graph takes one sample
per instruction.

**Sample rate.** SIM steps one instruction per message, so it always records at
full rate. **Run** executes a chunk of instructions per message, and the server
samples the graph inside that loop:

| mode | rate | buffer |
|---|---|---|
| Peripheral | every instruction — a channel-0 bit at the `N=2` divider is only 2 core cycles wide | single-shot: fills the window once, then REC switches itself off |
| GP / SD | every 100th instruction — GP traces are firmware-paced (a 115200-baud bit-bang bit is ~1736 cycles) | rolling |

So for a peripheral capture: arm **REC**, click **Run**, and the trace freezes
when the window is full. Pick the window size (128…8192) to set how many
instructions the capture covers. `perif_duty_cycle_sweep.asm` transmits its
whole nine-byte sweep in about 160 instructions, well inside the smallest
window — note it needs `CH0CFG0 = 0` (continuous mode) set from the host before
loading, or the FIFO transmits one fixed-size frame and the sweep never appears.

Firmware that prefixes a start bit (see `source/perif_tx_pattern.asm`) shifts
the whole payload right by one bit, so byte boundaries on the wire sit one bit
after the first rising edge — drop that first bit before grouping into octets.

**To add a memory channel:**

1. Click **+ Mem Channel** in the Signal Graph panel.
2. Enter a memory address (e.g. `0x0001` for DRAM0 offset 1) and click Add.
3. Run `mem_copy.asm` — the graph plots the byte value at that address as an analog lane.

---

## Tips

- **Edit a register directly:** Double-click any value in the Registers panel, type a new hex value (without `0x`), and press Enter. R30 edits update GPO pins immediately; R31 edits update GPI pins.
- **Edit a memory cell:** Double-click any cell in the Memory panel and type a new hex byte.
- **Toggle a GPI pin:** Click any pin indicator in the IO panel to set it high; click again to clear. The R31 register updates in real time.
- **GPIO loopback:** The five toggle buttons between GPO and GPI rows wire 4-bit groups of GPO directly to GPI. Useful for firmware that reads back what it writes without physical wiring.
- **Step back:** Click **Step Back** (or press `←`) to reverse the last instruction. The full machine state — registers, memory, SD filter — is restored exactly.
- **Layout:** Drag a panel title bar onto another panel to split the window. Layouts persist across sessions.
- **Reset Layout:** Click the **⊞ Reset Layout** button in the toolbar to restore the default arrangement.

### Core and IEP clocks

Omitting `pru_clock_mhz` preserves the simulator's 200 MHz core default; all PRU and RTU cores always share this one frequency (the removed `pru1_clock_mhz` key is rejected with an error). Explicitly configured rates, including 250 MHz, remain unchanged. The external IEP defaults independently to 200 MHz, the rate the TRM gives for ICSSG_IEP_CLK (SPRUIM2J §6.4.13.2.4). Core and IEP clocks remain independently configurable, including positive fractional MHz values, and changing the core speed leaves the external IEP clock unchanged. Firmware's IEPCLK register selects which configured source drives the timer.

| INI setting | Default |
| --- | --- |
| `pru_clock_mhz` | 200 |
| `iep_clock_mhz` | 200 |

With CNT_ENABLE=1 and DEFAULT_INC=1 and both rates omitted, 1000 unstalled core cycles produce 1000 IEP ticks at 200 MHz. The supplied `memory.cfg` explicitly selects 250 MHz cores; with the omitted 200 MHz external IEP rate, it instead produces 800 ticks for those 1000 core cycles. IEPCLK bit 0 clear selects the configured external clock; set selects the modeled OCP/core clock. Memory and wait stalls contribute elapsed cycles too.

The simulator's IEP `GLOBAL_CFG` reset value, `0x550` (`0x551` with `target = AM261x`, where LP-AM261 silicon resets with `CNT_ENABLE` set), follows the TRM register defaults (IEP_GLOBAL_CFG_REG, Table 14-10907: `CMP_INC` and `DEFAULT_INC` reset to 5h, `CNT_ENABLE` to 0h). `DEFAULT_INC=5` counts nanoseconds at the default 200 MHz IEP clock, where one tick is 5 ns, so firmware that enables the counter with a read-modify-write (`GLOBAL_CFG | 1`) gets a nanosecond count. If you set a different IEP clock, for example 250 MHz (a 4 ns tick), firmware must set `DEFAULT_INC` itself (4 at 250 MHz) to keep a nanosecond count. A full-word write of `1` leaves `DEFAULT_INC=0`, and the counter does not advance. The SSI runtime (`pru_io/ssi_runtime.py`) is the in-repo example: it enables a stopped IEP with `DEFAULT_INC=1` written explicitly and sizes its timeouts from the active IEP clock.

TI's [EnDAT3 example](https://software-dl.ti.com/processor-industrial-sw/esd/motor_control_sdk/am243x/latest/docs/api_guide_am243x/EXAMPLE_MOTORCONTROL_ENDAT3.html) uses configurations at 200 and 300 MHz; its [EtherNet/IP firmware](https://software-dl.ti.com/processor-industrial-sw/esd/ind_comms_sdk/am243x/2025_00_00_08/docs/api_guide_am243x/ETHERNETIP_ADAPTER_FWHAL.html) specifies 200 MHz for that configuration. The [GPIO example](https://git.ti.com/cgit/pru-software-support-package/pru-software-support-package/commit/examples?id=3895fa73784357366bbee5ca993660c6da50acc2) illustrates selecting the core source through IEPCLK. These firmware examples do not establish a universal IEP frequency; the simulator accepts positive fractional rates without a hardware whitelist. Register reset values are a separate hardware question.

RTU1 is available for AM243x and AM64x profiles (an omitted target selects AM243x), including `tools.headless_runner --core rtu1`. Its local address 0 accesses DRAM1 and it runs at the same `pru_clock_mhz` as every other core. AM62x is selectable (`config/memory_am62x.cfg`) but copied from AM261x and not verified on hardware. An unknown target causes a configuration-load error. Each core has an independent mutable constant table.
