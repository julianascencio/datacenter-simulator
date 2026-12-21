"""
Measured H200 training versus a synthetic pulse
================================================

**Level:** Advanced

Step 1. Check energy against the PowerTraces catalog for two four-GPU
runs. These CC BY 4.0 aggregates come from the
`LLM Power Trace Explorer <https://github.com/eve123xy/llm-power-trace-explorer>`_.
See data/h200_sources.txt in the package for attribution and transformations.
The full runs include idle periods. No network or GPU is required.
"""

import matplotlib.pyplot as plt
import numpy as np

from datacenter_simulator.training_power import h200_trace, metrics, size_buffer, uniform_power

dt = 0.1
fig, axes = plt.subplots(2, 1, figsize=(9, 5), layout="constrained")
windows = {}
for ax, (case, reference) in zip(
    axes, {"base": 35.3457672, "chat": 34.0082403}.items(), strict=True
):
    t, p = h200_trace(case)
    watts = uniform_power(t, p)
    energy = metrics(watts / 1e6, dt)["energy_kwh"] * 1000
    print(f"{case}: {energy:.4f} Wh vs catalog {reference:.4f} Wh ({energy / reference - 1:+.3%})")
    start = 150 if case == "base" else 120
    windows[case] = watts[start * 10 : (start + 30) * 10]
    ax.plot(t, p, label=case)
    ax.axvspan(start, start + 30, alpha=0.18, color="orange", label="Comparison window")
    ax.set_ylabel("Four GPUs (W)")
    ax.legend(loc="upper left")
axes[-1].set_xlabel("Elapsed seconds")
plt.show()

# %%
# Step 2. Keep the original 1 Hz, 80% duty and 2:1 high/low ratio.
# Fit only the scale on the base window. Apply unchanged to chat.
# The sizing calculation assumes each window repeats, including the seam.
pulse = np.where(np.arange(300) % 10 < 8, 1.0, 0.5)
windows["synthetic"] = pulse * windows["base"].mean() / pulse.mean()
fig, axes = plt.subplots(2, 1, figsize=(9, 5), layout="constrained")
for label, w in windows.items():
    mw = w / 1e6
    m = metrics(mw, dt)
    b = size_buffer(mw, dt)
    print(
        f"{label}: mean {w.mean():.1f} W, band RMS {m['band_rms_mw'] * 1e6:.2f} W, "
        f"converter {b.converter_mw * 1e6:.1f} W, usable {b.usable_kwh * 1000:.4f} Wh"
    )
    axes[0].step(np.arange(w.size) * dt, w, where="post", label=label)
    axes[1].plot(np.arange(w.size + 1) * dt, b.stored_kwh * 1000, label=label)
axes[0].set_ylabel("Four GPUs (W)")
axes[0].legend(ncol=3)
axes[1].set(xlabel="Window time (s)", ylabel="Ideal buffer (Wh)")
plt.show()
