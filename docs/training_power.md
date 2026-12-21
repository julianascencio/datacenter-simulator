# Training power stabilization

From the repository root with the package and Matplotlib installed, run
`python examples/analysis/plot_training_power.py`. Use MPLBACKEND=Agg for console-only runs.
Run `pytest tests/test_training_power.py` to check the calculations.

The synthetic site has 20 MW constant overhead plus 80 MW GPU demand for
800 ms and 40 MW for 200 ms, repeated ten times at 10 ms resolution.
All powers are referred to the same AC boundary. The 75% floor raises GPU
demand to at least 60 MW. It adds 11.11 kWh over ten seconds. This proxy
omits firmware ramp limits, thermal feedback and workload slowdown.

For a repeating trace P, solve for constant import G by bisection between
the demand extrema. For AC charging command c = G − P, internal power is
ηc during charging and c/η during discharge. Choose G so internal power
sums to zero. At η = 0.97 each way, import is 92.383 MW. Integrate MW
times sample seconds divided by 3.6 to get kWh. Shift the cumulative sum
including its initial zero so its minimum is zero. Its range gives usable
energy and its first value gives required initial energy. The maximum
absolute AC command gives the symmetric converter rating.

The 32.38 MW and 1.745 kWh results size only this ideal periodic duty.
Check pulse rating, sustained throughput, efficiency curves, state of charge
margin, cooling and lifetime separately. A conventional battery sized by
energy alone may be unable to supply the required power.

A circular command shift models pure latency in steady state. With 50 ms
delay import briefly reaches 132.38 MW, exceeding the original 100 MW peak.
Peak ramp includes the cycle boundary and depends on sampling interval.
Band RMS sums squared single-sided FFT contributions from 0.2 through
3 Hz after demeaning, doubling paired bins only, then takes the square root.
Use uniformly sampled complete cycles to avoid leakage. Replace the example
array with measured periodic MW data and set dt accordingly. Neither metric
establishes grid compliance or predicts shaft stress.

## Research basis

- [Choukse et al., §III–V](https://arxiv.org/abs/2508.14318v2) motivates the
  frequency band, minimum power floor and storage comparison.
- [Active filter design](https://arxiv.org/abs/2609.13490) explores rack
  buffering with bounded grid ramps. Flat import here is a stricter target.
- [Delay-robust BESS control](https://arxiv.org/abs/2609.22542) motivates
  the latency sensitivity case. This open-loop replay does not implement
  the paper's compensator or reproduce hardware measurements.

## Measured H200 replay

Run `python examples/analysis/plot_training_validation.py` with the docs
dependencies. [PowerTraces source](https://github.com/eve123xy/llm-power-trace-explorer/tree/8e18f28c25e77312b3d966c187f0a3f0f6b52040/github-pages/public-data)
and [CC BY 4.0 attribution](../src/datacenter_simulator/data/h200_sources.txt).
Both reviewed BF16 runs have four H200s. Group simultaneous polling rounds
by ordered IDs, sum W and use the first GPU clock. Interpolate to 100 ms
interval centers, omitting partial tails. Differences from catalog integration
include within-round skew and endpoint treatment. Tests compare against both
the catalog and irregular-time trapezoidal integration with 0.1% tolerance.

| Run | Full Wh / published Wh | Window (s) | Mean W | Band RMS W | Ideal converter W | Usable Wh |
|---|---:|---:|---:|---:|---:|---:|
| ds7bbase | 35.3431 / 35.3458 | 150–180 | 1024.2 | 12.91 | 46.0 | 0.0119 |
| ds7bchat | 34.0076 / 34.0082 | 120–150 | 1044.0 | 13.67 | 54.5 | 0.0159 |
| Synthetic | n/a | 0–30 | 1024.2 | 222.10 | 460.6 | 0.0248 |

Windows were selected visually for sustained high draw, without phase labels.
The pulse retains the original ratio and duty, scaled only to the base mean.
Fixed site loads are excluded. The pulse overstates band RMS by 16–17 times
here. Treat it as a stress case. These two runs do not establish population
accuracy. The catalog checks energy arithmetic on the same underlying data.
A separate Fourier projection checks spectral implementation. There is no
measured storage response, AC meter, or evidence for 50 ms dynamics at this
cadence. Sensor averaging can attenuate observed fluctuations.
