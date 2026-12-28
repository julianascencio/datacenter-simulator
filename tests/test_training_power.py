import numpy as np
import pytest

from datacenter_simulator.training_power import gpu_floor, metrics, size_buffer


def test_cycle() -> None:
    b = size_buffer([10, 0], 1, 1)
    np.testing.assert_allclose(b.grid_mw, 5)
    assert b.usable_kwh == pytest.approx(5 / 3.6)
    assert b.converter_mw == 5
    assert b.losses_kwh == 0


def test_losses() -> None:
    b = size_buffer([10, 0], 1, 0.8)
    np.testing.assert_allclose(b.grid_mw, 10 / 1.64)
    assert b.stored_kwh[-1] == pytest.approx(b.stored_kwh[0])
    assert b.losses_kwh > 0


def test_delay_and_floor() -> None:
    np.testing.assert_allclose(size_buffer([10, 6], 1, 1, 1).grid_mw, [12, 4])
    np.testing.assert_allclose(gpu_floor([10, 6], 10, 0.8), [10, 8])


@pytest.mark.parametrize("n", [99, 100])
def test_spectrum(n: int) -> None:
    p = 10 + 2 * np.sin(2 * np.pi * np.arange(n) / n)
    assert metrics(p, 1 / n)["band_rms_mw"] == pytest.approx(np.sqrt(2))


def test_limits() -> None:
    with pytest.raises(ValueError):
        metrics([1, 2], 1)
    with pytest.raises(ValueError):
        size_buffer([1, 0], 1, 1, 1)
    assert metrics([0, 1, 2, 3], 0.1)["peak_ramp_mw_s"] == 30


@pytest.mark.parametrize(
    ("case", "count", "reference"), [("base", 2227, 35.3457672), ("chat", 1909, 34.0082403)]
)
def test_published_energy(case: str, count: int, reference: float) -> None:
    from datacenter_simulator.training_power import h200_trace, uniform_power

    t, p = h200_trace(case)
    assert len(p) == count
    wh = np.sum((p[1:] + p[:-1]) * np.diff(t)) / 7200
    assert wh == pytest.approx(reference, rel=0.001)
    watts = uniform_power(t, p)
    assert metrics(watts / 1e6, 0.1)["energy_kwh"] * 1000 == pytest.approx(reference, rel=0.001)
    start = 1500 if case == "base" else 1200
    w = watts[start : start + 300]
    # Independent least-squares Fourier projection, 0.2 to 3 Hz inclusive.
    phase = 2 * np.pi * np.outer(np.arange(6, 91), np.arange(300)) / 300
    rms = np.linalg.norm(np.exp(1j * phase) @ (w - w.mean())) * np.sqrt(2) / 300
    assert metrics(w / 1e6, 0.1)["band_rms_mw"] * 1e6 == pytest.approx(rms)
    b = size_buffer(w / 1e6, 0.1)
    assert b.stored_kwh[-1] == pytest.approx(b.stored_kwh[0], abs=1e-12)
    assert np.ptp(b.grid_mw) < 1e-12


def test_bad_timestamps() -> None:
    from datacenter_simulator.training_power import uniform_power

    for times in ([0, 0, 0.1], [0, 0.1, 0.4], [0, 0.1, float("nan")]):
        with pytest.raises(ValueError):
            uniform_power(times, [1, 2, 3])
