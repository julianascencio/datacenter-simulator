Spain data-center site selection
================================

The site-selection workbench connects national demand-access data to bounded
parcel queries, environmental constraints, EDI energy and data-center inventories,
weather, cooling models and satellite scenes. Every candidate keeps its evidence,
rejections and unresolved questions. The implementation is in this repository;
EDI and Orbital PV are optional upstream integrations.

`Open the offline demonstration <../_static/lab/site-selection/site-selection.html>`_.
The public demonstration uses **invented parcels, capacities, prices and weather**.
Live Spanish source data is downloaded into the user's local output directory.

What the feature does
---------------------

* Fetches CNMC's national transmission and distribution demand-access map,
  including operator-published coordinates, reporting period, demand category,
  reserved-node flags and source provenance.
* Tiles bounded Catastro queries, normalizes geometries to CRS84 and preserves
  incomplete tiles, missing cadastral coverage and repaired geometry warnings.
* Retrieves MITECO flood return-period/ZFP polygons and Natura 2000 geometry.
  A negative flood intersection remains unknown without a verified survey footprint.
* Reads local EDI JSONL/Parquet inventories without publishing private catalogs.
  Operating, planned and unknown statuses, location accuracy, campus/phase roles
  and MW electrical boundaries remain distinct.
* Obtains hourly ERA5 through EDI; evaluates the existing cooling alternatives
  using actual available temperatures without inventing missing observations.
* Searches Sentinel-2 STAC scenes through an optional Orbital PV client or a
  compatible public STAC transport, retaining acquisition dates and cloud metadata.
* Produces an interactive map, parcel details, per-criterion evidence, inventory
  and climate views, CSV/GeoJSON exports, hashed replay inputs and a local scenario API.

Install and run
---------------

Python 3.11 supports the core screen, offline reports, catalog readers and public
STAC transport. Native EDI weather retrieval requires Python 3.12 or newer.
The inspected Orbital PV connector revision requires Python 3.13 or newer;
its compatible STAC transport can also run on the simulator's older supported versions.

.. code-block:: bash

   python -m pip install -e '.[site-selection]'
   datacenter-site-selection demo --output outputs/site_selection/demo

Open ``outputs/site_selection/demo/site-selection.html``. It contains embedded
Plotly and all report data, so its map, filters, evidence and charts work offline.
Provider-hosted satellite thumbnails require a network connection. The report's
scenario button exports a JSON configuration; it does not pretend to recalculate
Python geometry in a static HTML file.

Fetch actual sources for the Boecillo pilot:

.. code-block:: bash

   datacenter-site-selection spain \
     --pilot boecillo --as-of 2026-12-04 \
     --edi-checkout /path/to/energy-data-insights \
     --orbital-checkout /path/to/orbital-pv \
     --output outputs/site_selection/boecillo

The checkout arguments are optional. Missing upstream packages or catalogs are
recorded as unavailable; they are not replaced with the synthetic demonstration.
For EDI weather, install the upstream data-retrieval package and its dependencies
or provide a compatible checkout. ``--edi-commit`` can require an exact source
revision. A verified mirror can include ``edi-source-manifest.json`` with Git blob
hashes. The loader checks these rather than trusting directory names.

``--pilot`` supports small Boecillo, Zaragoza, Madrid and Tenerife search windows.
They are starting windows, **not recommended or approved development sites**.
Supply ``--bbox WEST SOUTH EAST NORTH`` for another area. The public Catastro
service does not cover the separate Basque and Navarra cadastres.

To move from the national grid to another bounded land query, first inspect
``grid_screen.csv``, then use an exact located ``node_id``:

.. code-block:: bash

   datacenter-site-selection spain \
     --near-node 'EXACT_NODE_ID_FROM_GRID_SCREEN' \
     --output outputs/site_selection/near-node

This creates a 2.4 km square search window around that point. Selecting a node
with unresolved capacity does not turn its capacity into available power. Queries
are explicitly bounded: the feature does not download all cadastral land in Spain
or imply national parcel completeness from a local pilot.

Replay and change the brief
---------------------------

.. code-block:: bash

   datacenter-site-selection screen \
     --data-dir outputs/site_selection/boecillo/inputs \
     --config outputs/site_selection/boecillo/requirements.json \
     --it-mw 25 --output outputs/site_selection/boecillo-25mw

   datacenter-site-selection serve \
     --data-dir outputs/site_selection/boecillo/inputs \
     --port 8765

