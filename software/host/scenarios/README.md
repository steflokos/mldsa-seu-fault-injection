# Deployment scenarios and the failure-rate calculator

`mldsafi/rates.py` turns upset rates per bit and failure fractions (VF) into failure rates for deployments: cars at
several altitudes, a car fleet, data centres, aircraft and two orbits. It writes every step of the calculation, so each
number can be followed back to its input.

| File | What |
|---|---|
| `inputs.toml` | the physics and device inputs: cross-sections, fluxes, bit counts. Every number carries its source and a status (`official`, `literature`, `proxy`, `estimate`, `assumption`) and an uncertainty range |
| `scenarios.toml` | the deployments: environment, number of devices, mission time, duty cycle, repair (scrubbing or reconfiguration) and the failure definition |

From `software/host`:

```
.venv\Scripts\python.exe -m mldsafi.rates scenarios\scenarios.toml                   every scenario
.venv\Scripts\python.exe -m mldsafi.rates scenarios\scenarios.toml --only A1,D1      some of them
```

It writes `out/rates.md` (every step explained) and `out/rates.json` next to `scenarios.toml`.

The failure fractions under `[vf]` are placeholders (a bound or a prior), and the report marks every scenario that uses
one. To use the measured fractions, name the campaign folders under `[measurements]`
(`idle = "../../../data/campaign_idle"`, `during = "../../../data/campaign_during"`) and point `[vf]` at them, as the
comments in `scenarios.toml` show.

The rates of the thesis (Chapter 5) do not come from this calculator: `analysis_scripts/failure_rates.py` computes them from
the campaign data with the cross-sections and fluxes given in the thesis.
