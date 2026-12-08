"""Operational source-to-load reachability and shared-capacity screening.

This is a directed, lossless allocation model, not an electrical load-flow or
protection-coordination solver. Converter capacities are delivered usable kW;
transfer timing and stored energy belong to the sequence model.
"""

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd
from scipy.optimize import linprog

from datacenter_simulator.methods.resilience import CriticalRack, PowerFeed
from datacenter_simulator.models.devices import finite

ComponentKind = Literal[
    "source", "bus", "switch", "breaker", "bypass", "converter", "spare", "load"
]
KINDS = {"source", "bus", "switch", "breaker", "bypass", "converter", "spare", "load"}
SWITCH_KINDS = {"switch", "breaker", "bypass"}


@dataclass(frozen=True)
class DistributionComponent:
    id: str
    kind: ComponentKind
    capacity_kw: float | None = None
    normally_closed: bool = True
    failure_dependencies: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.id or self.kind not in KINDS:
            raise ValueError("component requires a nonempty id and recognized kind")
        if self.capacity_kw is not None:
            finite("capacity_kw", self.capacity_kw)
        if self.kind == "source" and self.capacity_kw is None:
            raise ValueError(f"source {self.id!r} needs an explicit finite capacity")
        if type(self.normally_closed) is not bool:
            raise ValueError("normally_closed must be boolean")
        if not self.normally_closed and self.kind not in SWITCH_KINDS:
            raise ValueError("only switch, breaker or bypass components can be normally open")
        if any(not x for x in self.failure_dependencies) or len(
            set(self.failure_dependencies)
        ) != len(self.failure_dependencies):
            raise ValueError("failure dependencies must be unique nonempty identities")


@dataclass(frozen=True)
class DistributionLink:
    id: str
    source: str
    target: str
    capacity_kw: float | None = None

    def __post_init__(self) -> None:
        if not self.id or not self.source or not self.target or self.source == self.target:
            raise ValueError("link needs an id and distinct endpoint identities")
        if self.capacity_kw is not None:
            finite("link capacity_kw", self.capacity_kw)


@dataclass(frozen=True)
class DistributionState:
    failed: frozenset[str] = frozenset()
    isolated: frozenset[str] = frozenset()
    switches_closed: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class ProtectedDemand:
    id: str
    demand_kw: float
    priority: int = 0

    def __post_init__(self) -> None:
        if not self.id or type(self.priority) is not int:
            raise ValueError("demand needs an id and integer priority (lower first)")
        finite("demand_kw", self.demand_kw)


@dataclass(frozen=True)
class DistributionPath:
    source: str
    load: str
    components: tuple[str, ...]
    links: tuple[str, ...]
    dependencies: tuple[str, ...]

    @property
    def resources(self) -> frozenset[str]:
        return frozenset((*self.components, *self.links))


