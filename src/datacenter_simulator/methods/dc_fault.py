"""Event-resolved RLC fault-bus replay with an auditable energy ledger."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from scipy.integrate import solve_ivp
from scipy.optimize import brentq, minimize_scalar

from datacenter_simulator.models.dc_fault import (
    DCFaultCircuit,
    FaultCapacitorBranch,
    FaultControlledSource,
)
from datacenter_simulator.models.devices import finite


@dataclass
class DCFaultResult:
    timeseries: pd.DataFrame
    events: pd.DataFrame
    summary: dict[str, Any]


def simulate_dc_fault(
    circuit: DCFaultCircuit,
    *,
    duration_s: float,
    report_step_s: float,
    max_step_s: float | None = None,
    rtol: float = 1e-9,
    atol: float = 1e-9,
) -> DCFaultResult:
    """Solve a common fault bus fed by explicit capacitor branches and sources.

    Positive branch current flows into the fault bus. Branch resistors and the
    fault dissipate I²R. Terminal source power is Vbus*Isource, never nominal
    voltage times an independent current. Negative voltages/currents are valid
    passive RLC states, not proof that real converters tolerate those states.

    Scheduled topology/control changes split integration exactly. An ideal clamp
    absorbs 0.5*L*I² at declared inductive isolation; disconnected capacitor energy
    remains stored. Dense accepted-step peak searches keep peaks distinct from
    reporting averages. This is a bounded circuit, not a general EMT package.
    """
    for name, value in (
        ("duration_s", duration_s),
        ("report_step_s", report_step_s),
        ("rtol", rtol),
        ("atol", atol),
    ):
        finite(name, value, strict=True)
    max_step = report_step_s if max_step_s is None else max_step_s
    finite("max_step_s", max_step, strict=True)
    caps, sources = circuit.capacitors, circuit.sources
    n, m = len(caps), len(sources)
    # V[n], I_L[n], fault/resistor/source-net/clamp J, source-delivered J[m].
    fault_i, resistor_i, source_i, clamp_i = range(2 * n, 2 * n + 4)
    delivered_offset = 2 * n + 4
    state = np.zeros(delivered_offset + m)
    state[:n] = [c.initial_voltage_v for c in caps]
    state[n : 2 * n] = [c.initial_current_a for c in caps]
    connected = np.ones(n, dtype=bool)
    enabled = np.array([s.available_bus_energy_j != 0 for s in sources], dtype=bool)
    initial_energy = sum(
        0.5 * c.capacitance_f * c.initial_voltage_v**2
        + 0.5 * c.inductance_h * c.initial_current_a**2
        for c in caps
    )
    scheduled = {duration_s}
    components: tuple[FaultCapacitorBranch | FaultControlledSource, ...] = (*caps, *sources)
    for component in components:
        if (
            component.disconnect_after_s is not None
            and 0 < component.disconnect_after_s < duration_s
        ):
            scheduled.add(component.disconnect_after_s)
    scheduled.update(
        s.current_limit_delay_s for s in sources if 0 < s.current_limit_delay_s < duration_s
    )
    report_times = np.unique(np.append(np.arange(0, duration_s, report_step_s), duration_s))
    rows: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    peak_fault = 0.0
    peak_branches = np.zeros(n)
    peak_sources = np.zeros(m)
    now = 0.0

    def storage(y: NDArray[np.float64]) -> float:
        return float(
            sum(
                0.5 * c.capacitance_f * y[i] ** 2 + 0.5 * c.inductance_h * y[n + i] ** 2
                for i, c in enumerate(caps)
            )
        )

    while now < duration_s - 1e-14:
        changes = []
        for i, c in enumerate(caps):
            if (
                connected[i]
                and c.disconnect_after_s is not None
                and now >= c.disconnect_after_s - 1e-14
            ):
                absorbed = 0.5 * c.inductance_h * state[n + i] ** 2
                state[clamp_i] += absorbed
                state[n + i] = 0
                connected[i] = False
                changes.append(f"isolated:{c.id}")
                events.append(
                    {
                        "time_s": now,
                        "component": c.id,
                        "event": "isolation",
                        "clamp_absorbed_j": float(absorbed),
                    }
                )
        for j, s in enumerate(sources):
            if (
                enabled[j]
                and s.disconnect_after_s is not None
                and now >= s.disconnect_after_s - 1e-14
            ):
                enabled[j] = False
                changes.append(f"isolated:{s.id}")
                events.append(
                    {
                        "time_s": now,
                        "component": s.id,
                        "event": "isolation",
                        "clamp_absorbed_j": 0.0,
                    }
                )
        limits = np.array(
            [
                s.pre_limit_current_a
                if now < s.current_limit_delay_s - 1e-14
                else s.limited_current_a
                for s in sources
            ]
        )
        for j, source in enumerate(sources):
            if (
                enabled[j]
                and source.current_limit_delay_s > 0
                and abs(now - source.current_limit_delay_s) < 1e-14
            ):
                events.append(
                    {
                        "time_s": now,
                        "component": source.id,
                        "event": "current_limit",
                        "clamp_absorbed_j": 0.0,
                    }
                )
        end = min(t for t in scheduled if t > now + 1e-14)

        def operating_point(
            y: NDArray[np.float64],
            current_limits: NDArray[np.float64] = limits,
        ) -> tuple[float, NDArray[np.float64], NDArray[np.float64]]:
            def currents(voltage: float) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
                branch = np.zeros(n)
                for i, c in enumerate(caps):
                    if connected[i]:
                        value = y[n + i] if c.inductance_h else (y[i] - voltage) / c.resistance_ohm
                        branch[i] = max(0.0, value) if c.reverse_blocking else value
                source = np.array(
                    [
                        float(
                            np.clip(
                                (s.open_circuit_voltage_v - voltage) / s.droop_resistance_ohm,
                                0 if s.reverse_blocking else -current_limits[j],
                                current_limits[j],
                            )
                        )
                        if enabled[j]
                        else 0.0
                        for j, s in enumerate(sources)
                    ]
                )
                return branch, source

            resistance = circuit.fault_resistance_ohm
            if resistance == 0:
                voltage = 0.0
            else:

                def residual(v: float) -> float:
                    branch, source = currents(v)
                    return float(branch.sum() + source.sum() - v / resistance)

                bound = max(
                    1.0,
                    float(np.max(np.abs(y[: 2 * n]))) if n else 1.0,
                    sum(s.open_circuit_voltage_v for s in sources),
                    resistance * (float(np.abs(y[n : 2 * n]).sum()) + float(current_limits.sum())),
                )
                for _ in range(32):
                    if residual(-bound) >= 0 and residual(bound) <= 0:
                        break
                    bound *= 2
                else:
                    raise ValueError("fault bus algebraic solution could not be bounded")
                voltage = float(brentq(residual, -bound, bound, xtol=1e-11, rtol=1e-13))
            branch, source = currents(voltage)
            return voltage, branch, source

        def rhs(time: float, y: NDArray[np.float64]) -> NDArray[np.float64]:
            voltage, branch, source = operating_point(y)
            derivative = np.zeros_like(y)
            for i, c in enumerate(caps):
                if connected[i]:
                    derivative[i] = -branch[i] / c.capacitance_f
                    if c.inductance_h:
                        derivative[n + i] = (
                            y[i] - voltage - c.resistance_ohm * branch[i]
                        ) / c.inductance_h
            fault_current = float(branch.sum() + source.sum())
            derivative[fault_i] = fault_current**2 * circuit.fault_resistance_ohm
            derivative[resistor_i] = sum(
                c.resistance_ohm * branch[i] ** 2 for i, c in enumerate(caps)
            )
            derivative[source_i] = voltage * source.sum()
            derivative[delivered_offset:] = np.maximum(0.0, voltage * source)
            return derivative

        def record(
            time: float,
            y: NDArray[np.float64],
            phase: str,
            active_limits: NDArray[np.float64] = limits,
        ) -> None:
            voltage, branch, source = operating_point(y)
            row: dict[str, Any] = {
                "time_s": time,
                "phase": phase,
                "bus_voltage_v": voltage,
                "fault_current_a": float(branch.sum() + source.sum()),
                "stored_energy_j": storage(y),
                "fault_energy_j": float(y[fault_i]),
                "branch_resistor_energy_j": float(y[resistor_i]),
                "source_bus_energy_j": float(y[source_i]),
                "clamp_absorbed_j": float(y[clamp_i]),
                "energy_balance_error_j": initial_energy
                + y[source_i]
                - storage(y)
                - y[fault_i]
                - y[resistor_i]
                - y[clamp_i],
            }
            for i, c in enumerate(caps):
                row.update(
                    {
                        f"{c.id}_voltage_v": float(y[i]),
                        f"{c.id}_current_a": float(branch[i]),
                        f"{c.id}_connected": bool(connected[i]),
                    }
                )
            for j, s in enumerate(sources):
                row.update(
                    {
                        f"{s.id}_current_a": float(source[j]),
                        f"{s.id}_limit_a": float(active_limits[j]),
                        f"{s.id}_delivered_j": float(y[delivered_offset + j]),
                        f"{s.id}_enabled": bool(enabled[j]),
                    }
                )
            rows.append(row)

        record(now, state, ";".join(changes) or "segment_start")
        quota_events = []
        quota_indices = []
        for j, source in enumerate(sources):
            if enabled[j] and source.available_bus_energy_j is not None:

                def exhausted(
                    t: float,
                    y: NDArray[np.float64],
                    j: int = j,
                    quota: float = source.available_bus_energy_j,
                ) -> float:
                    return float(y[delivered_offset + j] - quota)

                exhausted.terminal, exhausted.direction = True, 1.0  # type: ignore[attr-defined]
                quota_events.append(exhausted)
                quota_indices.append(j)
        solved = solve_ivp(
            rhs,
            (now, end),
            state,
            method="DOP853",
            dense_output=True,
            events=quota_events or None,
            rtol=rtol,
            atol=atol,
            max_step=max_step,
        )
        if not solved.success or solved.sol is None:
            raise ValueError("DC transient integration failed")
        stop = float(solved.t[-1])
        if stop <= now + 1e-15:
            raise ValueError("DC transient source event made no progress")
        for t in np.unique(
            np.append(report_times[(report_times > now) & (report_times <= stop)], stop)
        ):
            record(float(t), solved.sol(float(t)), "interval_end" if t == stop else "sample")

        # Search each accepted dense segment, rather than taking a reporting-grid
        # average as an instantaneous peak. Convergence remains independently tested.
        def currents_at(
            t: float, dense: Callable[[float], NDArray[np.float64]] = solved.sol
        ) -> NDArray[np.float64]:
            _, branch, source = operating_point(dense(t))
            return np.concatenate(([branch.sum() + source.sum()], branch, source))

        peak = np.concatenate(([peak_fault], peak_branches, peak_sources))
        for a, b in zip(solved.t[:-1], solved.t[1:], strict=True):
            for index in range(len(peak)):
                optimum = minimize_scalar(
                    lambda t, k=index: -abs(currents_at(t)[k]),
                    bounds=(float(a), float(b)),
                    method="bounded",
                    options={"xatol": 1e-13},
                )
                peak[index] = max(
                    peak[index],
                    abs(currents_at(float(a))[index]),
                    abs(currents_at(float(b))[index]),
                    -float(optimum.fun),
                )
        peak_fault, peak_branches, peak_sources = float(peak[0]), peak[1 : n + 1], peak[n + 1 :]
        state = solved.y[:, -1].copy()
        now = stop
        triggered = {
            quota_indices[k] for k, times in enumerate(solved.t_events or []) if len(times)
        }
        for j, source in enumerate(sources):
            quota = source.available_bus_energy_j
            if enabled[j] and quota is not None:
                # solve_ivp may report only the first of simultaneous terminal
                # events. Resolve every depleted source at the same state, or
                # an unreported source could start beyond its event root and
                # continue delivering unlimited energy. The tolerance is the
                # declared integration resolution, not replenished inventory.
                tolerance = max(atol, rtol * abs(quota))
                if j not in triggered and state[delivered_offset + j] < quota - tolerance:
                    continue
                enabled[j] = False
                events.append(
                    {
                        "time_s": now,
                        "component": source.id,
                        "event": "energy_exhausted",
                        "clamp_absorbed_j": 0.0,
                    }
                )
    frame = pd.DataFrame(rows)
    summary: dict[str, Any] = {
        "duration_s": duration_s,
        "initial_energy_j": initial_energy,
        "final_stored_energy_j": storage(state),
        "fault_energy_j": float(state[fault_i]),
        "branch_resistor_energy_j": float(state[resistor_i]),
        "source_bus_energy_j": float(state[source_i]),
        "clamp_absorbed_j": float(state[clamp_i]),
        "energy_balance_error_max_j": float(frame.energy_balance_error_j.abs().max()),
        "peak_fault_current_a": peak_fault,
        "peak_branch_current_a": dict(
            zip((c.id for c in caps), peak_branches.tolist(), strict=True)
        ),
        "peak_source_current_a": dict(
            zip((s.id for s in sources), peak_sources.tolist(), strict=True)
        ),
        "provenance": circuit.provenance,
        "rtol": rtol,
        "atol": atol,
        "max_step_s": max_step,
    }
    return DCFaultResult(
        frame,
        pd.DataFrame(events, columns=["time_s", "component", "event", "clamp_absorbed_j"]),
        summary,
    )
