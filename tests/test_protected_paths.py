"""Independent path enumeration and capacity arithmetic for operational topology."""

import pytest

from datacenter_simulator.methods.protected_paths import (
    DistributionComponent as C,
)
from datacenter_simulator.methods.protected_paths import (
    DistributionLink as L,
)
from datacenter_simulator.methods.protected_paths import (
    DistributionNetwork,
    DistributionState,
    ProtectedDemand,
    allocate_protected_paths,
    network_from_power_feeds,
)
from datacenter_simulator.methods.resilience import CriticalRack, PowerFeed, simulate_contingencies


def network(nodes, pairs):
    return DistributionNetwork(tuple(nodes), tuple(L(f"{a}-{b}", a, b) for a, b in pairs))


def test_shared_spare_is_allocated_once_and_priority_is_deterministic():
    net = network(
        [C("spare", "source", 60), C("a", "load"), C("b", "load")], [("spare", "a"), ("spare", "b")]
    )
    for load in ("a", "b"):
        assert allocate_protected_paths(net, [ProtectedDemand(load, 40)]).served_kw == 40
    result = allocate_protected_paths(net, [ProtectedDemand("b", 40), ProtectedDemand("a", 40)])
    assert result.loads.served_kw.tolist() == pytest.approx([40, 20])
    assert result.resources.set_index("component").loc["spare", "used_kw"] == 60
    assert all("spare" in x for x in result.paths.limiting_components)


def test_reroutes_prior_load_to_avoid_stranding_capacity():
    # a can use either source, b only x. A greedy x->a choice would strand b.
    net = network(
        [C("x", "source", 40), C("y", "source", 40), C("a", "load"), C("b", "load")],
        [("x", "a"), ("x", "b"), ("y", "a")],
    )
    result = allocate_protected_paths(net, [ProtectedDemand("a", 40), ProtectedDemand("b", 40)])
    assert result.loads.served_kw.tolist() == [40, 40]
    assert result.paths.query("source == 'x' and load == 'a'").allocated_kw.iloc[0] == 0


def test_common_bus_defeats_redundant_sources_but_independent_paths_survive():
    shared = network(
        [C("a", "source", 40), C("b", "source", 40), C("bus", "bus"), C("it", "load")],
        [("a", "bus"), ("b", "bus"), ("bus", "it")],
    )
    paths = shared.paths()
    assert {p.components for p in paths} == {("a", "bus", "it"), ("b", "bus", "it")}
    assert set(shared.common_components("it")) == {"bus", "bus-it"}
    result = allocate_protected_paths(
        shared, [ProtectedDemand("it", 40)], state=DistributionState(failed=frozenset({"bus"}))
    )
    assert result.served_kw == 0
    independent = network(
        [C("a", "source", 40), C("b", "source", 40), C("it", "load")], [("a", "it"), ("b", "it")]
    )
    assert independent.common_components("it") == ()
    assert (
        allocate_protected_paths(
            independent,
            [ProtectedDemand("it", 40)],
            state=DistributionState(failed=frozenset({"a"})),
        ).served_kw
        == 40
    )


def test_isolation_removes_bypass_routes_and_open_switches_need_explicit_closure():
    net = network(
        [
            C("grid", "source", 100),
            C("ups", "converter", 50),
            C("bypass", "bypass", normally_closed=False),
            C("bus", "bus"),
            C("it", "load"),
        ],
        [("grid", "ups"), ("ups", "bus"), ("grid", "bypass"), ("bypass", "bus"), ("bus", "it")],
    )
    demand = [ProtectedDemand("it", 60)]
    assert allocate_protected_paths(net, demand).served_kw == 50
    closed = DistributionState(switches_closed={"bypass": True})
    assert allocate_protected_paths(net, demand, state=closed).served_kw == 60
    isolated = DistributionState(isolated=frozenset({"bus"}), switches_closed={"bypass": True})
    result = allocate_protected_paths(net, demand, state=isolated)
    assert result.served_kw == 0
    assert all(x == ("bus",) for x in result.paths.blocked_by)


def test_links_and_converter_share_capacity_and_derating_adapter():
    net = DistributionNetwork(
        (C("grid", "source", 100), C("conv", "converter", 70), C("a", "load"), C("b", "load")),
        (
            L("input", "grid", "conv", 60),
            L("out-a", "conv", "a"),
            L("out-b", "conv", "b"),
        ),
    )
    result = allocate_protected_paths(
        net,
        [ProtectedDemand("a", 40), ProtectedDemand("b", 40)],
        capacity_overrides_kw={"conv": 50},
    )
    assert result.loads.served_kw.tolist() == [40, 10]
    with pytest.raises(ValueError, match="exceeds"):
        allocate_protected_paths(
            net, [ProtectedDemand("a", 1)], capacity_overrides_kw={"grid": 101}
        )


def test_existing_feed_cases_and_shared_failure_labels():
    feeds = [PowerFeed("A", {"a1": 30, "a2": 30}, ("room",)), PowerFeed("B", {"b": 60}, ("room",))]
    racks = [CriticalRack("it", 40, ("A", "B"))]
    net = network_from_power_feeds(feeds, racks)
    base = simulate_contingencies(feeds, racks, [], [], duration_s=1)
    assert (
        allocate_protected_paths(net, [ProtectedDemand("it", 40)]).served_kw
        == base.timeline.served_kw.iloc[0]
    )
    assert "room" in net.common_components("it")
    assert (
        allocate_protected_paths(
            net, [ProtectedDemand("it", 40)], state=DistributionState(failed=frozenset({"room"}))
        ).served_kw
        == 0
    )


def test_rejects_unknown_disconnected_and_ambiguous_graphs():
    with pytest.raises(ValueError, match="unique"):
        network([C("x", "source", 1), C("x", "load")], [])
    with pytest.raises(ValueError, match="disconnected"):
        network([C("x", "source", 1), C("a", "load"), C("stranded", "bus")], [("x", "a")])
    with pytest.raises(ValueError, match="unknown endpoint"):
        network([C("x", "source", 1), C("a", "load")], [("x", "typo")])
    with pytest.raises(ValueError, match="parallel"):
        DistributionNetwork(
            (C("x", "source", 1), C("a", "load")), (L("one", "x", "a"), L("two", "x", "a"))
        )
    net = network([C("x", "source", 1), C("a", "load")], [("x", "a")])
    with pytest.raises(ValueError, match="unknown failed"):
        allocate_protected_paths(
            net, [ProtectedDemand("a", 1)], state=DistributionState(failed=frozenset({"typo"}))
        )
    with pytest.raises(ValueError, match="switch state"):
        allocate_protected_paths(
            net, [ProtectedDemand("a", 1)], state=DistributionState(switches_closed={"x": False})
        )
