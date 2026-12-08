"""Quasi-static AC power quality and constrained short-duration storage replay.

No EMT, PLL, harmonics, UPS DC-link dynamics, unbalance or IEC flickermeter.
Voltage excursion is reported in pu; it is never labelled Pst.
"""

from dataclasses import dataclass, replace
from math import isfinite, sqrt

import numpy as np
import pandas as pd
from scipy.optimize import brentq

from datacenter_simulator.methods.converter_capability import ac_capability_mva
from datacenter_simulator.methods.power_smoothing import integrate_smoothing_interval
from datacenter_simulator.models.active_rectifier import ACConverterEnvelope
from datacenter_simulator.models.devices import finite
from datacenter_simulator.models.power_quality import EStatcom, WeakGrid


@dataclass(frozen=True)
class PCCSolution:
    voltage_pu: complex
    source_p_mw: float
    source_q_mvar: float
    grid_loss_mw: float


def solve_pcc(grid: WeakGrid, p_mw: float, q_mvar: float) -> PCCSolution:
    """High-voltage root of a balanced constant-PQ two-bus circuit.

    P/Q are net receiving-PCC demand, positive for consumption. Source power
    includes impedance losses. Raise if there is no positive high-voltage
    root. Solvability does not establish dynamic stability.
    """
    if not isfinite(p_mw) or not isfinite(q_mvar):
        raise ValueError("P and Q must be finite")
    s = complex(p_mw, q_mvar) / grid.base_mva
    z, e = grid.impedance_pu, grid.source_voltage_pu
    a = (z * s.conjugate()).real
    b = abs(z * s) ** 2
    discriminant = (e * e - 2 * a) ** 2 - 4 * b
    if discriminant < 0:
        raise ValueError("no high-voltage AC solution for this grid/load")
    y = (e * e - 2 * a + sqrt(discriminant)) / 2
    if y <= 0:
        raise ValueError("no positive PCC voltage")
    v = (y + z.conjugate() * s) / e
    loss = z * abs(s) ** 2 / y * grid.base_mva
    return PCCSolution(v, p_mw + loss.real, q_mvar + loss.imag, loss.real)


def validate_power_profile(profile: pd.DataFrame) -> float:
    """Return dt for uniform interval-start samples beginning at zero.

    Each row is held over [time_s, time_s + dt); the final row is a full
    interval, not an endpoint-only sample. At least two rows are required.
    """
    required = ["time_s", "load_mw", "load_mvar"]
    if not set(required).issubset(profile.columns) or len(profile) < 2:
        raise ValueError("need >=2 rows with time_s, load_mw and load_mvar")
    values = profile[required].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values[:, 1] < 0).any():
        raise ValueError("profile must be finite with nonnegative active demand")
    intervals = np.diff(values[:, 0])
    dt = float(intervals[0])
    if values[0, 0] != 0 or dt <= 0 or not np.allclose(intervals, dt, atol=1e-9, rtol=1e-9):
        raise ValueError("time_s must start at zero and have uniform positive spacing")
    return dt


@dataclass
class PowerQualityResult:
    timeseries: pd.DataFrame
    summary: dict[str, float]


def _summary(frame: pd.DataFrame, dt: float) -> dict[str, float]:
    v = frame.voltage_pu.to_numpy()
    return {
        "duration_s": len(frame) * dt,
        "pcc_active_swing_mw": float(np.ptp(frame.pcc_p_mw)),
        "source_active_swing_mw": float(np.ptp(frame.source_p_mw)),
        "pcc_ramp_max_mw_per_s": float(np.max(np.abs(np.diff(frame.pcc_p_mw))) / dt),
        "voltage_excursion_pu": float(np.ptp(v)),
        "voltage_min_pu": float(v.min()),
        "voltage_max_pu": float(v.max()),
        "grid_loss_mwh": float(frame.grid_loss_mw.sum() * dt / 3600),
    }


