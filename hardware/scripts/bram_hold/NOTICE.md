# Third-party notice: SK-RAFT block-RAM hold pass

| File | Origin | Changed |
|---|---|---|
| `bram_hold_pass_vendor_1.0.1.tcl` | SOLIDKOSMOS S.A., SK-RAFT client 1.0.1, `auxiliary_components/bram_hold_pass/bram_hold_pass.tcl` | no (renamed only) |
| `bram_hold_pass.tcl` | the same file | yes (2026-11-12/13): remembered driver lookups with an end-of-run audit, and batched edits per port. The header lists the changes |
| `bram_hold_hook.tcl` | SOLIDKOSMOS S.A., SK-RAFT client, `auxiliary_components/bram_hold_pass/bram_hold_hook.tcl` | yes: it sources the changed pass and first saves the input netlist (2026-11-14), and it runs `bram_doreg_pass.tcl` before the hold pass and its check after it (2026-12-01) |
| `bram_doreg_pass.tcl` | this work (2026-12-01), not derived from a vendor file | — |

The three vendor files are used under the Apache License, Version 2.0 (`LICENSE-APACHE-2.0.md` in this folder), with the
vendor's headers kept (`SPDX-License-Identifier: Apache-2.0`, `Copyright (C) 2026 SOLIDKOSMOS S.A.`). The changed files
carry a notice of the changes.

From the NOTICE of the SK-RAFT client: *SK-RAFT client and getting-started examples Copyright (C) 2024-2026 SOLIDKOSMOS
S.A. SK-RAFT and SolidKosmos are trademarks of SOLIDKOSMOS S.A. The Apache License, Version 2.0 does not give permission
to use these trademarks. The SK-RAFT server is not part of this software; it is proprietary software of SOLIDKOSMOS S.A.*

How the changed pass was checked: on an FI netlist with 266 block RAMs, the vendor original and `bram_hold_pass.tcl` gave
byte-identical dumps of every added cell and rewired net, and byte-identical reports. The remembered lookups are audited
at the end of every run (`CACHE-AUDIT ... mismatches 0`, or the hook stops the run). The hook saves the netlist it starts
from (`hw_fi_wrapper_prehold.dcp`), so the comparison can be repeated on any build. The hold pass runs on the netlist
after `bram_doreg_pass.tcl`, so such a comparison must run the conversion first. How `bram_doreg_pass.tcl` was checked is
in its header.
