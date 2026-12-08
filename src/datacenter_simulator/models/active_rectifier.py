"""Qualified boundaries for a quasi-static AC/DC converter interface."""

from dataclasses import dataclass
from typing import Literal

from datacenter_simulator.models.devices import finite, fraction


@dataclass(frozen=True)
class ACConverterEnvelope:
    """Balanced three-phase total MVA and line-current limits at a named voltage."""

    rating_mva: float
    nominal_ac_kv: float
    current_limit_a: float | None = None

    def __post_init__(self) -> None:
        finite("rating_mva", self.rating_mva, strict=True)
        finite("nominal_ac_kv", self.nominal_ac_kv, strict=True)
        if self.current_limit_a is not None:
            finite("current_limit_a", self.current_limit_a, strict=True)


@dataclass(frozen=True)
class ActiveRectifier:
    """Grid-following interface; DC load/storage voltage is an explicit input.

    Efficiencies map AC terminal real power to DC-bus power in each direction.
    The storage converter is separate: its losses remain in ``Battery``. Module
    availability scales qualified AC MVA/current and DC current capacity once.
    No voltage regulation, switching dynamics or island capability is inferred.
    """

    ac: ACConverterEnvelope
    dc_current_limit_a: float
    minimum_dc_v: float = 600
    maximum_dc_v: float = 1000
    rectifying_efficiency: float = 0.97
    inverting_efficiency: float = 0.96
    priority: Literal["p", "q"] = "p"

    def __post_init__(self) -> None:
        finite("dc_current_limit_a", self.dc_current_limit_a, strict=True)
        finite("minimum_dc_v", self.minimum_dc_v, strict=True)
        finite("maximum_dc_v", self.maximum_dc_v, self.minimum_dc_v, strict=True)
        fraction("rectifying_efficiency", self.rectifying_efficiency, positive=True)
        fraction("inverting_efficiency", self.inverting_efficiency, positive=True)
        if self.priority not in {"p", "q"}:
            raise ValueError("priority must be p or q")
