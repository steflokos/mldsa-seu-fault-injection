"""mldsafi: host of the ML-DSA fault-injection campaign (firmware v3 + SK-RAFT). Entry point: sw/host/fi.py.

Modules: link (UART framing), board (firmware commands), ref (reference signer, vectors), skr (SK-RAFT session),
observer (was the flip seen), targets (populations and draws), campaign (rig, per-fault loop, recovery, store),
classify (outcomes), qualify (Q0-Q17), controls (block-RAM positive controls), stats (report), config (TOML), cli; rates (deployment failure rates from the
campaign folders, `python -m mldsafi.rates scenarios/scenarios.toml`, scenarios/README.md).
"""
__version__ = "3.5.3"   # 3.5.3: the during stop reaches the board inside the burst. It lands 0.6-1.5 ms after the host's
                        #        moment (USB-UART ack latency + the gate write over USB-JTAG), so in the seed-42
                        #        during_all 12.5 % of the faults hit after the burst, unflagged (review 2026-12-03, S01).
                        #        The moment is drawn skraft.stop_lead_ms (1.5) earlier (Rig.during_at); a byte of the
                        #        report seen with the clock still stopped marks the stop during-late (Rig.late_probe,
                        #        Skr.frozen before_thaw); results.csv gains late, burst_pred_ms. Records of the in-burst
                        #        tests (Q4, Q12, Q13, Q14, Q16) and folders with during targets count from 3.5.3, so the
                        #        sequence reruns only those tests and starts a new during_all (idle_all stays done); a
                        #        during folder of an earlier host is not resumed or topped up. Idle faults are unchanged.
                        # 3.5.2: the state file and the manifest are replaced again while Windows says the file is in
                        #        use (state.replace_file; during_all crashed on it once, 2026-12-03 04:21); nothing
                        #        measured changes (the seed-42 runs of 2026-12-02/03 are host 3.5.1)
                        # 3.5.1: Q12-Q14 recover with the campaign's ladder after a failed double flip (no cascade);
                        #        Q14 reads the ess / lutram column around it (the server's visible other-bits effect,
                        #        counted and repaired); every test starts from a clean board; Q16 accepts SEEN+OTHER
                        #        repaired without programming; the smoke test (fi.py sequence --smoke); multi-bit
                        #        injections (SEEN+OTHER) left out of every rate and replaced by the top-up
                        #        (classify.in_rates); the clock-gate write retried after a BscanError; 10 targets in a
                        #        row ending INFRA stop the run (campaign.max_infra_in_a_row)
                        # 3.5.0: no decision from block-RAM readback (SK-RAFT 1.0.5+ masks it): one blind flip-back,
                        #        bram never observed; the qualification covers everything both campaigns need (Q10 and
                        #        Q12 redefined, Q14-Q17 new) and a campaign does not start until it has passed
                        #        (campaign.require_qualification)
                        # 3.4.1: SK-RAFT server 1.0.11 with its client 1.0.1 (wheel from the server's wheels folder,
                        #        protobuf 6.33.6); the calls the host uses are unchanged, no change in the host's logic
                        # 3.4.0: block RAM at during timing (observer inside the freeze, on a build with every block-RAM
                        #        port held); ff leaves out the FI build's instrumentation registers (skraft.instrumentation)
                        # 3.3.0: campaign.injection = "double_flip" (in-burst ff control), fi.py trials
                        # 3.2.0: recovery.reset_before_fault (DESIGN.md, D11)
