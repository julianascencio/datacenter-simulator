"""
Which service loses headroom when a rectifier supplies VARs?
============================================================

**Level:** Intermediate

Step 1: Compare how P/Q priorities allocate one shared converter rating.

One active front end shares AC current and MVA between a DC load and grid
support. These synthetic cases compare P/Q priority with and without a finite
DC battery. The source voltage is 0.8 pu; current is the nominal 100 MVA current.
See :doc:`../../user_guide/active_rectifier` for boundaries and replay steps.
"""

import json
from dataclasses import asdict
from math import sqrt
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from datacenter_simulator.methods.active_rectifier import simulate_active_rectifier
from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.active_rectifier import ACConverterEnvelope, ActiveRectifier
from datacenter_simulator.models.power_quality import WeakGrid

grid = WeakGrid(scr=20, source_voltage_pu=0.8)
envelope = ACConverterEnvelope(100, 35, 100000 / (sqrt(3) * 35))
battery = Battery(500, 80000, 80000)
profile = pd.DataFrame(
    {
        "time_s": np.arange(6) * 2,
        "dc_load_kw": 60000,
        "dc_voltage_v": 800,
        "q_request_mvar": [0, 100, 100, 0, -100, 0],
        "storage_request_kw": [0, 0, 0, -10000, 0, -10000],
        "available_fraction": 1,
    }
)
output = Path("outputs/active-rectifier")
output.mkdir(parents=True, exist_ok=True)
profile.to_csv(output / "profile.csv", index=False)
fig, axes = plt.subplots(3, 1, figsize=(9, 8), sharex=True, layout="constrained")
summary = []
configurations = {}
for priority in ("p", "q"):
    for with_storage in (False, True):
        label = f"{priority.upper()} priority, {'battery' if with_storage else 'no battery'}"
        slug = f"{priority}-{'battery' if with_storage else 'bare'}"
        converter = ActiveRectifier(envelope, 200000, priority=priority)
        device = battery if with_storage else None
        result = simulate_active_rectifier(profile, grid, converter, battery=device)
        frame = result.timeseries
        frame.to_csv(output / f"{slug}.csv", index=False)
        summary.append({"case": label, **result.summary})
        configurations[slug] = {
            "grid": asdict(grid),
            "converter": asdict(converter),
            "battery": None if device is None else asdict(device),
        }
        for ax, column, scale in zip(
            axes,
            ("delivered_q_mvar", "unserved_dc_kw", "energy_end_kwh"),
            (1, 0.001, 1),
            strict=True,
        ):
            ax.step(frame.time_s, frame[column] * scale, where="post", label=label)
axes[0].set(
    ylabel="Delivered Q (Mvar)", title="Finite shared converter capacity at depressed voltage"
)
axes[0].legend(fontsize="small", ncols=2)
axes[1].set(ylabel="DC service deficit (MW)")
axes[2].set(ylabel="Battery inventory (kWh)", xlabel="Interval start (s)")
fig2, ax2 = plt.subplots(figsize=(7, 5), layout="constrained")
angle = np.linspace(0, 2 * np.pi, 300)
for voltage, style in ((1.0, "--"), (0.8, "-")):
    available_mva = 100 * voltage
    ax2.plot(
        available_mva * np.cos(angle),
        available_mva * np.sin(angle),
        style,
        label=f"Nominal current at {voltage:.1f} pu: {available_mva:.0f} MVA",
    )
ax2.plot(60, sqrt(80**2 - 60**2), "o", label="60 MW leaves 52.915 Mvar at 0.8 pu")
ax2.set(
    xlabel="Active injection (MW)",
    ylabel="Reactive injection (Mvar)",
    title="Current limits contract the P/Q envelope at depressed voltage",
    aspect="equal",
)
ax2.legend(fontsize="small")
pd.DataFrame(summary).to_csv(output / "summary.csv", index=False)
(output / "inputs.json").write_text(json.dumps(configurations, indent=2) + "\n")
(output / "provenance.json").write_text(
    json.dumps(
        {
            "parameters": "synthetic; not a qualified manufacturer operating map",
            "input_profile": "profile.csv; each row is a complete held 2-second interval",
            "boundary": "AC PCC injection positive; DC bus kW; battery inventory kWh",
            "source_voltage_pu": 0.8,
            "scope": "grid-following quasi-static power/current/energy feasibility",
            "excluded_claims": ["EMT", "harmonic compliance", "GFM", "island autonomy"],
            "issue": "https://github.com/julianascencio/datacenter-simulator/issues/40",
        },
        indent=2,
    )
    + "\n"
)
print(
    pd.DataFrame(summary)[["case", "unserved_dc_kwh", "converter_loss_kwh", "terminal_energy_kwh"]]
)
plt.show()