The local workbench is at ``http://127.0.0.1:8765``. Editing its brief recalculates
using the same source bundle. It neither refreshes upstream data nor creates any
external transaction. The server binds to loopback, accepts bounded JSON scenario
requests and rejects cross-origin writes and arbitrary file paths.

A live fetch uses the current screening date unless ``--as-of`` is supplied.
The reproducible demonstration uses 4 December 2026. A dated historical scenario
must still respect an explicit withdrawn-publication flag; moving the screen date
does not restore the validity of that source snapshot.

Electrical boundary and the current Spanish grid notice
-------------------------------------------------------

The default brief is **100 MW of IT load**, with a design PUE multiplier of 1.30
and a separate 10% planning margin:

.. math::

   P_{\mathrm{import}} = P_{\mathrm{IT}}\,\mathrm{PUE}_{\mathrm{design}}\,(1+m)
                       = 100 \times 1.30 \times 1.10 = 143\ \mathrm{MW}.

The PUE input is a peak planning assumption. It is not inferred from the annual
cooling comparison. Published access MW are compared at the facility import
boundary, never directly against an IT load without its overhead and margin.
Generation access capacity is not interchangeable with demand access capacity.

CNMC publishes different transmission fields for ``cep_cad1``, ``cep_cad2`` and
``non_cep``. The default is ``cep_cad2``. Selecting another field is an explicit
scenario assumption; the real facility's classification and relevant technical
qualification still need operator confirmation. The fields must not be selected
merely because one produces a more attractive answer.

On 4 December 2026, `REE's capacity page
<https://www.ree.es/es/clientes/consumidor/acceso-conexion/conoce-la-capacidad-de-acceso>`_
stated that H2026 transmission capacities ceased to be valid after the H2030
planning publication of 26 November 2026. It described suspension of the affected
procedures while capacities were recalculated, with analysis resuming on
27 January 2027. The connector explicitly marks the superseded transmission
snapshot ``withdrawn_historical``. It never presents those MW as current availability.
The end of the suspension does not automatically validate an old snapshot.

The CNMC reporting period is a month. The normalized ``as_of`` uses its first day
for conservative age checks and retains ``date_precision='month'``. Thus an
October publication can fail a 62-day freshness threshold on 4 December even if
its retrieval succeeded that day. Raising the age threshold changes a user policy;
it cannot remove a withdrawal or reserved-node flag.

CNMC and REE both explain that capacities at electrically interacting nodes are
not additive. National totals are therefore counts of records, never summed MW.
A zero published admitted/not-evaluated queue field is a dated field value, not
proof that no competing requests exist today. A node is still not a connection offer.

Land, environment and evidence gates
------------------------------------

Each parcel is projected to a local UTM CRS to calculate square metres and
straight-line distance from its boundary to a grid point. A cadastral polygon
establishes neither availability for purchase nor permitted data-center use.
No protected owner fields are requested.

The mapped usable area is the parcel after a user-defined inward setback and
the union of known flood and Natura overlaps. The union prevents double counting
where environmental polygons overlap. It is an upper-bound physical screen when
unmapped constraints remain. It does not replace planning setbacks, access roads,
fire lanes, easements, geotechnics or building layout.

The following checks have explicit ``pass``, ``fail`` and ``unknown`` states:

.. list-table::
   :header-rows: 1
   :widths: 28 72

   * - Check
     - Evidence and behavior
   * - Geometry and plot area
     - Valid, unrepaired polygon; projected area versus the brief.
       Repaired source geometry requires review.
   * - Mapped usable area
     - Inward setback minus the union of mapped exclusions. Unmapped risks remain open.
   * - Flood
     - Any mapped flood/ZFP overlap fails the conservative policy. A negative result
       needs all four hazard queries and an independently supported survey footprint.
   * - Natura 2000
     - A negative result needs a complete query covering the whole parcel.
       Other protected designations have a separate review requirement.
   * - Published grid capacity
     - Correct demand field, current publication status, freshness and sufficient MW.
       Reserved allocation and superseded publications remain unknown.
   * - Grid distance
     - Distance to a qualifying or unresolved mapped node, with missing coordinates retained.
   * - Planning and height
     - Sourced parcel-specific compatibility and height evidence with observation dates.
   * - Land availability
     - Current sourced availability, not cadastral ownership or an old park brochure.
   * - Grid connection
     - A separately sourced confirmed connection status; public capacity is insufficient.
   * - Fibre, water and slope
     - Sourced route diversity, route proximity, water allocation and terrain evidence.
       Unknown values are never converted to zero.
   * - Asking price
     - Sourced price and date; optional for a screening pass and withheld when stale.

