"""Reconcile global demand scenarios with the European reference and metro inputs."""

import csv
import json
from dataclasses import dataclass
from importlib.resources import files
from io import StringIO
from pathlib import Path

from datacenter_simulator.models.continental_capacity import Hub, Market

# Global IT GW. See docs/references.rst for dates, geographies and source boundaries.
SCENARIOS = {"Lower": 171, "Reference": 219, "High": 298, "Delayed": 219, "Local": 219}
WORKLOADS = ("training", "inference", "conventional")
# WPIC slide 26. Use market sizes only as relative weights, never as IT GW.
# Split LATAM using Mexico's observed 24% share. Oceania is an APAC residual.
WEIGHTS = {
    "Europe": (19.3, 28.8),
    "North America": (46.5 + 2.5 * 0.24, 104.5 + 4.5 * 0.24),
    "South America": (2.5 * 0.76, 4.5 * 0.76),
    "Asia": (30.6 + 1.0, 53.1 + 3.3),
    "Africa": (0.7, 1.9),
    "Oceania": (32.0 - 30.6, 57.0 - 53.1),
}


@dataclass(frozen=True)
class Demand:
    """IT MW by workload at the 2025 baseline and 2030 endpoint."""

    stock: dict[str, float]
    target: dict[str, float]

    @property
    def additions(self) -> dict[str, float]:
        """Additional IT MW, assuming no retirements or conversion."""
        return {key: self.target[key] - self.stock[key] for key in WORKLOADS}


def demand_case(continent: str, scenario: str) -> Demand:
    """Use a fixed continental market share across demand sensitivities."""
    base, weight = WEIGHTS[continent]
    base_share = base / sum(w[0] for w in WEIGHTS.values())
    remainder = sum(w[1] for c, w in WEIGHTS.items() if c != "Europe")
    reference = 35 if continent == "Europe" else (219 - 35) * weight / remainder
    share = reference / 219
    # 2025 AI split 50:50 is assumed. The 2030 mix is held across sensitivities.
    return Demand(
        dict(zip(WORKLOADS, (gw * base_share * 1000 for gw in (22, 22, 38)), strict=True)),
        dict(
            zip(
                WORKLOADS,
                (gw * share * SCENARIOS[scenario] / 219 * 1000 for gw in (62, 93, 64)),
                strict=True,
            )
        ),
    )


def data_text(name: str) -> str:
    """Read packaged UTF-8 data with no network or working-directory dependency."""
    return files("datacenter_simulator").joinpath("data", name).read_text(encoding="utf-8")


def load_geography(hubs_csv: Path | None = None) -> tuple[list[Hub], list[Market]]:
    """Read the default map or a replacement set of screened hubs.

    A custom CSV follows continental_hubs.csv. The source column may use a
    packaged reference key or an explicit HTTPS URL.
    """
    sources = json.loads(data_text("hub_sources.json"))
    raw = hubs_csv.read_text(encoding="utf-8") if hubs_csv else data_text("continental_hubs.csv")
    hubs = []
    for row in csv.DictReader(StringIO(raw)):
        if row["training"] not in ("0", "1"):
            raise ValueError("training flag must be 0 or 1")
        hubs.append(
            Hub(
                row["continent"],
                row["metro"],
                row["country"],
                float(row["lat"]),
                float(row["lon"]),
                float(row["grid_mw"]),
                float(row["pue"]),
                row["training"] == "1",
                row["screen"],
                sources.get(row["source"], row["source"]),
                float(row["local_mw"]),
            )
        )
    markets = [
        Market(
            r["continent"],
            r["city"],
            r["country"],
            float(r["lat"]),
            float(r["lon"]),
            float(r["population"]),
        )
        for r in csv.DictReader(StringIO(data_text("capacity_cities.csv")))
    ]
    if {h.continent for h in hubs} != set(WEIGHTS) or {m.continent for m in markets} != set(
        WEIGHTS
    ):
        raise ValueError("expected inputs for all six inhabited continents")
    return hubs, markets
