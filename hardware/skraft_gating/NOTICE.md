# Third-party notice: SK-RAFT clock-gating reference files

Three files in this folder are copied **unmodified** from the BSCAN reference of the SK-RAFT client
(`sk-raft-client/auxiliary_components/bscan/`, byte-identical by SHA-256):

| File | Origin |
|---|---|
| `bscan_primitive_wrapper.vhd` | SOLIDKOSMOS S.A. |
| `bscan_user_register_io.vhd` | SOLIDKOSMOS S.A. |
| `bscan_interface.vhd` | SOLIDKOSMOS S.A. |

Each carries its own header:

```
Company: SolidKosmos S.A.
SPDX-License-Identifier: Apache-2.0
Copyright (C) 2026 SOLIDKOSMOS S.A.
```

They are used under the Apache License, Version 2.0 (`LICENSE-APACHE-2.0.md` in this folder). Keep those headers in
place. All project-specific behaviour lives in `skraft_clk_gate.vhd` (this work), which wraps them in one module-reference
entity and implements the gate as the "Example: clock gate on USER1" of the client's `auxiliary_components/bscan/README.md`:
USER1, 1 = run, 0 = stopped after programming, two synchronizer flip-flops, BUFGCE. Because it implements that example,
`skraft_clk_gate.vhd` is distributed under the Apache License, Version 2.0 as well.

The reference package also contains `clk_gen_wrapper.vhd` (a safe-startup PLL). It is not used here: `clk_wiz_0` (MMCM with
`USE_SAFE_CLOCK_STARTUP`, an 8-stage lock shift register into a BUFGCE enable) provides the same safe startup.

From the NOTICE of the SK-RAFT client: *SK-RAFT client and getting-started examples Copyright (C) 2024-2026 SOLIDKOSMOS
S.A. SK-RAFT and SolidKosmos are trademarks of SOLIDKOSMOS S.A. The Apache License, Version 2.0 does not give permission
to use these trademarks. The SK-RAFT server is not part of this software; it is proprietary software of SOLIDKOSMOS S.A.*
