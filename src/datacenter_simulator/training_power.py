"""Periodic training load screening at a single AC metering boundary."""

from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray


def _trace(values: ArrayLike, dt_s: float) -> NDArray[np.float64]:
    p = np.asarray(values, dtype=float)
    if p.ndim != 1 or p.size < 2 or not np.isfinite(p).all() or np.min(p) < 0:
        raise ValueError("Expected at least two finite nonnegative MW samples")
    if not np.isfinite(dt_s) or dt_s <= 0:
        raise ValueError("Sample interval must be positive and finite")
    return p


def gpu_floor(gpu_mw: ArrayLike, rated_mw: float, fraction: float) -> NDArray[np.float64]:
    """Static aggregate floor proxy. Add non-GPU loads separately."""
    if not 0 <= fraction <= 1 or not np.isfinite(rated_mw) or rated_mw <= 0:
        raise ValueError("Invalid rated MW or floor fraction")
    return np.maximum(_trace(gpu_mw, 1), rated_mw * fraction)


def metrics(
    load_mw: ArrayLike, dt_s: float, band_hz: tuple[float, float] = (0.2, 3.0)
) -> dict[str, float]:
    """Include the wraparound ramp. Integrate FFT power by Parseval's identity."""
    p = _trace(load_mw, dt_s)
    low, high = band_hz
    f = np.fft.rfftfreq(p.size, dt_s)
    mask = (f >= low) & (f <= high)
    if not 0 < low < high <= 0.5 / dt_s or not mask.any():
        raise ValueError("Check band, Nyquist frequency and trace duration")
    power = abs(np.fft.rfft(p - p.mean()) / p.size) ** 2
    power[1:] *= 2
    if p.size % 2 == 0:
        power[-1] /= 2
    return dict(
        energy_kwh=float(p.sum() * dt_s / 3.6),
        peak_ramp_mw_s=float(np.max(abs(p - np.roll(p, 1))) / dt_s),
        band_rms_mw=float(np.sqrt(power[mask].sum())),
    )


@dataclass(frozen=True)
class Buffer:
    grid_mw: NDArray[np.float64]
    stored_kwh: NDArray[np.float64]
    converter_mw: float
    losses_kwh: float

    @property
    def usable_kwh(self) -> float:
        return float(np.ptp(self.stored_kwh))


def size_buffer(
    load_mw: ArrayLike, dt_s: float, efficiency: float = 0.97, delay_steps: int = 0
) -> Buffer:
    """Find a cycle-neutral constant import, then replay delayed AC commands.

    efficiency applies independently in each direction. Positive commands charge.
    The trace repeats indefinitely, including control history before sample zero.
    """
    p = _trace(load_mw, dt_s)
    if not 0 < efficiency <= 1 or not isinstance(delay_steps, int) or delay_steps < 0:
        raise ValueError("Invalid one-way efficiency or delay")

    def internal(ac: NDArray[np.float64]) -> NDArray[np.float64]:
        return np.where(ac >= 0, ac * efficiency, ac / efficiency)

    lo, hi = float(np.min(p)), float(np.max(p))
    for _ in range(60):
        target = (lo + hi) / 2
        if internal(target - p).sum() > 0:
            hi = target
        else:
            lo = target
    command = np.roll((lo + hi) / 2 - p, delay_steps)
    grid = p + command
    if np.min(grid) < 0:
        raise ValueError("Delayed dispatch requires export")
    state = np.r_[0.0, np.cumsum(internal(command)) * dt_s / 3.6]
    return Buffer(
        grid,
        state - np.min(state),
        float(np.max(abs(command))),
        float(command.sum() * dt_s / 3.6),
    )


def h200_trace(case: str) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    """Return relative seconds and summed watts from four GPUs. See data/h200_sources.txt."""
    from pathlib import Path

    if case not in ("base", "chat"):
        raise ValueError("Expected base or chat")
    path = Path(__file__).with_name("data") / f"h200_{case}.csv"
    t, p = np.loadtxt(path, delimiter=",", skiprows=1).T
    return t, p


def uniform_power(time_s: ArrayLike, power_w: ArrayLike, dt_s: float = 0.1) -> NDArray[np.float64]:
    """Interpolate at interval centers from t[0], dropping any incomplete last interval."""
    t = np.asarray(time_s, dtype=float)
    p = _trace(power_w, dt_s)
    if t.shape != p.shape or not np.isfinite(t).all() or np.any(np.diff(t) <= 0):
        raise ValueError("Expected matching, strictly increasing finite times")
    if np.max(np.diff(t)) > 1.5 * dt_s:
        raise ValueError("Missing samples or requested cadence too fast")
    n = int(np.floor((t[-1] - t[0]) / dt_s + 1e-10))
    if n < 2:
        raise ValueError("Too few complete intervals")
    return np.interp(t[0] + (np.arange(n) + 0.5) * dt_s, t, p)