The screenshot that motivated this feature is a search lead. For example,
`Boecillo's municipal installation page
<https://www.boecillo.es/parque-tecnologico/como-instalarse/>`_ describes a standard
9 m height with 14 m only if justified. That does not justify applying a blanket
14 m permission to all local parcels. Its generic mention of fibre does not
establish two physically independent routes. The claimed 13 ha plot, owner,
asking price and environmental separation distances need parcel-specific evidence.

Add reviewed evidence without overwriting source geometry
---------------------------------------------------------

``--evidence`` accepts a JSON array with a parcel ID, field, value, source and date:

.. code-block:: json

   [
     {
       "parcel_id": "YOUR_PARCEL_REFERENCE",
       "field": "zoning_status",
       "value": "compatible",
       "source": "Local planning decision reference and document URL",
       "as_of": "2026-12-04"
     }
   ]

The accepted fields are ``zoning_status``, ``availability_status``,
``grid_connection_status``, ``other_protected_land_status``, ``maximum_height_m``,
``independent_fiber_routes``, ``fiber_distance_km``, ``water_available_m3_day``,
``slope_deg`` and ``price_eur_m2``. Affirmative status values are respectively
``compatible``, ``available``, ``confirmed`` and ``clear``. Every value needs its
own source and observation date. Evidence is retained in the bundle audit trail;
its ingestion attributes the statement but does not independently verify it.

The override interface cannot change raw cadastral geometry or published grid MW.
Use a new source bundle when replacing those underlying inputs.

Contiguous parcel assemblies
----------------------------

Use ``--assemblies assemblies.json`` when a site spans multiple plots. The JSON
maps a new assembly ID to its member cadastral IDs:

.. code-block:: json

   {"ASSEMBLY-A": ["FIRST_PARCEL_REFERENCE", "SECOND_PARCEL_REFERENCE"]}

Members must share edges and form a contiguous polygon. Overlapping, disconnected
or ambiguous source parcels are rejected. The union counts shared geometry once,
keeps the original plots reviewable, and inherits no member-level planning,
price, tenure or connection clearance. Supply reviewed evidence for the entire
assembly through its new ID. Automatic ownership or acquisition feasibility is
not inferred from geometric adjacency.

Terrain indicators
------------------

The optional IGN WCS adapter downloads a bounded 5 m (or 25 m) elevation raster.
It uses projected metre coordinates, nodata masks and complete 3-by-3 gradient
neighbourhoods to calculate parcel maximum and p95 slopes. Coverage includes
parcel portions outside the raster. Integer elevation quantization is recorded
and a conservative numerical slope bound is reported separately.

``terrain_metrics.csv`` retains those measurements, source hashes and coverage.
The report displays terrain indicators beside the parcel. Without a verified
DEM survey vintage, no current slope evidence override is issued; the retrieval
date cannot substitute for the survey date. Constant raster values and incomplete
coverage require review instead of automatically passing a flatness check.

The built-in public operating-data-center supplement covers five Digital Realty
facilities, based on a dated operator announcement and operator-published map
points. Their status date remains 18 May 2026, separate from the page retrieval
date. It is an initial context layer, not a Spanish operating census, and possible
identity overlap with private EDI records is retained.

Ranking with incomplete information
-----------------------------------

Required failures reject a candidate before preference ranking. A candidate with
no known failure but unresolved required evidence is ``needs_evidence``. Only
complete required checks produce ``passes_screen``; even that is a screen under
the stated policy, not legal approval or an investment recommendation.

The default preference weights are 30% distance, 30% usable area, 20% asking price
and 20% climate. They are editable policy assumptions and must sum to one.
For each known component, a bounded score :math:`s_i\in[0,1]` is calculated:

.. math::

   s_{\mathrm{distance}} &= \max(0, 1-d/d_{\max}),\\
   s_{\mathrm{area}} &= \min(1, A_{\mathrm{mapped}}/(2A_{\min})),\\
   s_{\mathrm{price}} &= \max(0,1-p/p_{\mathrm{reference}}),\\
   s_{\mathrm{climate}} &= 1-N_{T>T_{\mathrm{threshold}}}/N_{\mathrm{valid}}.

