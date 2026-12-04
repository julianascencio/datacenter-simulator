"""Editable synthetic site archetypes with a separate Japanese policy source ledger."""

import json
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any

from datacenter_simulator.methods.energy import Battery
from datacenter_simulator.models.power_siting import PowerSite, SitingEconomics


@dataclass(frozen=True)
class PowerSitingCase:
    """Validated model inputs plus the unchanged input document for provenance."""

    sites: tuple[PowerSite, ...]
    it_kw: tuple[float, ...]
    economics: SitingEconomics
    document: dict[str, Any]


def load_japan_power_siting_case(path: str | Path | None = None) -> PowerSitingCase:
    """Load packaged assumptions, or replay an exported and edited JSON document.

    Economic inputs use one currency throughout; the packaged example uses JPY.
    Numerical input validation is performed by the public models and dispatcher.
    """
    text = (
        Path(path).read_text(encoding="utf-8")
        if path is not None
        else files("datacenter_simulator")
        .joinpath("data/japan_power_siting.json")
        .read_text(encoding="utf-8")
    )
    document = json.loads(text)
    if not isinstance(document, dict):
        raise ValueError("site study inputs must be a JSON object")
    try:
        sites = []
        for item in document["sites"]:
            values = dict(item)
            battery = values.pop("battery", None)
            sites.append(PowerSite(**values, battery=Battery(**battery) if battery else None))
        economics = SitingEconomics(**document["economics"])
        it_kw = tuple(document["it_kw"])
        names = [site.name for site in sites]
        if not sites or len(names) != len(set(names)):
            raise ValueError("site names must be nonempty and unique")
        if document["case"]["baseline"] not in names:
            raise ValueError("baseline must name a candidate site")
        if not isinstance(document["case"]["currency"], str):
            raise ValueError("currency must be a label")
    except (KeyError, TypeError) as error:
        raise ValueError(f"invalid site study input structure: {error}") from error
    return PowerSitingCase(tuple(sites), it_kw, economics, document)
