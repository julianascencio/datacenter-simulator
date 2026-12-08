"""Interval-integrated first-order smoothing with finite storage inventory."""

from collections.abc import Callable
from dataclasses import dataclass
from math import exp, log

import numpy as np
from numpy.typing import NDArray
from scipy.integrate import solve_ivp
from scipy.optimize import minimize_scalar

from datacenter_simulator.models.devices import finite
from datacenter_simulator.models.power_quality import EStatcom


@dataclass(frozen=True)
class SmoothingStep:
    energy_end_mj: float
    filter_end_mw: float
    support_mean_mw: float
    loss_mean_mw: float
    request_mean_mw: float
    unmet_smoothing_mj: float
    peak_discharge_mw: float
    peak_charge_mw: float


def integrate_smoothing_interval(
    load_mw: float,
    filter_start_mw: float,
    energy_start_mj: float,
    energy_target_mj: float,
    duration_s: float,
    device: EStatcom,
) -> SmoothingStep:
    """Integrate held-load support, keeping filter endpoints separate from means.

    The load filter is analytic. Adaptive RK45 integrates storage, requested
    support and delivered energy with rtol=1e-9, atol=1e-9 MJ. Terminal events
    locate SOC boundaries; a saturated inventory remains there until the
    controller requests an inward flow. Rating clipping occurs in the ODE,
    not after averaging. Peak searches use the dense solution on each segment.
    This integrates an ideal continuous controller, not converter dynamics.
    """
    for name, value in (("load_mw", load_mw), ("filter_start_mw", filter_start_mw)):
        finite(name, value)
    finite("duration_s", duration_s, strict=True)
    floor = device.minimum_soc * device.nominal_energy_mj
    ceiling = device.maximum_soc * device.nominal_energy_mj
    for name, value in (
        ("energy_start_mj", energy_start_mj),
        ("energy_target_mj", energy_target_mj),
    ):
        finite(name, value, floor)
        if value > ceiling:
            raise ValueError(f"{name} exceeds maximum SOC")
    amplitude = load_mw - filter_start_mw
    tau, recovery = device.smoothing_tau_s, device.recovery_tau_s
    final_filter = load_mw - amplitude * exp(-duration_s / tau)
    # Most short reporting intervals have one direction and no active boundary.
    # Solve their linear inventory ODE analytically; reserve adaptive integration
    # for sign changes, clipping transitions and SOC events.
    x0 = energy_start_mj - energy_target_mj
    p0 = amplitude + x0 / recovery
    direction = p0 if p0 else -amplitude
    if device.active_limit_mw > 0 and ceiling > floor and direction:
        factor = 1 / device.discharge_efficiency if direction > 0 else device.charge_efficiency
        a, b = factor / recovery, 1 / tau
        if abs(a - b) > max(a, b) * 1e-8:
            cb = amplitude * b / (b - a)
            ca = x0 / recovery + a * amplitude / (a - b)

            def analytic_power(t: float) -> float:
                return cb * exp(-b * t) + ca * exp(-a * t)

            points = [0.0, duration_s]
            ratio = -b * cb / (a * ca) if a * ca else -1.0
            turning = log(ratio) / (b - a) if ratio > 0 else -1.0
            if 0 < turning < duration_s:
                points.append(turning)
            values = [analytic_power(t) for t in points]
            low_power, high_power = min(values), max(values)
            x_end = x0 * exp(-a * duration_s) - factor * amplitude * (
                exp(-b * duration_s) - exp(-a * duration_s)
            ) / (a - b)
            end = energy_target_mj + x_end
            same_direction = low_power >= -1e-12 if direction > 0 else high_power <= 1e-12
            if (
                same_direction
                and max(abs(low_power), abs(high_power)) <= device.active_limit_mw
                and floor <= end <= ceiling
            ):
                support = (x0 - x_end) / factor / duration_s
                return SmoothingStep(
                    end,
                    final_filter,
                    support,
                    support * (factor - 1),
                    support,
                    0.0,
                    max(0.0, high_power),
                    max(0.0, -low_power),
                )
        # A whole interval on its power limit also has an exact linear energy
        # trajectory. Check the request's interior extremum before using it.
        power = device.active_limit_mw * (1 if direction > 0 else -1)
        end = energy_start_mj - factor * power * duration_s
        points = [0.0, duration_s]
        ratio = -factor * power / (recovery * b * amplitude) if amplitude else -1.0
        turning = -log(ratio) / b if ratio > 0 else -1.0
        if 0 < turning < duration_s:
            points.append(turning)
        requests = [amplitude * exp(-b * t) + (x0 - factor * power * t) / recovery for t in points]
        saturated = min(requests) >= power if power > 0 else max(requests) <= power
        if saturated and floor <= end <= ceiling:
            request_energy = (
                amplitude * tau * (1 - exp(-duration_s / tau))
                + x0 / recovery * duration_s
                - factor * power / (2 * recovery) * duration_s**2
            )
            return SmoothingStep(
                end,
                final_filter,
                power,
                power * (factor - 1),
                request_energy / duration_s,
                abs(request_energy - power * duration_s),
                max(0.0, power),
                max(0.0, -power),
            )
    totals = np.zeros(5)  # inventory change, support, loss, request, absolute unmet
    energy, time = energy_start_mj, 0.0
    peaks = [0.0, 0.0]

    def request(t: float, inventory: float) -> float:
        return amplitude * exp(-t / tau) + (inventory - energy_target_mj) / recovery

    def held_segment(end: float) -> None:
        nonlocal time
        integral = amplitude * tau * (exp(-time / tau) - exp(-end / tau)) + (
            energy - energy_target_mj
        ) / recovery * (end - time)
        totals[3] += integral
        totals[4] += abs(integral)
        time = end

    if (
        ceiling == floor
        or device.active_limit_mw == 0
        or (amplitude == 0 and energy == energy_target_mj)
    ):
        held_segment(duration_s)
    for _ in range(16):
        if time >= duration_s:
            break
        command = request(time, energy)
        outward = (energy <= floor and command >= 0) or (energy >= ceiling and command <= 0)
        if outward:
            bias = (energy - energy_target_mj) / recovery
            ratio = -bias / amplitude if amplitude else -1.0
            crossing = -tau * log(ratio) if ratio > 0 else float("inf")
            if not time < crossing < duration_s:
                held_segment(duration_s)
                break
            # Move past the zero derivative at the boundary before restarting.
            held_segment(min(duration_s, crossing + min(1e-9, duration_s * 1e-7)))
            if time >= duration_s:
                break
        segment_start, inventory_start = time, energy

        def rhs(
            t: float, state: NDArray[np.float64], initial: float = inventory_start
        ) -> NDArray[np.float64]:
            desired = request(t, initial + float(state[0]))
            power = float(np.clip(desired, -device.active_limit_mw, device.active_limit_mw))
            loss = max(power, 0) * (1 / device.discharge_efficiency - 1) + max(-power, 0) * (
                1 - device.charge_efficiency
            )
            return np.array([-power - loss, power, loss, desired, abs(desired - power)])

        def lower(t: float, state: NDArray[np.float64], initial: float = inventory_start) -> float:
            return initial + float(state[0]) - floor

        def upper(t: float, state: NDArray[np.float64], initial: float = inventory_start) -> float:
            return initial + float(state[0]) - ceiling

        lower.terminal, lower.direction = True, -1.0  # type: ignore[attr-defined]
        upper.terminal, upper.direction = True, 1.0  # type: ignore[attr-defined]
        solved = solve_ivp(
            rhs,
            (time, duration_s),
            np.zeros(5),
            events=(lower, upper),
            dense_output=True,
            rtol=1e-9,
            atol=1e-9,
            max_step=min(duration_s, tau, recovery),
        )
        if not solved.success or solved.sol is None:
            raise ValueError("storage interval integration did not converge")
        time = float(solved.t[-1])
        if time <= segment_start:
            raise ValueError("storage boundary integration made no progress")
        totals += solved.y[:, -1]
        energy = inventory_start + float(solved.y[0, -1])
        if len(solved.t_events[0]):
            energy = floor
        elif len(solved.t_events[1]):
            energy = ceiling

        def power_at(
            t: float,
            dense: Callable[[float], NDArray[np.float64]] = solved.sol,
            function: Callable[[float, NDArray[np.float64]], NDArray[np.float64]] = rhs,
        ) -> float:
            return float(function(t, dense(t))[1])

        for index, sign in enumerate((1.0, -1.0)):
            optimum = minimize_scalar(
                lambda t, sign=sign: -sign * power_at(t),
                bounds=(segment_start, time),
                method="bounded",
                options={"xatol": 1e-10},
            )
            peaks[index] = max(
                peaks[index],
                sign * power_at(segment_start),
                sign * power_at(time),
                -float(optimum.fun),
            )
    else:
        raise ValueError("too many storage boundary transitions in one interval")
    # Derive the end state from integrated flows so the returned energy ledger
    # closes despite tiny root-finding roundoff; bounds are checked explicitly.
    end = energy_start_mj - float(totals[1] + totals[2])
    tolerance = 1e-7 * max(1.0, abs(float(totals[1])), abs(float(totals[2])))
    if not floor - tolerance <= end <= ceiling + tolerance:
        raise ValueError("integrated storage inventory exceeds SOC bounds")
    return SmoothingStep(
        min(ceiling, max(floor, end)),
        final_filter,
        float(totals[1] / duration_s),
        float(totals[2] / duration_s),
        float(totals[3] / duration_s),
        float(totals[4]),
        peaks[0],
        peaks[1],
    )