@dataclass(frozen=True)
class DistributionNetwork:
    components: tuple[DistributionComponent, ...]
    links: tuple[DistributionLink, ...]
    max_paths: int = 256

    def __post_init__(self) -> None:
        ids = [x.id for x in self.components] + [x.id for x in self.links]
        if not self.components or len(ids) != len(set(ids)):
            raise ValueError("component and link identities must be globally unique")
        if type(self.max_paths) is not int or self.max_paths < 1:
            raise ValueError("max_paths must be a positive integer")
        by_id = {x.id: x for x in self.components}
        if not any(x.kind == "source" for x in self.components) or not any(
            x.kind == "load" for x in self.components
        ):
            raise ValueError("network needs at least one source and load")
        pairs = [(x.source, x.target) for x in self.links]
        if len(pairs) != len(set(pairs)):
            raise ValueError("parallel links are ambiguous; represent separate breakers explicitly")
        for link in self.links:
            if link.source not in by_id or link.target not in by_id:
                raise ValueError(f"link {link.id!r} references an unknown endpoint")
            if by_id[link.source].kind == "load" or by_id[link.target].kind == "source":
                raise ValueError(
                    "directed source-to-load paths cannot enter sources or leave loads"
                )
        used = set().union(*(p.resources for p in self.paths()))
        unused = set(ids) - used
        if unused:
            raise ValueError(
                f"disconnected components/links have no source-to-load route: {sorted(unused)}"
            )

    def paths(self) -> tuple[DistributionPath, ...]:
        """Enumerate simple potential paths, including normally open switch paths.

        Repeated nodes are excluded; a path-count guard rejects intractable input
        instead of silently omitting routes. Switching determines availability later.
        """
        by_id = {x.id: x for x in self.components}
        outgoing: dict[str, list[DistributionLink]] = {x: [] for x in by_id}
        for link in sorted(self.links, key=lambda x: x.id):
            outgoing[link.source].append(link)
        found: list[DistributionPath] = []

        def visit(nodes: tuple[str, ...], edges: tuple[str, ...]) -> None:
            current = nodes[-1]
            if by_id[current].kind == "load":
                deps = tuple(sorted({d for n in nodes for d in by_id[n].failure_dependencies}))
                found.append(DistributionPath(nodes[0], current, nodes, edges, deps))
                if len(found) > self.max_paths:
                    raise ValueError(
                        "potential route count exceeds max_paths; simplify the topology"
                    )
                return
            for edge in outgoing[current]:
                if edge.target not in nodes:
                    visit((*nodes, edge.target), (*edges, edge.id))

        for source in sorted(x.id for x in self.components if x.kind == "source"):
            visit((source,), ())
        return tuple(sorted(found, key=lambda p: (len(p.links), p.source, p.links)))

    def common_components(self, load: str) -> tuple[str, ...]:
        """Single-component cuts common to every potential route to this load.

        This does not claim independence from undisclosed geographic, control or
        protection common causes. Symbolic failure dependencies are included.
        """
        paths = [p for p in self.paths() if p.load == load]
        if not paths:
            raise ValueError(f"unknown load {load!r}")
        common = set(paths[0].resources) | set(paths[0].dependencies)
        for path in paths[1:]:
            common.intersection_update(path.resources | set(path.dependencies))
        return tuple(sorted(common - {load}))


@dataclass
class DistributionAllocation:
    loads: pd.DataFrame
    paths: pd.DataFrame
    resources: pd.DataFrame

    @property
    def served_kw(self) -> float:
        return float(self.loads.served_kw.sum())


