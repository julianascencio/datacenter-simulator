"""Bounded lumped DC fault circuits; no switching-device qualification implied."""

from dataclasses import dataclass

from datacenter_simulator.models.devices import finite


@dataclass(frozen=True)
class FaultCapacitorBranch:
    """One physical capacitor connected to a common fault bus through series R/L.

    Location is provenance, not automatic connectivity. Explicit disconnect time
    isolates only this branch. An ideal absorbing clamp must be declared for any
    inductive interruption; its absorbed energy is reported, not deleted.
    """

    id: str
    location: str
    capacitance_f: float
    initial_voltage_v: float
    resistance_ohm: float
    inductance_h: float = 0
    initial_current_a: float = 0
    disconnect_after_s: float | None = None
    absorbing_clamp: bool = False
    reverse_blocking: bool = False

    def __post_init__(self) -> None:
        if not self.id or not self.location:
            raise ValueError("capacitor identity and physical location are required")
        finite("capacitance_f", self.capacitance_f, strict=True)
        finite("initial_voltage_v", self.initial_voltage_v)
        finite("resistance_ohm", self.resistance_ohm)
        finite("inductance_h", self.inductance_h)
        if not self.resistance_ohm and not self.inductance_h:
            raise ValueError("a directly shorted ideal capacitor has no bounded current")
        if not -float("inf") < self.initial_current_a < float("inf"):
            raise ValueError("initial current must be finite")
        if not self.inductance_h and self.initial_current_a:
            raise ValueError("initial current is an inductive state, not an RC input")
        if type(self.absorbing_clamp) is not bool or type(self.reverse_blocking) is not bool:
            raise ValueError("clamp and reverse-blocking declarations must be boolean")
        if self.disconnect_after_s is not None:
            finite("disconnect_after_s", self.disconnect_after_s)
            if self.inductance_h and not self.absorbing_clamp:
                raise ValueError("inductive isolation requires an explicit absorbing clamp")
        if self.reverse_blocking and self.inductance_h:
            raise ValueError("inductive diode commutation is outside this bounded model")


@dataclass(frozen=True)
class FaultControlledSource:
    """Supplied terminal I(V) characteristic with finite pre-limit current.

    I = clip((open_circuit_voltage - bus_voltage) / droop_resistance, limits).
    The resistance parameter describes the TERMINAL characteristic, not an
    independently modelled internal resistor. Source energy is metered at the
    fault bus. No battery short-circuit or controller-stability behaviour inferred.
    """

    id: str
    open_circuit_voltage_v: float
    droop_resistance_ohm: float
    pre_limit_current_a: float
    limited_current_a: float
    current_limit_delay_s: float = 0
    disconnect_after_s: float | None = None
    available_bus_energy_j: float | None = None
    reverse_blocking: bool = True

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("controlled source identity required")
        finite("open_circuit_voltage_v", self.open_circuit_voltage_v)
        finite("droop_resistance_ohm", self.droop_resistance_ohm, strict=True)
        for name in ("pre_limit_current_a", "limited_current_a", "current_limit_delay_s"):
            finite(name, getattr(self, name))
        for name in ("disconnect_after_s", "available_bus_energy_j"):
            if getattr(self, name) is not None:
                finite(name, getattr(self, name))
        if type(self.reverse_blocking) is not bool:
            raise ValueError("reverse_blocking must be boolean")


@dataclass(frozen=True)
class DCFaultCircuit:
    capacitors: tuple[FaultCapacitorBranch, ...]
    sources: tuple[FaultControlledSource, ...]
    fault_resistance_ohm: float
    provenance: str

    def __post_init__(self) -> None:
        ids = [x.id for x in self.capacitors] + [x.id for x in self.sources]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("circuit needs nonempty unique component identities")
        if {"bus", "fault"}.intersection(ids):
            raise ValueError("component IDs bus and fault are reserved for aggregate trace fields")
        finite("fault_resistance_ohm", self.fault_resistance_ohm)
        if not self.provenance:
            raise ValueError("circuit needs a source or explicit synthetic provenance")
