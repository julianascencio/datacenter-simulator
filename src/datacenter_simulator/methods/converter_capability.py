"""Shared voltage-dependent P/Q capability and self-consistent PCC solution."""

from collections.abc import Callable
from dataclasses import dataclass
from math import isfinite, sqrt
from typing import Literal

import numpy as np
from scipy.optimize import brentq

from datacenter_simulator.models.active_rectifier import ACConverterEnvelope
from datacenter_simulator.models.devices import finite, fraction


@dataclass(frozen=True)
class PQDelivery:
    p_mw: float
    q_mvar: float
    voltage_pu: float
    current_a: float
    limit_mva: float
    limiting_constraints: tuple[str, ...]


def ac_capability_mva(
    envelope: ACConverterEnvelope, voltage_pu: float, available_fraction: float = 1
) -> float:
    """min(qualified MVA, sqrt(3) * actual line voltage * allowed line current)."""
    finite("voltage_pu", voltage_pu, strict=True)
    fraction("available_fraction", available_fraction)
    limit = envelope.rating_mva * available_fraction
    if envelope.current_limit_a is not None:
        limit = min(
            limit,
            sqrt(3)
            * envelope.nominal_ac_kv
            * voltage_pu
            * envelope.current_limit_a
            * available_fraction
            / 1000,
        )
    return limit


def clip_pq_at_voltage(
    request_p_mw: float,
    request_q_mvar: float,
    envelope: ACConverterEnvelope,
    voltage_pu: float,
    *,
    priority: Literal["p", "q"] = "p",
    p_bounds_mw: tuple[float, float] = (-float("inf"), float("inf")),
    available_fraction: float = 1,
) -> PQDelivery:
    """Signed P/Q allocation; caller defines the physical injection convention."""
    if not isfinite(request_p_mw) or not isfinite(request_q_mvar):
        raise ValueError("P/Q requests must be finite")
    lower, upper = p_bounds_mw
    if np.isnan([lower, upper]).any() or lower > 0 or upper < 0 or priority not in {"p", "q"}:
        raise ValueError("P bounds must include zero and priority must be p or q")
    limit = ac_capability_mva(envelope, voltage_pu, available_fraction)
    reasons: list[str] = []
    p = float(np.clip(request_p_mw, lower, upper))
    bounded_p = p
    if abs(p - request_p_mw) > 1e-8:
        reasons.append("active_boundary")
    if priority == "p":
        p = float(np.clip(p, -limit, limit))
        q_limit = sqrt(max(0.0, limit * limit - p * p))
        q = float(np.clip(request_q_mvar, -q_limit, q_limit))
    else:
        q = float(np.clip(request_q_mvar, -limit, limit))
        p_limit = sqrt(max(0.0, limit * limit - q * q))
        p = float(np.clip(p, -p_limit, p_limit))
    if abs(p - bounded_p) > 1e-8 or abs(q - request_q_mvar) > 1e-8:
        reasons.append(
            "ac_current"
            if limit < envelope.rating_mva * available_fraction - 1e-9
            else "apparent_power"
        )
    if reasons and available_fraction < 1:
        reasons.append("module_availability")
    current = abs(complex(p, q)) * 1000 / (sqrt(3) * envelope.nominal_ac_kv * voltage_pu)
    return PQDelivery(p, q, voltage_pu, current, limit, tuple(reasons))


def solve_pq_delivery(
    request_p_mw: float,
    request_q_mvar: float,
    envelope: ACConverterEnvelope,
    voltage_for: Callable[[float, float], float],
    *,
    voltage_guess_pu: float = 1,
    priority: Literal["p", "q"] = "p",
    p_bounds_mw: tuple[float, float] = (-float("inf"), float("inf")),
    available_fraction: float = 1,
) -> PQDelivery:
    """Solve capability at the same PCC voltage produced by delivered P/Q.

    ``voltage_for`` must use the caller's signed injections and return its
    valid high-voltage network solution. Failure to find a consistent point is
    explicit. A fallback bracket search supports difficult fixed-point cases.
    This is algebraic feasibility, not dynamic stability or grid-forming proof.
    """
    finite("voltage_guess_pu", voltage_guess_pu, strict=True)

    def delivery(v: float) -> PQDelivery:
        return clip_pq_at_voltage(
            request_p_mw,
            request_q_mvar,
            envelope,
            v,
            priority=priority,
            p_bounds_mw=p_bounds_mw,
            available_fraction=available_fraction,
        )

    def residual(v: float) -> float:
        result = delivery(v)
        actual = voltage_for(result.p_mw, result.q_mvar)
        finite("actual PCC voltage", actual, strict=True)
        return v - actual

    voltage = voltage_guess_pu
    for _ in range(80):
        try:
            mismatch = residual(voltage)
        except ValueError:
            break
        if abs(mismatch) < 1e-10:
            return delivery(voltage)
        voltage -= 0.5 * mismatch
        if voltage <= 0 or not isfinite(voltage):
            break
    previous: tuple[float, float] | None = None
    roots: list[float] = []
    for candidate in np.linspace(0.02, max(2.0, 2 * voltage_guess_pu), 160):
        v = float(candidate)
        try:
            value = residual(v)
        except ValueError:
            previous = None
            continue
        if abs(value) < 1e-10:
            roots.append(v)
        if previous is not None and previous[1] * value < 0:
            roots.append(float(brentq(residual, previous[0], v, xtol=1e-12)))
        previous = (v, value)
    if not roots:
        raise ValueError("converter/PCC capability did not converge to a feasible voltage")
    voltage = max(roots)
    if abs(residual(voltage)) > 1e-8:
        raise ValueError("converter/PCC capability residual exceeds tolerance")
    return delivery(voltage)