def _reactive_dispatch(grid: WeakGrid, p: float, q_load: float, limit: float, c: EStatcom) -> float:
    if limit == 0 or c.voltage_gain_mvar_per_pu == 0:
        return 0.0

    def residual(q: float) -> float:
        v = abs(solve_pcc(grid, p, q_load - q).voltage_pu)
        return q - c.voltage_gain_mvar_per_pu * (c.voltage_reference_pu - v)

    # Positive Q is injection. Restrict absorption to the solvable branch.
    high = limit
    high_residual = residual(high)
    low = -limit
    try:
        low_residual = residual(low)
    except ValueError:
        invalid, valid = low, high
        for _ in range(60):
            middle = (invalid + valid) / 2
            try:
                residual(middle)
                valid = middle
            except ValueError:
                invalid = middle
        low = valid
        low_residual = residual(low)
        if low_residual > 0:
            raise ValueError("voltage droop requests an unsolvable operating point") from None
    if low_residual >= 0:
        return low
    if high_residual <= 0:
        return high
    return float(brentq(residual, low, high, xtol=1e-10))


def simulate_power_quality(
    profile: pd.DataFrame, grid: WeakGrid, compensator: EStatcom | None = None
) -> PowerQualityResult:
    """Replay no support, Q-only STATCOM (zero energy), or finite E-STATCOM.

    Held-load filter endpoints are analytic; storage powers/losses are interval
    averages from event-resolved integration. Instantaneous active peaks reserve
    the MVA headroom for the interval-held reactive command. PCC voltage uses
    interval-average P/Q and does not resolve within-interval voltage extrema.
    Positive P discharges storage. Converter response remains ideal.
    """
    dt = validate_power_profile(profile)
    profile = profile[["time_s", "load_mw", "load_mvar"]].astype(float)
    c = compensator
    energy = 0.0 if c is None else c.initial_soc * c.nominal_energy_mj
    initial = energy
    filtered = float(profile.load_mw.iloc[0])
    rows = []
    for time, load, reactive in profile[["time_s", "load_mw", "load_mvar"]].itertuples(
        index=False, name=None
    ):
        start = energy
        p = q = loss = requested = 0.0
        p_limited = q_limited = False
        filter_start = filtered
        peak_discharge = peak_charge = unmet = 0.0
        current_peak = 0.0
        current_limited = False
        if c is not None:
            step = integrate_smoothing_interval(load, filtered, energy, initial, dt, c)
            if c.ac_current_limit_a is not None or c.pq_priority == "q":
                envelope = ACConverterEnvelope(c.rating_mva, grid.nominal_kv, c.ac_current_limit_a)
                active_cap, q = c.active_limit_mw, 0.0
                for _ in range(100):
                    step = integrate_smoothing_interval(
                        load, filtered, energy, initial, dt, replace(c, active_limit_mw=active_cap)
                    )
                    endpoints = (step.peak_discharge_mw, -step.peak_charge_mw)
                    voltages = [
                        abs(solve_pcc(grid, load - value, reactive - q).voltage_pu)
                        for value in endpoints
                    ]
                    lowest_voltage = min(voltages)
                    capacity = ac_capability_mva(envelope, lowest_voltage)
                    peak = max(step.peak_discharge_mw, step.peak_charge_mw)
                    if c.pq_priority == "p":
                        next_cap = min(c.active_limit_mw, capacity)
                        q_limit = sqrt(max(0.0, capacity**2 - min(peak, capacity) ** 2))
                        next_q = _reactive_dispatch(
                            grid, load - step.support_mean_mw, reactive, q_limit, c
                        )
                    else:
                        mean_v = abs(
                            solve_pcc(grid, load - step.support_mean_mw, reactive - q).voltage_pu
                        )
                        next_q = float(
                            np.clip(
                                c.voltage_gain_mvar_per_pu * (c.voltage_reference_pu - mean_v),
                                -capacity,
                                capacity,
                            )
                        )
                        next_cap = min(c.active_limit_mw, sqrt(max(0.0, capacity**2 - next_q**2)))
                    if max(abs(next_cap - active_cap), abs(next_q - q)) < 1e-8:
                        break
                    active_cap = 0.5 * (active_cap + next_cap)
                    q = 0.5 * (q + next_q)
                else:
                    raise ValueError("E-STATCOM current/voltage capability did not converge")
                current_peak = max(
                    abs(complex(value, q)) * 1000 / (sqrt(3) * grid.nominal_kv * v)
                    for value, v in zip(endpoints, voltages, strict=True)
                )
                if c.ac_current_limit_a is not None and current_peak > c.ac_current_limit_a + 1e-5:
                    raise ValueError("E-STATCOM interval peak violates the solved current limit")
                current_limited = (
                    c.ac_current_limit_a is not None and capacity < c.rating_mva - 1e-7
                )
            filtered, energy = step.filter_end_mw, step.energy_end_mj
            p, loss, requested = step.support_mean_mw, step.loss_mean_mw, step.request_mean_mw
            peak_discharge, peak_charge = step.peak_discharge_mw, step.peak_charge_mw
            unmet = step.unmet_smoothing_mj
            p_limited = unmet > 1e-8
            peak_active = max(peak_discharge, peak_charge)
            if c.ac_current_limit_a is None and c.pq_priority == "p":
                q_limit = sqrt(max(0.0, c.rating_mva**2 - peak_active**2))
                q = _reactive_dispatch(grid, load - p, reactive, q_limit, c)
        solution = solve_pcc(grid, load - p, reactive - q)
        v = abs(solution.voltage_pu)
        requested_q = 0.0
        constraints = []
        if c is not None:
            requested_q = c.voltage_gain_mvar_per_pu * (c.voltage_reference_pu - v)
            q_limited = abs(q - requested_q) > 1e-7
            if p_limited:
                constraints.append("active_power_or_energy")
            if current_limited and (p_limited or q_limited):
                constraints.append("ac_current")
            if q_limited or (p_limited and c.pq_priority == "q"):
                constraints.append("shared_pq_capacity")
            if c.ac_current_limit_a is None and c.pq_priority == "p":
                current_peak = max(
                    abs(complex(value, q))
                    * 1000
                    / (
                        sqrt(3)
                        * grid.nominal_kv
                        * abs(solve_pcc(grid, load - value, reactive - q).voltage_pu)
                    )
                    for value in (peak_discharge, -peak_charge)
                )
        rows.append(
            {
                "time_s": time,
                "load_mw": load,
                "load_mvar": reactive,
                "pcc_p_mw": load - p,
                "pcc_q_mvar": reactive - q,
                "source_p_mw": solution.source_p_mw,
                "grid_loss_mw": solution.grid_loss_mw,
                "voltage_pu": v,
                "support_p_mw": p,
                "support_q_mvar": q,
                "requested_p_mw": requested,
                "requested_q_mvar": requested_q,
                "unmet_q_mvar": requested_q - q,
                "limiting_constraints": ";".join(constraints),
                "filter_start_mw": filter_start,
                "filter_end_mw": filtered,
                "support_peak_discharge_mw": peak_discharge,
                "support_peak_charge_mw": peak_charge,
                "unmet_smoothing_mj": unmet,
                "converter_peak_mva": abs(complex(max(peak_discharge, peak_charge), q)),
                "converter_mva": abs(complex(p, q)),
                "converter_current_a": abs(complex(p, q)) * 1000 / (sqrt(3) * grid.nominal_kv * v),
                "converter_peak_current_a": current_peak,
                "current_limited": current_limited,
                "energy_start_mj": start,
                "energy_end_mj": energy,
                "converter_loss_mw": loss,
                "energy_balance_error_mj": energy - start + (p + loss) * dt,
                "p_limited": p_limited,
                "q_limited": q_limited,
            }
        )
    frame = pd.DataFrame(rows)
    summary = _summary(frame, dt)
    summary.update(
        {
            "initial_energy_mj": initial,
            "terminal_energy_mj": energy,
            "net_storage_depletion_mj": initial - energy,
            "converter_loss_mwh": float(frame.converter_loss_mw.sum() * dt / 3600),
            "p_limited_fraction": float(frame.p_limited.mean()),
            "q_limited_fraction": float(frame.q_limited.mean()),
            "converter_peak_mva": float(frame.converter_peak_mva.max()),
            "converter_peak_current_a": float(frame.converter_peak_current_a.max()),
            "unmet_smoothing_mj": float(frame.unmet_smoothing_mj.sum()),
            "energy_swing_mj": float(
                max(initial, frame.energy_end_mj.max()) - min(initial, frame.energy_end_mj.min())
            ),
            "energy_balance_error_max_mj": float(frame.energy_balance_error_mj.abs().max()),
        }
    )
    return PowerQualityResult(frame, summary)


