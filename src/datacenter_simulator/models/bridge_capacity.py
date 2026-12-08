"""Explicit assumptions for small-site inference capacity before a later campus.

Power is MW, time is integer months from a common decision date, and money is
constant USD. Inputs are scenario assumptions, not vendor offers or workload
benchmarks. A workload replica is an independently deployable inference unit.
"""

from dataclasses import dataclass
from math import floor, isfinite


def _number(name: str, value: float, minimum: float | None = 0) -> None:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a finite number")
    try:
        valid = isfinite(value) and (minimum is None or value >= minimum)
    except TypeError:
        valid = False
    if not valid:
        suffix = "" if minimum is None else f" >= {minimum}"
        raise ValueError(f"{name} must be a finite number{suffix}")


def _month(name: str, value: int, *, positive: bool = False) -> None:
    if type(value) is not int or value < int(positive):
        requirement = "positive" if positive else "nonnegative"
        raise ValueError(f"{name} must be a {requirement} integer")


def _name(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a nonempty string")


def whole_replica_capacity(capacity_mw: float, replica_it_mw: float) -> float:
    """Round a capacity down to complete replicas, allowing only roundoff at ties."""
    ratio = capacity_mw / replica_it_mw
    return floor(ratio + 1e-12) * replica_it_mw


@dataclass(frozen=True)
class BridgeSite:
    """A committed existing-site lease, with independent technical readiness gates.

    ``facility_power_mw`` is the import rating, including cooling and electrical
    overhead represented by PUE. Cooling/rack ratings are IT-side MW. Rent and
    network charges are fixed monthly amounts, independent of dispatched load.
    Retrofit is paid at the decision date even if the site fails a workload gate.
    All entered sites in a strategy are commitments, not free site options.
    ``gpu_ready_month`` is site deployment readiness, not a global chip supply
    date. The shared hardware pool is assumed available at campus readiness.
    """

    name: str
    facility_power_mw: float
    pue: float
    cooling_it_mw: float
    rack_it_mw: float
    power_ready_month: int = 0
    retrofit_ready_month: int = 0
    network_ready_month: int = 0
    gpu_ready_month: int = 0
    permits_ready_month: int = 0
    lease_start_month: int = 0
    minimum_lease_months: int = 0
    monthly_lease_usd: float = 0
    retrofit_usd: float = 0
    energy_usd_per_kwh: float = 0
    latency_ms: float = 0
    region_eligible: bool = True
    monthly_network_usd: float = 0

    def __post_init__(self) -> None:
        _name("site name", self.name)
        for name in (
            "facility_power_mw",
            "cooling_it_mw",
            "rack_it_mw",
            "monthly_lease_usd",
            "monthly_network_usd",
            "retrofit_usd",
            "energy_usd_per_kwh",
            "latency_ms",
        ):
            _number(name, getattr(self, name))
        _number("pue", self.pue, 1)
        for name in (
            "power_ready_month",
            "retrofit_ready_month",
            "network_ready_month",
            "gpu_ready_month",
            "permits_ready_month",
            "lease_start_month",
            "minimum_lease_months",
        ):
            _month(name, getattr(self, name))
        if type(self.region_eligible) is not bool:
            raise ValueError("region_eligible must be a boolean")

    @property
    def ready_month(self) -> int:
        """First possible service month, including possession under the lease."""
        return max(
            self.power_ready_month,
            self.retrofit_ready_month,
            self.network_ready_month,
            self.gpu_ready_month,
            self.permits_ready_month,
            self.lease_start_month,
        )

    @property
    def physical_it_mw(self) -> float:
        """IT capacity before replica rounding and workload eligibility checks."""
        return min(self.facility_power_mw / self.pue, self.cooling_it_mw, self.rack_it_mw)


@dataclass(frozen=True)
class CampusTranche:
    """The same contracted IT slice in every strategy, not an entire GW campus.

    Its IT capacity is an assumed usable allocation, with adequate power/cooling
    and workload eligibility. Rent begins at readiness even during migration.
    ``upfront_usd`` is paid at time zero in every strategy. No campus minimum
    contract beyond the common horizon is assumed; any such common liability
    is excluded equally from the incremental comparison.
    """

    it_capacity_mw: float
    pue: float
    ready_month: int
    monthly_lease_usd: float = 0
    energy_usd_per_kwh: float = 0
    upfront_usd: float = 0

    def __post_init__(self) -> None:
        for name in (
            "it_capacity_mw",
            "monthly_lease_usd",
            "energy_usd_per_kwh",
            "upfront_usd",
        ):
            _number(name, getattr(self, name))
        _number("pue", self.pue, 1)
        _month("ready_month", self.ready_month)


@dataclass(frozen=True)
class BridgeEconomics:
    """A fixed demand, hardware pool and common discounted planning horizon.

    Contribution is a user-supplied service cash-value proxy AFTER service-linked
    compute/software/staffing costs but BEFORE facility electricity, leases,
    connectivity, retrofit and migration. Fixed compute capital is assumed
    identical across strategies and cancels; differing procurement timing,
    replacement and idle commitments need a separate model. This is not GPU rental
    revenue or full-project NPV. Demand is useful IT service at full replica power;
    no tokens/s or hardware throughput are inferred. Only whole replicas are
    allocated: fractional demand or hardware remainders remain unused/unserved.
    Months have an explicit fixed number of hours; there is no calendar model.
    """

    horizon_months: int
    demand_it_mw: float
    hardware_it_mw: float
    contribution_usd_per_it_kwh: float
    annual_discount_rate: float
    max_latency_ms: float
    replica_it_mw: float = 1
    hours_per_month: float = 730
    migration_downtime_months: int = 1
    migration_usd_per_it_kw: float = 0

    def __post_init__(self) -> None:
        _month("horizon_months", self.horizon_months, positive=True)
        _month("migration_downtime_months", self.migration_downtime_months)
        for name in (
            "demand_it_mw",
            "hardware_it_mw",
            "annual_discount_rate",
            "max_latency_ms",
            "migration_usd_per_it_kw",
        ):
            _number(name, getattr(self, name))
        _number("contribution_usd_per_it_kwh", self.contribution_usd_per_it_kwh, None)
        for name in ("replica_it_mw", "hours_per_month"):
            _number(name, getattr(self, name))
            if getattr(self, name) == 0:
                raise ValueError(f"{name} must be positive")


@dataclass(frozen=True)
class BridgeStrategy:
    """Committed sites in priority order when competing for undeployed hardware.

    Hardware remains at its first bridge site until campus migration. A site
    becoming ready later cannot displace an already operating deployment.
    """

    name: str
    site_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _name("strategy name", self.name)
        if not isinstance(self.site_names, tuple):
            raise ValueError("site_names must be a tuple")
        for name in self.site_names:
            _name("strategy site name", name)
        if len(set(self.site_names)) != len(self.site_names):
            raise ValueError("a strategy cannot contain duplicate sites")


@dataclass(frozen=True)
class BridgeStudyInputs:
    """Shared scenario with an explicit empty-site ``wait_for_campus`` baseline."""

    economics: BridgeEconomics
    campus: CampusTranche
    sites: tuple[BridgeSite, ...]
    strategies: tuple[BridgeStrategy, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.economics, BridgeEconomics):
            raise ValueError("economics must be BridgeEconomics")
        if not isinstance(self.campus, CampusTranche):
            raise ValueError("campus must be CampusTranche")
        if not isinstance(self.sites, tuple) or not all(
            isinstance(site, BridgeSite) for site in self.sites
        ):
            raise ValueError("sites must be a tuple of BridgeSite instances")
        if not isinstance(self.strategies, tuple) or not all(
            isinstance(strategy, BridgeStrategy) for strategy in self.strategies
        ):
            raise ValueError("strategies must be a tuple of BridgeStrategy instances")
        site_names = {site.name for site in self.sites}
        if len(site_names) != len(self.sites):
            raise ValueError("site names must be unique")
        strategy_names = {strategy.name for strategy in self.strategies}
        if len(strategy_names) != len(self.strategies):
            raise ValueError("strategy names must be unique")
        if "wait_for_campus" not in strategy_names:
            raise ValueError("an empty-site wait_for_campus baseline is required")
        for strategy in self.strategies:
            if set(strategy.site_names) - site_names:
                raise ValueError(f"strategy {strategy.name!r} contains unknown sites")
            if strategy.name == "wait_for_campus" and strategy.site_names:
                raise ValueError("wait_for_campus must have no bridge sites")
