"""Evidence-aware country and parcel screening contracts for data-center siting.

Every geometry crossing the public API is GeoJSON longitude/latitude (CRS84).
Published demand access, cadastral land and independently mapped hazards are
different evidence layers. Unknown, incomplete and stale evidence never become
an affirmative permission or a zero-valued physical measurement.
"""

from dataclasses import asdict, dataclass, field
from datetime import date
from math import isfinite
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class SitingRequirements:
    """Editable engineering and screening policy; defaults are assumptions.

    ``design_pue`` is a peak planning multiplier, not historical annual PUE.
    Published access capacity is compared with the total facility import plus
    the separate planning margin. Neither quantity grants a connection right.
    Distances are straight-line geometry distances, not engineered cable routes.
    """

    country_code: str = "ES"
    as_of: str = "2026-12-04"
    grid_demand_category: str = "cep_cad2"
    it_load_mw: float = 100
    design_pue: float = 1.3
    power_margin_fraction: float = 0.1
    minimum_plot_area_m2: float = 100_000
    minimum_buildable_area_m2: float = 60_000
    setback_m: float = 10
    max_grid_distance_km: float = 5
    max_fiber_distance_km: float = 1
    minimum_independent_fiber_routes: int = 2
    maximum_slope_deg: float = 5
    required_building_height_m: float = 14
    water_requirement_m3_day: float = 100
    max_grid_age_days: int = 62
    max_price_age_days: int = 365
    max_evidence_age_days: int = 365
    generation_radius_km: float = 50
    datacenter_radius_km: float = 50
    weather_radius_km: float = 25
    land_price_reference_eur_m2: float = 100
    climate_hot_threshold_c: float = 35
    assumed_cable_cost_eur_km: float = 1_000_000
    grid_distance_weight: float = 0.30
    buildable_area_weight: float = 0.30
    land_price_weight: float = 0.20
    climate_weight: float = 0.20

    def __post_init__(self) -> None:
        if self.country_code != "ES":
            raise ValueError("this country profile currently supports ES")
        if self.grid_demand_category not in {"cep_cad1", "cep_cad2", "non_cep"}:
            raise ValueError("unsupported grid_demand_category")
        try:
            date.fromisoformat(self.as_of)
        except (ValueError, TypeError) as exc:
            raise ValueError("as_of must be an ISO calendar date") from exc
        integers = (
            "minimum_independent_fiber_routes",
            "max_grid_age_days",
            "max_price_age_days",
            "max_evidence_age_days",
        )
        for name in integers:
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        for name, value in asdict(self).items():
            if isinstance(value, str) or name in integers:
                continue
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not isfinite(value)
            ):
                raise ValueError(f"{name} must be finite")
            if name != "climate_hot_threshold_c" and value < 0:
                raise ValueError(f"{name} must be nonnegative")
        for name in (
            "it_load_mw",
            "minimum_plot_area_m2",
            "minimum_buildable_area_m2",
            "max_grid_distance_km",
            "generation_radius_km",
            "datacenter_radius_km",
            "weather_radius_km",
            "land_price_reference_eur_m2",
        ):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if not isfinite(self.required_import_mw):
            raise ValueError("required facility import must remain finite")
        if self.design_pue < 1:
            raise ValueError("design_pue must be at least one")
        if self.maximum_slope_deg >= 90:
            raise ValueError("maximum_slope_deg must be less than 90")
        if self.minimum_buildable_area_m2 > self.minimum_plot_area_m2:
            raise ValueError("minimum buildable area cannot exceed minimum plot area")
        if abs(sum(self.weights.values()) - 1) > 1e-9:
            raise ValueError("ranking weights must sum to one")

    @property
    def required_import_mw(self) -> float:
        return self.it_load_mw * self.design_pue * (1 + self.power_margin_fraction)

    @property
    def weights(self) -> dict[str, float]:
        return {
            "grid_distance": self.grid_distance_weight,
            "buildable_area": self.buildable_area_weight,
            "land_price": self.land_price_weight,
            "climate": self.climate_weight,
        }


@dataclass
class SitingDataset:
    """A locally held data bundle; upstream private inventories remain local.

    Layers use FeatureCollection objects with ``source_id`` and
    ``coverage_status``. A completed HTTP query is not proof of complete hazard
    surveying. Only explicit ``flood_coverage`` polygons establish assessed
    geography for a negative flood-intersection result.

    Parcel review fields need their corresponding ``*_source`` and ``*_as_of``
    attributes to count as evidence. Ordinary cadastral use codes do not satisfy
    the zoning gate. Optional source failures are retained in ``sources``.
    """

    grid: pd.DataFrame
    layers: dict[str, dict[str, Any]]
    projects: pd.DataFrame = field(default_factory=pd.DataFrame)
    weather: dict[str, pd.DataFrame] = field(default_factory=dict)
    weather_locations: list[dict[str, Any]] = field(default_factory=list)
    imagery: dict[str, Any] = field(
        default_factory=lambda: {"type": "FeatureCollection", "features": []}
    )
    sources: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    coverage: pd.DataFrame = field(default_factory=pd.DataFrame)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class SitingStudy:
    """Rank intervals, per-criterion evidence and auditable spatial associations."""

    requirements: SitingRequirements
    candidates: pd.DataFrame
    gates: pd.DataFrame
    grid_screen: pd.DataFrame
    nearby_projects: pd.DataFrame
    climate: pd.DataFrame
    cooling: pd.DataFrame
    imagery_links: pd.DataFrame
    sources: list[dict[str, Any]]
    warnings: list[str]
    parcel_features: dict[str, Any]
