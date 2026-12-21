"""Periodic training load screening at a single AC metering boundary."""

from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike, NDArray


def _trace(values: ArrayLike, dt_s: float) -> NDArray[np.float64]:
    p = np.asarray(values, dtype=float)
    if p.ndim != 1 or p.size < 2 or not np.isfinite(p).all() or p.min() < 0:
        raise ValueError("Expected at least two finite nonnegative MW samples")
    if not np.isfinite(dt_s) or dt_s <= 0:
        raise ValueError("Sample interval must be positive and finite")
    return p


def gpu_floor(
    gpu_mw: ArrayLike, rated_mw: float, fraction: float
) -> NDArray[np.float64]:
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
        peak_ramp_mw_s=float(abs(p - np.roll(p, 1)).max() / dt_s),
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

    lo, hi = float(p.min()), float(p.max())
    for _ in range(60):
        target = (lo + hi) / 2
        if internal(target - p).sum() > 0:
            hi = target
        else:
            lo = target
    command = np.roll((lo + hi) / 2 - p, delay_steps)
    grid = p + command
    if grid.min() < 0:
        raise ValueError("Delayed dispatch requires export")
    state = np.r_[0.0, np.cumsum(internal(command)) * dt_s / 3.6]
    return Buffer(
        grid,
        state - state.min(),
        float(abs(command).max()),
        float(command.sum() * dt_s / 3.6),
    )