Distance is scored only for a capacity-qualified selected node. Usable area is
scored only with complete supported hazard coverage. Price requires fresh sourced
evidence. Climate requires at least 8,760 complete hourly temperature observations
and matching comparison periods; a complete one-day sample cannot earn an annual
climate score. A different weather period disables cross-site climate ranking.

Unknown components span the full interval [0,1]:

.. math::

   S_{\mathrm{low}} = 100\sum_{i\in K}w_i s_i,\qquad
   S_{\mathrm{high}} = S_{\mathrm{low}} + 100\sum_{i\notin K}w_i.

The interval shows how much the preference order can change as evidence arrives.
It is not a statistical confidence interval. A wide interval is deliberate.

Weather, generation and satellite boundaries
--------------------------------------------

EDI normalization preserves MW basis: solar DC, generation AC, storage power,
IT power and total facility power are not silently added. It retains campus/phase
roles and missing coordinates. Town centroids are not presented as site points.
The inventory coverage table exposes unlocated and unknown-status records.

Weather timestamps are unique, increasing, timezone-aware UTC hourly intervals.
No missing hours are filled for scoring. The EDI source's requested point and
actual model grid cell remain separate in provenance. One year's reanalysis is
not a long-term climate normal, measured station record or design-extreme study.
The current cooling comparison uses dry-bulb temperature; retained humidity,
wind and solar variables do not imply that this calculation models their effect.

Satellite scene cloud percentage applies to the whole scene; it is not guaranteed
parcel-level cloud cover. A reported 10 m sampling does not supply engineering
survey accuracy. Original STAC metadata, acquisition dates, geometry, provider
links and asset download hashes are retained. The public transport validates
HTTPS provider hosts and bounded responses. Optional native Orbital PV code is
imported from a user's environment rather than copied into this repository.

Outputs, privacy and repeatability
----------------------------------

``site-selection.html`` is accompanied by candidate, gate, grid, nearby-project,
climate, cooling and imagery-link CSV tables; ``project_inventory.csv``;
``inventory_coverage.csv``; ``candidate-sites.geojson``; ``requirements.json``;
``source-register.json``; ``study.json``; and a SHA-256-checked ``inputs`` bundle.
A hash mismatch stops replay. Nearby-project and imagery-link exports are normalized
association tables: join ``project_id`` to ``project_inventory.csv`` and ``scene_id``
to the scene metadata retained in the input bundle. Raw network caches also retain
their source receipts.

Outputs are ignored by Git. Catastro's license restricts redistribution of its
original data, and private EDI/Orbital material is not a public fixture. Before
sharing a locally generated report, review the licenses and private permissions
of the data it embeds. Public CI, documentation and tests use synthetic fixtures.

The original data stays unsimplified for calculations. Only the displayed map
clips environmental polygons to the query window and simplifies them for size.
GeoJSON and numeric exports retain the calculation results.

Sources
-------

* `CNMC access and connection maps <https://www.cnmc.es/sectores-que-regulamos/energia/supervision-del-mercado-electrico/informe-acceso-y-conexion-redes>`_.
* `REE demand access and current notice <https://www.ree.es/es/clientes/consumidor/acceso-conexion/conoce-la-capacidad-de-acceso>`_.
* `CNMC technical specification, BOE-A-2025-25253 <https://www.boe.es/diario_boe/txt.php?id=BOE-A-2025-25253>`_.
* `Catastro INSPIRE services <https://www.catastro.hacienda.gob.es/webinspire/>`_ and
  `license <https://www.catastro.hacienda.gob.es/webinspire/documentos/Licencia.pdf>`_.
* `MITECO water spatial services <https://www.miteco.gob.es/es/cartografia-y-sig/ide/directorio_datos_servicios/agua.html>`_ and
  `flood-map interpretation <https://www.miteco.gob.es/es/agua/temas/gestion-de-los-riesgos-de-inundacion/cnih/tras-huellas-agua/aprende/zona-inundable1.html>`_.
* `MITECO Natura 2000 <https://www.miteco.gob.es/es/cartografia-y-sig/ide/descargas/biodiversidad/rn2000.html>`_.
* `IGN elevation services <https://servicios.idee.es/wcs-inspire/mdt?service=WCS&version=2.0.1&request=GetCapabilities>`_.
* `Open-Meteo historical data and ERA5 <https://open-meteo.com/en/docs/historical-weather-api>`_.
* `Earth Search STAC <https://earth-search.aws.element84.com/v1>`_.

See :doc:`../reference/site_selection` for API contracts and
:doc:`../gallery/analysis/plot_spain_site_selection` for a runnable example.