def ideal_source_benchmark(
    profile: pd.DataFrame, grid: WeakGrid, *, auxiliary_impedance_ratio: float = 1.0
) -> PowerQualityResult:
    """Unlimited auxiliary voltage source behind finite impedance at the PCC.

    Sources have the SAME phasor. Z_aux = ratio * Z_grid. Original-grid power
    is separated from total demand. The auxiliary supplies sustained energy;
    it is not a zero-energy STATCOM or a physically sized storage device.
    """
    dt = validate_power_profile(profile)
    profile = profile[["time_s", "load_mw", "load_mvar"]].astype(float)
    finite("auxiliary_impedance_ratio", auxiliary_impedance_ratio, strict=True)
    ratio = auxiliary_impedance_ratio
    equivalent = replace(grid, scr=grid.scr * (1 + 1 / ratio))
    grid_share = ratio / (1 + ratio)
    rows = []
    for time, p, q in profile[["time_s", "load_mw", "load_mvar"]].itertuples(
        index=False, name=None
    ):
        solution = solve_pcc(equivalent, p, q)
        rows.append(
            {
                "time_s": time,
                "load_mw": p,
                "load_mvar": q,
                "pcc_p_mw": p * grid_share,
                "pcc_q_mvar": q * grid_share,
                "source_p_mw": solution.source_p_mw * grid_share,
                "grid_loss_mw": solution.grid_loss_mw * grid_share,
                "voltage_pu": abs(solution.voltage_pu),
                "auxiliary_p_mw": p * (1 - grid_share),
                "auxiliary_q_mvar": q * (1 - grid_share),
            }
        )
    frame = pd.DataFrame(rows)
    summary = _summary(frame, dt)
    summary["auxiliary_delivered_mwh"] = float(frame.auxiliary_p_mw.sum() * dt / 3600)
    return PowerQualityResult(frame, summary)


