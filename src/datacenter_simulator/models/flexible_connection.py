"""Explicit connection contracts, equivalent-work choices and asset reservations."""

from dataclasses import dataclass

from datacenter_simulator.models.devices import finite
from datacenter_simulator.models.performance import Provenance


def _slot(name: str, value: int) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer slot")


@dataclass(frozen=True)
class ConnectionEvent:
    id: str
    start_slot: int
    end_slot: int
    import_limit_kw: float
    requested_reduction_kw: float
    announced_slot: int = 0
    response_deadline_slot: int | None = None
    recovery_end_slot: int | None = None
    recovery_import_limit_kw: float | None = None

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise ValueError("connection event id is required")
        for key in ("start_slot", "end_slot", "announced_slot"):
            _slot(key, getattr(self, key))
        if self.end_slot <= self.start_slot:
            raise ValueError("event window must have positive duration")
        for key in ("import_limit_kw", "requested_reduction_kw"):
            finite(key, getattr(self, key))
        if self.response_deadline_slot is not None:
            _slot("response_deadline_slot", self.response_deadline_slot)
            if self.response_deadline_slot > self.start_slot:
                raise ValueError("response must be due by the constrained interval start")
        if (self.recovery_end_slot is None) != (self.recovery_import_limit_kw is None):
            raise ValueError("recovery end and import limit must be supplied together")
        if self.recovery_end_slot is not None:
            _slot("recovery_end_slot", self.recovery_end_slot)
            if self.recovery_end_slot <= self.end_slot:
                raise ValueError("recovery must follow the constrained interval")
            assert self.recovery_import_limit_kw is not None
            finite("recovery_import_limit_kw", self.recovery_import_limit_kw)


@dataclass(frozen=True)
class FlexibleConnection:
    """Evidence-qualified assumed terms; no market eligibility is inferred.

    The offline planner only accepts events announced at its decision boundary.
    Later announcements require a new replay/decision; future private events
    cannot be used for cost-free anticipatory charging or workload decisions.
    """

    firm_import_kw: float
    events: tuple[ConnectionEvent, ...]
    provenance: Provenance
    minimum_notice_hours: float = 0
    response_hours: float = 0
    maximum_event_hours: float = 24
    maximum_total_event_hours: float = 8760
    maximum_events: int = 365
    allow_overlapping_events: bool = False
    activation_payment_per_kwh: float = 0
    delivery_shortfall_cost_per_kwh: float = 0

    def __post_init__(self) -> None:
        for key in (
            "firm_import_kw",
            "minimum_notice_hours",
            "response_hours",
            "maximum_event_hours",
            "maximum_total_event_hours",
            "activation_payment_per_kwh",
            "delivery_shortfall_cost_per_kwh",
        ):
            finite(key, getattr(self, key))
        _slot("maximum_events", self.maximum_events)
        if type(self.allow_overlapping_events) is not bool:
            raise ValueError("overlap permission must be explicit")
        if len({event.id for event in self.events}) != len(self.events):
            raise ValueError("connection event IDs must be unique")
        if any(event.import_limit_kw > self.firm_import_kw for event in self.events):
            raise ValueError("event import limits cannot expand the firm connection")


@dataclass(frozen=True)
class WorkMode:
    """Measured or declared processing rate for the same required quality."""

    name: str
    useful_units_per_hour: float
    incremental_it_kw: float
    quality_id: str
    provenance: Provenance

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.quality_id.strip():
            raise ValueError("work mode needs a name and explicit quality equivalence id")
        finite("useful_units_per_hour", self.useful_units_per_hour, strict=True)
        finite("incremental_it_kw", self.incremental_it_kw)


@dataclass(frozen=True)
class FlexibleJob:
    """Nonpreemptive equivalent-work choices using existing DemandOption scheduling.

    The first mode and earliest available start define the declared baseline.
    Inflexible jobs retain that baseline option. A slower mode changes elapsed
    time and power, not required useful work or quality. No arbitrary shedding
    is called completed or deferred work.
    """

    id: str
    resource: str
    useful_units: float
    release_slot: int
    deadline_slot: int
    modes: tuple[WorkMode, ...]
    flexible: bool = True

    def __post_init__(self) -> None:
        if not self.id.strip() or not self.resource.strip() or not self.modes:
            raise ValueError("job needs id, resource and at least one mode")
        finite("useful_units", self.useful_units, strict=True)
        _slot("release_slot", self.release_slot)
        _slot("deadline_slot", self.deadline_slot)
        if self.deadline_slot <= self.release_slot:
            raise ValueError("job deadline must follow release")
        if len({mode.name for mode in self.modes}) != len(self.modes):
            raise ValueError("mode names must be unique within a job")
        if len({mode.quality_id for mode in self.modes}) != 1:
            raise ValueError("all choices for a job must preserve the same quality")
        if type(self.flexible) is not bool:
            raise ValueError("job flexibility must be explicit")


@dataclass(frozen=True)
class BatteryCommitment:
    """Time-windowed power and usable-energy obligations at one battery bus.

    Positive charge/discharge reservations protect both directions without
    assuming their requests cancel. Empty exclusive_group means simultaneous;
    members of a named group are contractually mutually exclusive contingencies.
    The reserve covers a constant activation at the declared power for the
    activation duration; a larger energy volume may be specified explicitly.
    """

    id: str
    asset_id: str
    service: str
    start_slot: int
    end_slot: int
    discharge_kw: float
    charge_kw: float
    discharge_bus_kwh: float
    charge_bus_kwh: float
    activation_hours: float
    provenance: Provenance
    priority: int = 0
    exclusive_group: str = ""
    reactive_kvar: float = 0

    def __post_init__(self) -> None:
        if not all(value.strip() for value in (self.id, self.asset_id, self.service)):
            raise ValueError("commitment id, asset and service are required")
        for key in ("start_slot", "end_slot", "priority"):
            _slot(key, getattr(self, key))
        if self.end_slot <= self.start_slot:
            raise ValueError("commitment window must have positive duration")
        for key in (
            "discharge_kw",
            "charge_kw",
            "discharge_bus_kwh",
            "charge_bus_kwh",
            "activation_hours",
            "reactive_kvar",
        ):
            finite(key, getattr(self, key))
        if max(self.discharge_kw, self.charge_kw, self.reactive_kvar) == 0:
            raise ValueError("commitment must reserve nonzero power")
        if self.activation_hours == 0 and max(self.discharge_kw, self.charge_kw) > 0:
            raise ValueError("active-power commitments require a positive activation duration")
        if (
            self.discharge_bus_kwh + 1e-9 < self.discharge_kw * self.activation_hours
            or self.charge_bus_kwh + 1e-9 < self.charge_kw * self.activation_hours
        ):
            raise ValueError("usable energy must cover the declared constant-power activation")