def allocate_protected_paths(
    network: DistributionNetwork,
    demands: list[ProtectedDemand],
    *,
    state: DistributionState | None = None,
    capacity_overrides_kw: dict[str, float] | None = None,
) -> DistributionAllocation:
    """Allocate capacity once, maximizing each load in (priority, id) order.

    Subsequent optimization can reroute earlier loads while preserving their
    served power. This avoids a greedy first-path choice stranding usable capacity.
    Remaining routing ties use lexicographic potential-path order. Inputs are
    small screening graphs; the explicit path-count guard bounds solve cost.
    """
    state = state or DistributionState()
    overrides = capacity_overrides_kw or {}
    components = {x.id: x for x in network.components}
    resources: dict[str, DistributionComponent | DistributionLink] = {
        x.id: x for x in network.components
    }
    resources.update({x.id: x for x in network.links})
    known = set(resources) | {d for x in network.components for d in x.failure_dependencies}
    if (state.failed | state.isolated) - known:
        raise ValueError(
            f"unknown failed/isolated identities: {(state.failed | state.isolated) - known}"
        )
    for key, closed in state.switches_closed.items():
        if key not in components or components[key].kind not in SWITCH_KINDS:
            raise ValueError(f"switch state requires a switch/breaker/bypass identity: {key!r}")
        if type(closed) is not bool:
            raise ValueError("switch state must be boolean")
    for key, value in overrides.items():
        if key not in resources:
            raise ValueError(f"unknown capacity override {key!r}")
        finite("capacity override", value)
        rating = resources[key].capacity_kw
        if rating is not None and value > rating + 1e-9:
            raise ValueError(f"capacity override exceeds declared rating of {key!r}")
    if not demands or len({d.id for d in demands}) != len(demands):
        raise ValueError("demands need nonempty unique load identities")
    if any(d.id not in components or components[d.id].kind != "load" for d in demands):
        raise ValueError("demand must reference a load component")
    requests = {d.id: d for d in demands}
    disabled = set(state.failed | state.isolated)
    disabled.update(
        x.id
        for x in network.components
        if x.kind in SWITCH_KINDS and not state.switches_closed.get(x.id, x.normally_closed)
    )
    all_paths = [p for p in network.paths() if p.load in requests]
    blockers = [tuple(sorted((p.resources | set(p.dependencies)) & disabled)) for p in all_paths]
    active = [p for p, block in zip(all_paths, blockers, strict=True) if not block]
    capacities = {
        k: overrides.get(k, v.capacity_kw)
        for k, v in resources.items()
        if k in overrides or v.capacity_kw is not None
    }
    flows = np.zeros(len(active))
    if active:
        a = [[float(k in p.resources) for p in active] for k in capacities]
        b = [float(v) for v in capacities.values() if v is not None]
        for demand in demands:
            a.append([float(p.load == demand.id) for p in active])
            b.append(demand.demand_kw)
        equalities: list[list[float]] = []
        targets: list[float] = []
        objectives = [
            [float(p.load == d.id) for p in active]
            for d in sorted(demands, key=lambda d: (d.priority, d.id))
        ]
        objectives.extend(np.eye(len(active)).tolist())
        for objective in objectives:
            if not any(objective):
                continue
            solution = linprog(
                -np.array(objective),
                A_ub=np.asarray(a),
                b_ub=np.asarray(b),
                A_eq=np.asarray(equalities) if equalities else None,
                b_eq=np.asarray(targets) if targets else None,
                bounds=(0, None),
                method="highs",
            )
            if not solution.success:
                raise RuntimeError(f"distribution allocation failed: {solution.message}")
            flows = np.maximum(0, solution.x)
            equalities.append(objective)
            targets.append(float(np.dot(objective, flows)))
    flow_by_path = {p: float(v) for p, v in zip(active, flows, strict=True)}
    used = {k: sum(v for p, v in flow_by_path.items() if k in p.resources) for k in resources}
    saturated = {k for k, v in capacities.items() if v is not None and used[k] >= v - 1e-8}
    path_rows = []
    for path, block in zip(all_paths, blockers, strict=True):
        path_rows.append(
            {
                "source": path.source,
                "load": path.load,
                "components": path.components,
                "links": path.links,
                "available": not block,
                "blocked_by": block,
                "allocated_kw": flow_by_path.get(path, 0),
                "limiting_components": tuple(sorted(path.resources & saturated)),
            }
        )
    load_rows = []
    for demand in sorted(demands, key=lambda d: (d.priority, d.id)):
        served = sum(v for p, v in flow_by_path.items() if p.load == demand.id)
        load_rows.append(
            {
                "load": demand.id,
                "priority": demand.priority,
                "demand_kw": demand.demand_kw,
                "served_kw": served,
                "unserved_kw": max(0, demand.demand_kw - served),
                "common_components": network.common_components(demand.id),
            }
        )
    return DistributionAllocation(
        pd.DataFrame(load_rows),
        pd.DataFrame(path_rows),
        pd.DataFrame(
            [
                {
                    "component": k,
                    "capacity_kw": capacities.get(k),
                    "used_kw": used[k],
                    "limiting": k in saturated,
                    "disabled": k in disabled,
                }
                for k in sorted(resources)
            ]
        ),
    )


def network_from_power_feeds(
    feeds: list[PowerFeed], racks: list[CriticalRack]
) -> DistributionNetwork:
    """Adapt existing feed capacities without changing their time-domain behavior.

    Feed dependency names remain shared failure labels. Transfer/hold-up timing is
    deliberately not evaluated here; use a sequence replay for interruption claims.
    """
    if len({f.id for f in feeds}) != len(feeds):
        raise ValueError("feed identities must be unique")
    nodes: list[DistributionComponent] = []
    links: list[DistributionLink] = []
    for feed in feeds:
        nodes.append(DistributionComponent(feed.id, "bus", failure_dependencies=feed.dependencies))
        for name, capacity in feed.modules_kw.items():
            nodes.append(DistributionComponent(name, "source", capacity))
            links.append(DistributionLink(f"{name}->{feed.id}", name, feed.id))
    for rack in racks:
        nodes.append(DistributionComponent(rack.id, "load"))
        for name in rack.feeds:
            links.append(DistributionLink(f"{name}->{rack.id}", name, rack.id))
    return DistributionNetwork(tuple(nodes), tuple(links))