def sizing_sweep(
    profiles: dict[str, pd.DataFrame],
    grids: tuple[WeakGrid, ...],
    candidates: tuple[EStatcom, ...],
    *,
    maximum_swing_mw: float,
    maximum_voltage_excursion_pu: float,
) -> pd.DataFrame:
    """Evaluate every profile/grid/candidate; infeasible AC cases stay failed.

    Thresholds are user-selected screens, not flicker emission limits. A
    candidate passes the envelope only if every tested case passes. Cost and
    untested combinations are not inferred; several sizes may be non-dominated.
    """
    finite("maximum_swing_mw", maximum_swing_mw)
    finite("maximum_voltage_excursion_pu", maximum_voltage_excursion_pu)
    if not profiles or not grids or not candidates:
        raise ValueError("profiles, grids and candidates must be nonempty")
    for profile in profiles.values():
        validate_power_profile(profile)
    rows = []
    for number, candidate in enumerate(candidates):
        for grid in grids:
            for name, profile in profiles.items():
                row: dict[str, object] = {
                    "candidate": number,
                    "rating_mva": candidate.rating_mva,
                    "nominal_energy_mj": candidate.nominal_energy_mj,
                    "usable_energy_mj": candidate.usable_energy_mj,
                    "scr": grid.scr,
                    "profile": name,
                }
                try:
                    result = simulate_power_quality(profile, grid, candidate)
                    row.update(result.summary)
                    row["screen_pass"] = (
                        result.summary["pcc_active_swing_mw"] <= maximum_swing_mw
                        and result.summary["voltage_excursion_pu"] <= maximum_voltage_excursion_pu
                    )
                    row["status"] = "solved"
                except ValueError as error:
                    row.update(screen_pass=False, status=str(error))
                rows.append(row)
    frame = pd.DataFrame(rows)
    frame["passes_all_tested_cases"] = frame.groupby("candidate").screen_pass.transform("all")
    return frame
