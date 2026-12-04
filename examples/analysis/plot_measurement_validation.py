"""
Paired boundary evidence and transient acceptance
=================================================

**Level:** Advanced | **Subject:** Independent measurement and held-out validation

Compare synthetic GPU, server and facility meters without adding nested energy.
Fit one boundary gain on a calibration window, then expose the changed facility
auxiliary load in a separate validation window. See
:doc:`../../user_guide/measurement_validation` for imports and capture limits.
"""

from pathlib import Path

import matplotlib.pyplot as plt

from datacenter_simulator.analysis.measurement_validation import measurement_study
from datacenter_simulator.use_cases.measurement_validation import synthetic_response

study = measurement_study(Path("outputs/measurement-validation"))
print(study["raw"].to_string(index=False))
print(study["summary"]["response"])

# %%
# Step 1: Compare held-out energy at each boundary
# ------------------------------------------------
# Held-out observations never enter the calibration fit. The corrected facility
# estimate still misses extra auxiliaries, revealing an actionable model gap.
raw = study["raw"].query("role == 'validation'")
corrected = study["calibrated"].query("role == 'validation'")
fig, ax = plt.subplots(figsize=(8, 4), layout="constrained")
ax.plot(raw.point_id, raw.measured_j_per_task, "o-", label="Synthetic observations")
ax.plot(raw.point_id, raw.predicted_j_per_task, "s--", label="Declared model")
ax.plot(corrected.point_id, corrected.predicted_j_per_task, "x:", label="Calibration-window gain")
ax.set(ylabel="J / completed task", title="Separate nested measurement boundaries")
ax.legend()

# %%
# Step 2: Assess timing from the original point capture
# -----------------------------------------------------
# The synthetic step has 100 ms delay and 100 ms ramp. The response assessment
# uses declared onset/rise/tracking tolerances and acquisition uncertainty.
criteria, trace = synthetic_response()
time = (trace.samples.timestamp - trace.samples.timestamp.iloc[0]).dt.total_seconds()
fig, ax = plt.subplots(figsize=(8, 3.5), layout="constrained")
ax.plot(time, trace.samples.power_kw, label="Original point observations")
ax.axvline(1, linestyle="--", color="gray", label="Command")
ax.set(
    xlabel="Elapsed capture [s]", ylabel="Measured power [kW]", title="Synthetic response replay"
)
ax.legend()
print("With adequate capture:", study["summary"]["response"]["status"])
print("With 1 Hz bandwidth:", study["summary"]["insufficient_bandwidth_response"]["status"])
