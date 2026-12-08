"""Validated inputs for site-specific power access and incremental economics."""

from dataclasses import dataclass

from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.devices import finite


def _month(name: str, value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer month")


@dataclass(frozen=True)
class PowerSite:
    """One proposed site and connection plan, in a single user-selected currency.

    Readiness at month k means the first full operating month is k + 1. The
    upgraded import limit likewise applies after ``upgrade_month``. All site,
    connection, upgrade and storage capital costs are paid at month zero;
    ``site_capex`` includes upgrade capital and ``annual_site_opex`` includes
    any battery O&M. Common data-centre and compute capital is outside this
    incremental comparison. Import ratings are at the facility AC bus.
    """

    name: str
    connection_ready_month: int
    construction_ready_month: int
    grid_import_limit_kw: float
    pue: float
    electricity_per_kwh: float
    site_capex: float
    annual_site_opex: float = 0
    fibre_ready_month: int = 0
    battery: Battery | None = None
    battery_capex: float = 0
    upgrade_month: int | None = None
    upgraded_import_limit_kw: float | None = None

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("a nonempty site name is required")
        for name in ("connection_ready_month", "construction_ready_month", "fibre_ready_month"):
            _month(name, getattr(self, name))
        finite("pue", self.pue, 1)
        for name in (
            "grid_import_limit_kw",
            "electricity_per_kwh",
            "site_capex",
            "annual_site_opex",
            "battery_capex",
        ):
            finite(name, getattr(self, name))
        if self.battery is None and self.battery_capex:
            raise ValueError("battery_capex requires a battery")
        if (self.upgrade_month is None) != (self.upgraded_import_limit_kw is None):
            raise ValueError("upgrade_month and upgraded_import_limit_kw must be supplied together")
        if self.upgrade_month is not None:
            _month("upgrade_month", self.upgrade_month)
            if self.upgrade_month < self.connection_ready_month:
                raise ValueError("the upgrade cannot precede the initial connection")
        if self.upgraded_import_limit_kw is not None:
            finite(
                "upgraded_import_limit_kw", self.upgraded_import_limit_kw, self.grid_import_limit_kw
            )

    @property
    def ready_month(self) -> int:
        return max(
            self.connection_ready_month, self.construction_ready_month, self.fibre_ready_month
        )


@dataclass(frozen=True)
class SitingEconomics:
    """Constant-money contribution before electricity and site fixed O&M.

    The contribution per delivered IT MWh is an explicit commercial proxy,
    not a physical conversion from electricity to useful compute or revenue.
    Discounting is from one common decision date over the same horizon.
    """

    contribution_per_it_mwh: float
    horizon_months: int = 120
    discount_rate: float = 0.08

    def __post_init__(self) -> None:
        _month("horizon_months", self.horizon_months)
        if self.horizon_months == 0:
            raise ValueError("horizon_months must be positive")
        finite("discount_rate", self.discount_rate)
        finite("contribution_per_it_mwh", self.contribution_per_it_mwh)
