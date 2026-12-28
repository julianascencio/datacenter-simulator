"""Constrained allocation of additional IT MW, then facility electricity replay."""

from collections.abc import Sequence

import numpy as np
from pyproj import Geod
from scipy.optimize import linprog

from datacenter_simulator.methods.power_siting import simulate_grid_day
from datacenter_simulator.models.continental_capacity import Assignment, Hub, Market
from datacenter_simulator.models.devices import finite

_EARTH = Geod(ellps="WGS84")


def fibre_rtt_ms(origin: Market, hub: Hub) -> float:
    """Proxy round trip with 35% route stretch, 200 km/ms fibre and 3 ms fixed."""
    _, _, distance_m = _EARTH.inv(origin.lon, origin.lat, hub.lon, hub.lat)
    return 3 + 2 * 1.35 * distance_m / 200_000


def allocate_capacity(
    hubs: Sequence[Hub],
    markets: Sequence[Market],
    *,
    training_mw: float,
    inference_mw: float,
    conventional_mw: float,
    max_rtt_ms: float = 20,
    domestic_inference: bool = False,
) -> list[Assignment]:
    """Maximise served IT, then favour low-latency inference and eligible training.

    All inputs refer to one continent and new capacity only. Continuous flows
    share each cluster's facility budget across all workloads. Missing edges
    cannot be used even if a different market has spare capacity.
    """
    for label, amount in (
        ("training_mw", training_mw),
        ("inference_mw", inference_mw),
        ("conventional_mw", conventional_mw),
        ("max_rtt_ms", max_rtt_ms),
    ):
        finite(label, amount)
    if not hubs or not markets or len({p.continent for p in (*hubs, *markets)}) != 1:
        raise ValueError("provide hubs and markets from one continent")
    if len({h.name for h in hubs}) != len(hubs) or len({m.name for m in markets}) != len(markets):
        raise ValueError("duplicate hub or market name")

    # One row per hub, two pooled workloads, then one row per inference market.
    population = sum(m.population for m in markets)
    limits = [
        *(h.grid_mw / h.pue for h in hubs),
        training_mw,
        conventional_mw,
        *(inference_mw * m.population / population for m in markets),
    ]
    edges: list[tuple[int, int, float]] = []
    for i, hub in enumerate(hubs):
        if not hub.grid_mw:
            continue
        if hub.training:
            edges.append((i, 0, 0.0))
        edges.append((i, 1, 0.0))
        for j, market in enumerate(markets, start=2):
            if domestic_inference and hub.country != market.country:
                continue
            rtt = fibre_rtt_ms(market, hub)
            if rtt <= max_rtt_ms:
                edges.append((i, j, rtt))
    if not edges:
        return []
    matrix = np.zeros((len(limits), len(edges)))
    cost = np.zeros(len(edges))
    for k, (i, j, rtt) in enumerate(edges):
        matrix[i, k] = matrix[len(hubs) + j, k] = 1
        # Break ties in the maximum-throughput solution, never trade away IT MW.
        priority = 2 if j == 0 else 0 if j == 1 else 4
        cost[k] = hubs[i].pue - priority + rtt / max(1.0, max_rtt_ms)
    ones = np.ones(len(edges))
    first = linprog(-ones, A_ub=matrix, b_ub=limits, method="highs")
    if not first.success:
        raise RuntimeError(f"capacity optimisation failed: {first.message}")
    best = linprog(
        cost, A_ub=matrix, b_ub=limits, A_eq=ones[None, :], b_eq=[-first.fun], method="highs"
    )
    if not best.success:
        raise RuntimeError(f"allocation tie-break failed: {best.message}")
    result = []
    for (i, j, rtt), mw in zip(edges, best.x, strict=True):
        if mw > 1e-8:
            result.append(
                Assignment(
                    hubs[i].name,
                    ("training", "conventional")[j] if j < 2 else "inference",
                    float(mw),
                    markets[j - 2].name if j >= 2 else None,
                    rtt if j >= 2 else None,
                )
            )
    return result


def annual_facility_twh(
    training_mw: float, inference_mw: float, conventional_mw: float, pue: float, grid_mw: float
) -> float:
    """Replay one synthetic day at the facility meter for 365 days.

    Training averages 75%, inference 40% and conventional IT 35%. Nameplate
    feasibility is separate from energy. Reject overloaded designs even when
    the representative day's operating load would fit.
    """
    for name, value in (
        ("training", training_mw),
        ("inference", inference_mw),
        ("conventional", conventional_mw),
        ("grid_mw", grid_mw),
    ):
        finite(name, value)
    finite("pue", pue, 1)
    total = training_mw + inference_mw + conventional_mw
    if total * pue > grid_mw + 1e-6:
        raise ValueError("allocated design power exceeds the facility connection")
    if not total:
        return 0.0
    day = [
        1000 * (0.75 * training_mw + factor * inference_mw + 0.35 * conventional_mw)
        for factor in (0.25, 0.40, 0.55)
        for _ in range(8)
    ]
    dispatch = simulate_grid_day(day, pue=pue, grid_import_limit_kw=grid_mw * 1000)
    return dispatch.summary["grid_import_mwh"] * 365 / 1e6
