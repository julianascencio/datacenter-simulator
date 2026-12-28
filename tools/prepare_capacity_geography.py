"""Rebuild the two offline map inputs from a local Natural Earth vector git clone.

    python tools/prepare_capacity_geography.py /path/to/natural-earth-vector

Source: https://github.com/nvkelso/natural-earth-vector at REVISION below.
Natural Earth data are public domain (https://www.naturalearthdata.com/about/terms-of-use/).
POP_MAX is a historical metro-size proxy, not a census or forecast of IT use.
"""

import argparse
import csv
import json
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any, NamedTuple

from pyproj import Geod
from shapely import get_parts, set_precision
from shapely.geometry import shape

REVISION = "ca96624a56bd078437bca8184e78163e5039ad19"
DATA = Path(__file__).resolve().parents[1] / "src" / "datacenter_simulator" / "data"
EUROPE = set(
    "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split()
    + ["GB", "NO", "CH"]
)


class City(NamedTuple):
    continent: str
    city: str
    country: str
    lat: float
    lon: float
    population: int


def features(repo: Path, layer: str) -> list[dict[str, Any]]:
    """Read pinned blobs, avoiding any changes in the source checkout."""
    blob = f"{REVISION}:geojson/ne_{layer}.geojson"
    raw = subprocess.check_output(["git", "-C", str(repo), "show", blob])
    return list(json.loads(raw)["features"])


def select_cities(repo: Path, continents: dict[str, str]) -> list[City]:
    """Take up to 40 large, geographically distinct demand anchors per market."""
    geod = Geod(ellps="WGS84")
    selected: dict[str, list[City]] = defaultdict(list)
    places = features(repo, "10m_populated_places_simple")
    for place in sorted(places, key=lambda x: -x["properties"]["pop_max"]):
        p = place["properties"]
        if p["pop_max"] <= 250_000:
            break
        # Discard the duplicate Vila Velha population at an unrelated point
        # in northern Brazil. The Espírito Santo record is beside Vitória.
        if p["ne_id"] == 1159148899:
            continue
        country = p["iso_a2"]
        continent = continents[p["adm0_a3"]]
        if country in EUROPE:
            continent = "Europe"
        elif country == "MU":  # Classified as open ocean in the 50m layer.
            continent = "Africa"
        elif continent in {"Europe", "Antarctica"}:
            continue
        lat, lon = round(p["latitude"], 4), round(p["longitude"], 4)
        chosen = selected[continent]
        if len(chosen) == 40 or any(
            geod.inv(lon, lat, other.lon, other.lat)[2] < 40_000 for other in chosen
        ):
            continue
        name = " ".join(p["name"].split())
        name = {"Shenyeng": "Shenyang", "Bogota": "Bogotá", "Banghazi": "Benghazi"}.get(name, name)
        if any(other.city == name for other in chosen):
            name += f" ({country})"
        chosen.append(City(continent, name, country, lat, lon, p["pop_max"]))
    return [city for key in sorted(selected) for city in selected[key]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    repo = parser.parse_args().repo
    continents: dict[str, str] = {}
    rings = []
    # Keep shared borders at the coarse 110m scale. Supplement small markets
    # absent at that scale (e.g. Singapore and Malta) with simplified 50m outlines.
    for scale in ("110m", "50m"):
        for feature in features(repo, f"{scale}_admin_0_countries"):
            props = feature["properties"]
            key = props["ADM0_A3"]
            if key in continents:
                continue
            continents[key] = props["CONTINENT"]
            geom = shape(feature["geometry"])
            if scale == "50m":
                geom = geom.simplify(0.05)
            for part in get_parts(set_precision(geom, 0.01)):
                ring: list[tuple[float, float]] = []
                for x, y in part.exterior.coords:
                    # Split Antarctica's southern edge at the pole for flat maps.
                    if ring and abs(x - ring[-1][0]) > 180:
                        if y != -90 or ring[-1][1] != -90:
                            raise ValueError(f"Unsplit date-line crossing in {key}")
                        ring.extend([(-x / 2, -90), (0, -90), (x / 2, -90)])
                    ring.append((round(x, 2), round(y, 2)))
                if not ring:
                    continue
                rings.append(json.dumps(ring, separators=(",", ":")))
    (DATA / "capacity_outlines.json").write_text(
        "[\n" + ",\n".join(rings) + "\n]\n", encoding="utf-8"
    )
    with (DATA / "capacity_cities.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(City._fields)
        writer.writerows(select_cities(repo, continents))


if __name__ == "__main__":
    main()
