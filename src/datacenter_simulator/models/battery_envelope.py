"""Evidence-qualified battery capability, health and commercial-limit inputs."""

from dataclasses import dataclass
from math import isfinite

import numpy as np
from scipy.interpolate import RegularGridInterpolator

from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.devices import finite, fraction
from datacenter_simulator.models.performance import Provenance


@dataclass(frozen=True)
class BatteryLimits:
    """Absolute ratings, already including the queried temperature and health.

    Power and efficiency are at the common external battery bus. Capacity is
    stored DC energy. Auxiliary demand is additional bus-side consumption.
    SOC bounds are applied to this capacity once; no further EOL factor applies.
    """

    capacity_kwh: float
    charge_kw: float
    discharge_kw: float
    charge_efficiency: float
    discharge_efficiency: float
    auxiliary_kw: float = 0

    def __post_init__(self) -> None:
        finite("capacity_kwh", self.capacity_kwh, strict=True)
        for key in ("charge_kw", "discharge_kw", "auxiliary_kw"):
            finite(key, getattr(self, key))
        for key in ("charge_efficiency", "discharge_efficiency"):
            fraction(key, getattr(self, key), positive=True)

    def battery(self, minimum_soc: float, maximum_soc: float, initial_soc: float) -> Battery:
        """Adapt a supported point to the existing constant-rating dispatch API."""
        return Battery(
            self.capacity_kwh,
            self.charge_kw,
            self.discharge_kw,
            self.charge_efficiency,
            self.discharge_efficiency,
            minimum_soc,
            maximum_soc,
            initial_soc,
        )


@dataclass(frozen=True)
class BatteryEnvelope:
    """Bilinear absolute-rating map indexed [temperature][state of health].

    All points include temperature and health derating already. This model
    does not multiply capacity by SOH again. The declared domain and evidence
    must apply to the requested duty; interpolation does not validate pulse
    behaviour outside the evidence's stated minimum averaging interval.
    """

    temperatures_c: tuple[float, ...]
    state_of_health: tuple[float, ...]
    points: tuple[tuple[BatteryLimits, ...], ...]
    provenance: Provenance
    applicability: str
    minimum_valid_interval_s: float
    minimum_soc: float = 0.1
    maximum_soc: float = 0.95
    ratings_basis: str = "absolute_including_temperature_and_health"

    def __post_init__(self) -> None:
        if not self.applicability.strip():
            raise ValueError("product/chemistry and duty applicability are required")
        if self.ratings_basis != "absolute_including_temperature_and_health":
            raise ValueError("ratings must include temperature and health derating exactly once")
        for name, axis in (
            ("temperature", self.temperatures_c),
            ("state_of_health", self.state_of_health),
        ):
            values = np.asarray(axis, dtype=float)
            if len(values) < 2 or not np.isfinite(values).all() or np.any(np.diff(values) <= 0):
                raise ValueError(f"{name} requires at least two finite increasing points")
        if not 0 < min(self.state_of_health) < max(self.state_of_health) <= 1:
            raise ValueError("health axis must lie in (0, 1]")
        if len(self.points) != len(self.temperatures_c) or any(
            len(row) != len(self.state_of_health) for row in self.points
        ):
            raise ValueError("capability map shape must match temperature and health axes")
        if not all(isinstance(point, BatteryLimits) for row in self.points for point in row):
            raise ValueError("map points must be BatteryLimits")
        finite("minimum_valid_interval_s", self.minimum_valid_interval_s, strict=True)
        fraction("minimum_soc", self.minimum_soc)
        fraction("maximum_soc", self.maximum_soc)
        if self.minimum_soc >= self.maximum_soc:
            raise ValueError("SOC bounds must have positive width")

    def lookup(
        self, temperature_c: float, state_of_health: float, *, dt_hours: float
    ) -> BatteryLimits:
        finite("dt_hours", dt_hours, strict=True)
        if dt_hours * 3600 + 1e-12 < self.minimum_valid_interval_s:
            raise ValueError(
                "requested interval is outside the evidence's supported duty resolution"
            )
        coordinates = (temperature_c, state_of_health)
        for name, value, axis in zip(
            ("temperature", "state_of_health"),
            coordinates,
            (self.temperatures_c, self.state_of_health),
            strict=True,
        ):
            if not isfinite(value) or not axis[0] <= value <= axis[-1]:
                raise ValueError(
                    f"{name} is outside the supplied battery map; extrapolation forbidden"
                )
        fields = tuple(BatteryLimits.__dataclass_fields__)
        values = np.asarray(
            [[[getattr(point, field) for field in fields] for point in row] for row in self.points]
        )
        interpolator = RegularGridInterpolator(
            (self.temperatures_c, self.state_of_health), values, bounds_error=True
        )
        return BatteryLimits(*map(float, interpolator([coordinates])[0]))


