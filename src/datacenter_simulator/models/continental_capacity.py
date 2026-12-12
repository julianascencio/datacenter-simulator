"""Metro-scale inputs to a single continent's incremental capacity screen."""

from dataclasses import dataclass

from datacenter_simulator.models.devices import finite


@dataclass(frozen=True)
class Location:
    """A representative point, in decimal degrees, within a modelling region."""

    continent: str
    name: str
    country: str
    lat: float
    lon: float

    def __post_init__(self) -> None:
        if not self.name.strip() or not self.continent.strip() or len(self.country) != 2:
            raise ValueError("expected a region, name and two-letter country code")
        if not (-90 <= self.lat <= 90 and -180 <= self.lon <= 180):
            raise ValueError("invalid geographic coordinates")


@dataclass(frozen=True)
class Hub(Location):
    """The *additional* facility connection budget of a cluster, in MW."""

    grid_mw: float
    pue: float
    training: bool
    screen: str
    source: str
    local_mw: float = 0.0

    def __post_init__(self) -> None:
        super().__post_init__()
        finite("grid_mw", self.grid_mw)
        finite("local_mw", self.local_mw)
        finite("pue", self.pue, 1)
        if type(self.training) is not bool:
            raise ValueError("training eligibility must be boolean")
        if not self.source.startswith("https://") or not self.screen.strip():
            raise ValueError("each hub needs an HTTPS evidence URL and a screening note")


@dataclass(frozen=True)
class Market(Location):
    """A sampled demand point. Population weights only incremental inference."""

    population: float

    def __post_init__(self) -> None:
        super().__post_init__()
        finite("population", self.population, strict=True)


@dataclass(frozen=True)
class Assignment:
    """An IT flow to a hub. Only inference has a specific origin and latency."""

    hub: str
    workload: str
    it_mw: float
    origin: str | None = None
    rtt_ms: float | None = None
