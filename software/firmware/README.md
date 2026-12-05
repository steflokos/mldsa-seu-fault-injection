# Firmware v3: the self-checking ML-DSA harness on the MicroBlaze V

The firmware drives the ML-DSA-44 accelerator of the FI build for the fault-injection host. The host loads a key pair and
up to four test vectors with their expected signatures. A **burst** then runs a dozen operations back to back, checks
every result on the board and answers with a report of about 100 bytes. The firmware is silent during a burst, so the
clock can be stopped (and a fault injected) at any moment inside a running operation.

| Path | What |
|---|---|
| `src/` | the firmware sources (the reference copy) |
| `tools/install_fw.py` | copies `src/` into the Vitis application and sets its build options (step 5) |
| `tools/merge_fw.py` | merges the ELF into the FI bitstream with `updatemem` and records what went in (step 6) |
| `tools/gate_start.tcl` | starts the clock from Vivado's Hardware Manager, for a UART-only check without SK-RAFT (step 8) |

This folder is the Vitis workspace: Vitis adds `platform/`, `app_component/` and `_ide/` next to `src/` and `tools/`.

| Result | Path |
|---|---|
| hardware handoff | `hardware/hw_fi/hw_fi_wrapper.xsa` |
| firmware ELF | `software/firmware/app_component/build/app_component.elf` |
| bitstream with the firmware | `hardware/hw_fi/hw_fi.runs/impl_1/hw_fi_wrapper_fw.bit` and `fw_manifest.json` |

## Build and merge

The SoC has no debug module, so the firmware cannot be downloaded over JTAG: it reaches the processor only inside the
bitstream. Tools: Vivado and Vitis 2025.2, Python 3.11 or newer.

### 0. Before you start

The `.bit`, `.ll`, `.ebd` and `.mmi` that SK-RAFT and `updatemem` use must all come from **one** run of `hw_fi`
`impl_1` ([hardware/README.md](../../hardware/README.md)). A new implementation run changes them all, and every step
below must then be repeated.

### 1. Export the hardware (Vivado)

Open `hardware/hw_fi/hw_fi.xpr`. File > Export > Export Hardware, output **Include bitstream**, name `hw_fi_wrapper`,
folder `hardware/hw_fi`. Result: `hardware/hw_fi/hw_fi_wrapper.xsa`.

### 2. Open the workspace (Vitis)

Start Vitis 2025.2. File > Open Workspace: this folder, `software/firmware`.

### 3. Platform component

1. File > New Component > Platform. Name **`platform`**, location the workspace folder.
2. Hardware design: `hardware/hw_fi/hw_fi_wrapper.xsa`.
3. Operating system **standalone**, processor **`microblaze_riscv_0`**. Finish (MicroBlaze has no boot artifacts).
4. In the platform's settings (`vitis-comp.json`): `standalone_microblaze_riscv_0` > Board Support Package > standalone:
   **stdin** and **stdout** = **`axi_uart16550_0`** (usually already the default with this XSA).
5. The accelerator may show driver *none*. That is fine: the firmware uses its own register header (`accel.h`).
6. Build the platform (Flow panel > `platform` > Build). It must end without errors.

### 4. Application component

1. File > New Component > Application (or the template *Empty Application (C)*). Name **`app_component`** (the tools
   look for this name), location the workspace folder, platform `platform`, domain `standalone_microblaze_riscv_0`.
2. Check `app_component/src/lscript.ld`: the local memory region (`microblaze_riscv_0_local_memory_...`) must be **64 KB**
   (`LENGTH = 0x10000`, origin 0x0). Otherwise the XSA is not the one of `hw_fi`.
3. Do not add sources by hand.

### 5. Put the firmware in

```
python software/firmware/tools/install_fw.py
```

It copies `src/*` into `app_component/src` and patches two files Vitis wrote: `UserConfig.cmake` (`-O2`,
`-ffunction-sections -fdata-sections`, `--gc-sections`, warnings on) and `lscript.ld` (stack 0x1000, heap 0x400). It
refuses to run before `app_component/src` exists, and prints every change. After changing a source in `src/`, run it
again with `--force`.

Then build `app_component` (Flow panel > Build): no errors, no warnings. A build against the wrong platform stops at the
static checks of `soc_map.h`. If the last step reports that the `size` tool was not found, the ELF has been written
anyway.

### 6. Merge the firmware into the bitstream

```
python software/firmware/tools/merge_fw.py
```

