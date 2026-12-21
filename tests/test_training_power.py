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