@dataclass(frozen=True)
class BatteryState:
    """One physical asset's inventory and counters, independent of financing."""

    asset_id: str
    energy_kwh: float
    state_of_health: float = 1
    calendar_hours: float = 0
    charge_bus_kwh: float = 0
    discharge_bus_kwh: float = 0
    peak_charge_kw: float = 0
    peak_discharge_kw: float = 0
    requested_outside_envelope_hours: float = 0
    outside_warranty_temperature_hours: float = 0

    def __post_init__(self) -> None:
        if not self.asset_id.strip():
            raise ValueError("asset_id is required")
        fraction("state_of_health", self.state_of_health, positive=True)
        for name in self.__dataclass_fields__:
            if name not in {"asset_id", "state_of_health"}:
                finite(name, getattr(self, name))


@dataclass(frozen=True)
class LinearBatteryAgeing:
    """Explicit sensitivity, not a universal electrochemical lifetime model.

    Losses are absolute SOH fractions per 8,760 calendar hours and per declared
    reference AC discharge kWh. Calibration and applicability remain supplied.
    Never combine this evolution with an externally supplied health trajectory.
    """

    calendar_loss_per_year: float
    discharge_loss_per_reference_cycle: float
    reference_discharge_kwh: float
    provenance: Provenance

    def __post_init__(self) -> None:
        fraction("calendar_loss_per_year", self.calendar_loss_per_year)
        fraction("discharge_loss_per_reference_cycle", self.discharge_loss_per_reference_cycle)
        finite("reference_discharge_kwh", self.reference_discharge_kwh, strict=True)


@dataclass(frozen=True)
class BatteryWarranty:
    """Supplied limits only; missing terms are explicitly not assessed.

    Throughput is discharged energy at the declared external battery bus.
    The result is a term screen, not manufacturer warranty adjudication.
    """

    source: str = ""
    maximum_calendar_years: float | None = None
    maximum_discharge_bus_kwh: float | None = None
    maximum_charge_kw: float | None = None
    maximum_discharge_kw: float | None = None
    temperature_range_c: tuple[float, float] | None = None

    def __post_init__(self) -> None:
        specified = False
        for name in (
            "maximum_calendar_years",
            "maximum_discharge_bus_kwh",
            "maximum_charge_kw",
            "maximum_discharge_kw",
        ):
            value = getattr(self, name)
            if value is not None:
                specified = True
                finite(name, value)
        if self.temperature_range_c is not None:
            specified = True
            low, high = self.temperature_range_c
            if not isfinite(low) or not isfinite(high) or low >= high:
                raise ValueError("warranty temperature range must be finite and increasing")
        if specified and not self.source.strip():
            raise ValueError("supplied warranty terms require their source")


@dataclass(frozen=True)
class BatteryReplacement:
    """Declared asset replacement, with explicit external commissioning charge.

    The event occupies its replay interval: the retired asset serves no load.
    Capital cost is a single-currency event for a caller's lifecycle ledger;
    no NPV or second lifecycle accounting engine is introduced here.
    """

    event_id: str
    asset_id: str
    step: int
    capital_cost: float
    commissioning_bus_kwh: float = 0
    initial_health: float = 1

    def __post_init__(self) -> None:
        if not self.event_id.strip() or not self.asset_id.strip():
            raise ValueError("replacement event and asset identifiers are required")
        if type(self.step) is not int or self.step < 0:
            raise ValueError("replacement step must be a nonnegative integer")
        finite("capital_cost", self.capital_cost)
        finite("commissioning_bus_kwh", self.commissioning_bus_kwh)
        fraction("initial_health", self.initial_health, positive=True)