It checks that the ELF is newer than every source of `app_component/src`, runs `updatemem` (processor
`hw_fi_i/microblaze_riscv_0`, the `.mmi` and `.bit` of `impl_1`) and writes `impl_1/hw_fi_wrapper_fw.bit` and
`impl_1/fw_manifest.json` (SHA-256 of the ELF, bit, mmi, ll and ebd, and the firmware's build string). `updatemem` is
taken from `--updatemem`, else `$XILINX_VIVADO/bin`, else the PATH.

**Merge once per campaign.** `updatemem` writes the time into the bitstream header, so every merge gives another SHA-256,
and a campaign refuses to resume against a different bitstream. Merge again only when the firmware changed.

### 7. Host side

The host program and its setup: [software/host/README.md](../host/README.md). Set the latency timer of the board's USB
UART to 1 ms (Windows: Device Manager > Ports > the port > Port Settings > Advanced); the default 16 ms costs about 15 ms
per command.

### 8. First check: UART only, without SK-RAFT

SK-RAFT is not needed, but it must not hold the cable.

1. Vivado > Open Hardware Manager > Open Target > Auto Connect. Program the device with `impl_1/hw_fi_wrapper_fw.bit`.
2. **Start the clock.** The clock gate stops the whole design after programming, so the UART stays silent until 1 is
   written to the gate. In Vivado's Tcl console: `source <repository>/software/firmware/tools/gate_start.tcl`. It prints
   `GATE: running`. **Keep this Vivado session open**: when the Hardware Manager disconnects, the JTAG TAP is reset and
   the gate falls back to stopped.
3. In `software/host`: `.venv\Scripts\python.exe fi.py selftest --port COM3` (your port). Expected: the boot banner,
   HELLO with protocol 3 and the build string of your ELF, the NIST vector signed byte-exact, every vector signed and
   verified, a short burst with 0 failures, the measured round-trip time.

Close the Hardware Manager before an SK-RAFT session: only one client can use the cable.

### Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| no byte at all on the UART | clock gate still stopped | step 8.2, and keep Vivado open |
| | the plain `hw_fi_wrapper.bit` was programmed | program `hw_fi_wrapper_fw.bit` (the plain one has no firmware) |
| | wrong port or rate | 1,250,000 baud (the firmware sets divisor 5 itself) |
| `selftest`: protocol is not 3, or the build string is old | a stale ELF was merged | rebuild, run `merge_fw.py` again |
| build error from the static checks of `soc_map.h` | platform from another XSA | redo step 3 with the `hw_fi` XSA |
| link error "region ... overflowed" | the sources grew | lower `VEC_SLOTS` in `workload.h` from 4 to 3 |
| `merge_fw.py`: ELF older than the sources | not rebuilt | build `app_component` again |

## Files

| File | What |
|---|---|
| `main.c` | boot accounting, access-fault trap, command dispatch, HELLO / STATUS |
| `workload.c/.h` | keys, vector slots, the burst engine, single SIGN / VERIFY, the report |
| `mbox.c/.h` | word-wide mailbox staging, fill, compare with diff statistics, CRC over a mailbox |
| `proto.c/.h` | frames, CRC-16 / CRC-32 (nibble table, equal to zlib), command and response codes |
| `uart16550.c/.h` | polled AXI UART 16550 at 1.25 Mbaud (no `xil_printf`, no dependency on the BSP's stdout) |
| `wdt.c/.h` | AXI Timebase WDT, raw registers (arm, kick, forced reset) |
| `accel.h` | accelerator control registers and `mcycle` |
| `soc_map.h` | addresses, static checks against `xparameters.h`, UART divisor |
| `persist.h` | scratch words at `MBOX_RND + 0xF00` that survive a watchdog reset |
| `mldsa_params.h` | ML-DSA-44 sizes, message and context bounds |

About 45 KB of the 64 KB local memory, including a 4 KB stack and 1 KB heap. Four vector slots are 15 KB of that; the
slot count is `VEC_SLOTS` in `workload.h`.

## Protocol v3

Frame, both directions: `SOF 0x7E | cmd u8 | len u16 | payload | crc16 u16`, little-endian, CRC-16/CCITT-FALSE over
`cmd | len | payload`. Strict request and response. Text only at boot, between frames:

```
MLDSA-FW3 fw3 <date> <time>
BOOT,<boots>,<cold|warm|forced|in_burst|in_single>[,burst=<id>,op=<k>],wdt=<TWCSR0 at boot>
READY
```

| Command | Payload | Response |
|---|---|---|
| `0x01` HELLO | - | `0x81`, 100 bytes: magic `MLDS`, protocol 3, pk / sk / sig sizes, max mlen / ctx, rnd bytes, CPU Hz, vector slots, max records, max ops, boots, boot cause, watchdog armed, accelerator idle, TWCSR0 at boot, interrupted burst id and op, keys and vector masks, sk / pk / vector CRCs, build string (`fw3 <date> <time>`) |
| `0x02` / `0x03` LOAD_SK / LOAD_PK | the key (2560 / 1312 bytes) | `0x82` ACK: CRC-32 of the mailbox **read back** |
| `0x04` ARM_WDT | - | `0x82` ACK: 1 byte, 1 = armed (stays armed until a reset) |
| `0x05` SIGN | `mlen u16, ctxlen u8, 0, rnd[32], ctx, msg` | `0x85`: `ret u32, cycles u32, status u8 (1 timeout, 4 bus fault), 0, siglen u16, sig` |
| `0x06` VERIFY | `mlen u16, ctxlen u8, 0, siglen u16, 0 u16, ctx, sig, msg` | `0x86`: `ver i32, cycles u32, status u8, 0 0 0` |
| `0x07` LOAD_VEC | `slot u8, 0, mlen u16, ctxlen u8, exp_ret u8, neg_off u16, neg_mask u32, exp_neg i32, rnd[32], ctx, msg, sig[2420]` | `0x82`: `slot, 0 0 0, crc32(payload)` |
| `0x10` BURST | `id u32, rounds u16, vec_mask u8, op_mask u8 (1 S, 2 V, 4 N), flags u8, 0, 0 u16, timeout_sign u32, timeout_verify u32` | `0x90` BURST_ACK `id u32, n_ops u16, 0`; then silence; then `0x91` REPORT |
| `0x11` GET_REPORT | - | `0x91`: the last report again |
| `0x12` GET_SIG | - | `0x92`: `op u16, vec u8, 0, sig[2420]`: the first wrong signature of the last burst |
| `0x08` STATUS | - | `0x88`: boots, bursts, ops, failed ops, timeouts, bus faults (u32 each), watchdog, keys, vector mask, idle |
| `0x09` PING | nonce u32 | `0x89` nonce |
| `0x0C` RESET | - | `0x82` ACK, then a forced watchdog reset (about 42 ms); boot cause `forced` |

NAK `0xEE {reason, cmd}`: 1 bad CRC, 2 bad length, 3 unknown command, 4 not ready (keys or vectors missing, no report),
5 bad argument (for example an empty message), 6 busy (the accelerator is not idle: send RESET).

## The burst

For each round, for each selected vector (slot order), the selected operations in the order **S, V, N**:

| Op | What | Correct when |
|---|---|---|
| S | sign the vector's (msg, ctx, rnd); the signature area and `ret_out` are filled with `0xA5` first | signature equal to the expected one byte for byte, `ret_out` = the vector's `exp_ret` |
| V | verify the expected (valid) signature | `ver_out` = 0 |
| N | verify the expected signature with one word XOR `neg_mask` at `neg_off` | `ver_out` in {-1, -2, -3}; another code than `exp_neg` is a note (`REJECT_CODE_CHANGED`), not a failure |

After an S that matched, the signature mailbox already holds the expected signature and the message and context are
staged, so V needs only the register writes, and N one word flip and its restore. Any failure forces a full restage
before the next operation (flag `strict` restages before every one). Every accelerator argument register is written
before every operation, as a driver call would.

Codes: `OK`, `SIG_WRONG`, `SIG_NOWRITE` (the whole area still holds the fill), `RET_NOWRITE`, `RET_FLAG`,
`VER_FALSE_REJECT`, `VER_FALSE_ACCEPT`, `VER_BADCODE`, `VER_NOWRITE`, `REJECT_CODE_CHANGED` (note), `TIMEOUT` (`ap_done`
never came within the timeout; the burst stops), `NOT_IDLE` (the accelerator was busy when an operation wanted to start;
the burst stops).

Report (`0x91`, 80 + 24 x records bytes): burst id; operations planned / done / ok / failed / notes; flags (`HANG`,
`BUSFAULT`, `SK_CORRUPT`, `PK_CORRUPT` from a CRC of the key mailboxes after the burst, `ABORTED`); total and busy cycles
(their ratio is the accelerator's duty cycle); min / max cycles of S and of V+N; first and last failed operation;
captured operation; a 256-bit failure bitmap (one bit per operation); up to 16 records `op u16, vec u8, kind u8, code u8,
0, ndiff u16, value i32, cycles u32, first u16, last u16, sig_crc32 u32`.

Watchdog: armed by ARM_WDT, kicked in every UART wait and about every 10 ms inside the done-poll. An operation that never
finishes is caught by its timeout (default 5,000,000 cycles for S, 1,000,000 for V and N) and reported. A bus read that
never returns stops the kicks, and the watchdog resets the SoC; `persist.h` keeps the burst id and operation across that
reset, so the next boot line says `in_burst,burst=<id>,op=<k>`. The clock gate stops the watchdog together with
everything else, so a long stop of the clock never trips it.
