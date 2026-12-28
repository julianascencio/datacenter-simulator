Continental data centre capacity in 2030
=========================================

`Open the offline atlas <../_static/lab/continental-capacity/atlas.html>`_
or follow the :doc:`executable example <../gallery/analysis/plot_continental_capacity>`.

For Europe, **35 GW of IT demand** is the article's 2030 reference.
**47.63 GW** is the highest demand tested here. It follows from a constant
European share in a less likely global growth case. No source establishes
a maximum. Counting buildings alone misses the difference between training
campuses, inference close to users and ordinary enterprise or cloud IT.

The model asks two separate questions. How much capacity would demand
require? How much new IT could the candidate clusters accommodate under
specified power and latency limits? The second answer is conditional on
**illustrative grid budgets**. No marker represents land for sale, an
approved grid connection or a measurement of spare capacity.

Run and inspect
---------------

Install Python 3.11 or later and run these commands from the checkout.

.. code-block:: bash

   python -m pip install -e .
   python -m datacenter_simulator.analysis.continental_capacity

Open ``outputs/continental-capacity/atlas.html`` in a browser. Select a
region and case. A marker shows the assumed connection, PUE, IT allocated
by workload, local checks and a link supporting the location. The
**Inference gaps** layer shows underserved markets. Select a city to see
its assigned hubs and modelled round-trip times. The tables make even
overlapping markers selectable. The report works without network access.

* `Continental summary <../_static/lab/continental-capacity/summary.csv>`_
  contains totals in GW and TWh/year, and additions and gaps by workload.
* `Hub results <../_static/lab/continental-capacity/hubs.csv>`_ and
  `GeoJSON points <../_static/lab/continental-capacity/hubs.geojson>`_
  contain **new** MW by location, with one record per scenario.
  Filter on ``scenario`` before adding or plotting. Coordinates are WGS84
  longitude then latitude.
* `Market results <../_static/lab/continental-capacity/markets.csv>`_
  and `allocations <../_static/lab/continental-capacity/assignments.csv>`_
  audit each inference origin and positive IT flow. Only inference flows
  have a city of origin or a latency estimate.

For the illustrated Python tutorial, install the docs extra.

.. code-block:: bash

   python -m pip install -e '.[docs]'
   python examples/analysis/plot_continental_capacity.py

Read the results
----------------

The following values are rounded GW of IT. The last three columns all use
the **High** case. Existing stock is retained. The model distributes only
the additional requirement among the candidate hubs.

.. csv-table::
   :header: "Region", "2025 proxy", "Reference", "High", "New needed", "Allocated", "Gap"
   :widths: 23, 12, 12, 11, 14, 14, 10

   Europe,15.52,35.00,47.63,32.11,21.80,10.31
   North America,37.86,113.47,154.41,116.54,52.70,63.84
   South America,1.53,3.68,5.00,3.47,1.69,1.79
   Asia,25.40,60.62,82.48,57.08,34.48,22.60
   Africa,0.56,2.04,2.78,2.22,1.10,1.11
   Oceania,1.13,4.19,5.70,4.58,2.51,2.07
   World,82.00,219.00,298.00,216.00,114.28,101.72

**Antarctica is outside scope.** No commercial demand or candidate grid
is modelled there. Research-station computing would require a separate
off-grid study. The world totals span the six modelled markets.

In Europe the high case exhausts the assumed 28 GW of additional facility
connections. At the reference demand the same network uses just 24.26 GW
yet leaves **355 MW of inference** unplaced. Athens cannot reach any
funded hub under the 20 ms rule. The Local case adds 500 MW of illustrative
facility capacity in Attica. At PUE 1.40 that allows 357 MW of IT and closes
the modelled reference gap. Raising the budget to 25 ms also closes it
without adding power. The apparent need depends on route quality, customer
distribution and the chosen latency requirement. Verify all three before
considering a build.

The Local case repeats this exercise in every region. The figures below
are additional **facility** budgets and the resulting change in the
**continental IT** gap relative to Reference, both in MW. Re-optimisation
may move workloads between clusters.

.. csv-table::
   :header: "Additional market", "Facility MW", "Gap reduction (IT MW)", "Check first"
   :widths: 21, 14, 22, 43

   Athens,500,355.3,Actual fibre latency to southeast Europe
   San Juan,50,35.7,Storm resilience and independent cable routes
   Fortaleza,150,107.1,Backhaul into northeast Brazil
   Dhaka,100,71.4,Flood protection and firm power
   Cairo,100,71.4,Water availability and cooling at summer peak
   Port Moresby,10,7.1,Utility reliability and international connectivity

Demand assumptions
------------------

See :ref:`continental-evidence` for the publications, dates and geography.
This is a synthesis across study vintages and definitions.

* **2025 stock.** Distribute 82 GW in proportion to the 2025 market weights
  below. Retain the full stock through 2030 without retirement or conversion.
  Assume 22 GW training, 22 GW inference and 38 GW conventional. Regional
  stock is a proxy, not a census of operating IT equipment.
* **Reference.** Allocate 35 of 219 GW to Europe. Allocate the remaining
  184 GW in proportion to the non-European 2030 weights. Use one global
  workload mix of 62 GW training, 93 GW inference and 64 GW conventional.
  Different regional adoption patterns would change this distribution.
* **Lower and High.** Multiply the reference target of each region and
  workload by 171/219 or 298/219, then subtract the same 2025 stock by
  workload. The 1.4 GW AI-only figure and the sovereignty share discussed
  in EU Perspectives use a different boundary and are excluded.
* **Delayed and Local.** Keep reference demand. Delayed removes 20% of
  incremental facility power uniformly. This stresses delivery risk without
  assigning project probabilities. Local uses the extra connections above.

.. csv-table::
   :header: "Market", "2025 weight", "2030 weight", "Approximation"

   Europe,19.30,unused,"EU-27, UK, Norway and Switzerland for the reference"
   North America,47.10,105.58,North America plus 24% of Latin America for Mexico
   South America,1.90,3.42,Remaining 76% of Latin America
   Asia,31.60,56.40,Asian subregions plus Middle East
   Africa,0.70,1.90,Continental market
   Oceania,1.40,3.90,Asia-Pacific less the five reported Asian subregions

Weights are relative market sizes. Differences in inventory coverage,
geography and installed versus designed capacity prevent direct subtraction
between publications. The split approximates the Americas using Mexican
share alone. Other Central American and Caribbean markets are not broken
out in the weights. Cities there are mapped in North America. Türkiye is
mapped in Asia. Russia is outside the city sample. The Oceania residual
is particularly sensitive to source rounding.

From users to new connections
------------------------------

#. The sample takes up to 40 Natural Earth metros per region above 250,000
   people, largest first with a 40 km separation. Oceania supplies 14.
   Divide new inference MW among these 214 origins by historical metro
   population within each region. This is a proxy for users. It misses
   enterprise concentration, digital adoption and smaller or rural markets.
#. Use WGS84 geodesic distance in km. Estimated round-trip time in ms is
   ``3 + 2 × 1.35 × distance / 200``. The fixed allowance, 35% route stretch
   and 200 km/ms fibre propagation speed are assumptions. This screen omits
   cable routing, queuing, inference processing time and packet loss.
   No cross-continent flows are allowed.
#. Each hub can host at most ``grid_mw / pue`` new IT MW across all workloads.
   Only explicitly eligible hubs can host training. Conventional IT can use
   any funded hub. Inference can use a hub only within the round-trip limit.
   The 87 locations are **aggregate metro areas** with representative
   coordinates. Operators' presence or plans support the choice of market.
   The MW inputs are deliberately round planning budgets, independent of
   their project claims. Dublin, Amsterdam and Singapore receive no extra
   power without additional evidence in this preset.
#. A continuous linear programme first maximises allocated MW. Holding
   that optimum fixed, it minimises the flow-weighted sum of PUE plus the
   fraction of latency budget used, less priority credits of 4 for inference,
   2 for training and 0 for conventional IT. Pooled loads have no latency
   term. These are policy weights. Other priorities can shift the gaps.
   Equal-cost solutions can assign work to different hubs. This screen
   does not enforce indivisible campuses, country rules for pooled loads,
   construction schedules, reserve margins or resilience.
#. For **total** demand use design power ``IT GW × 1.30`` and a repeated
   24-hour day. Training runs at 75% of rating, conventional at 35% and
   inference at 25%, 40% then 55% for eight hours each. Multiply daily
   grid MWh from :func:`~datacenter_simulator.methods.power_siting.simulate_grid_day`
   by 365 and divide by one million for TWh. European Reference therefore
   requires 45.50 GW at design and 193.10 TWh/year under these assumptions.
   These are independent energy estimates. The article's demand reference
   supplies IT GW only. For **allocated additions**, use the actual assigned
   mix and each hub's assumed PUE of 1.20, 1.30 or 1.40. These are illustrative
   cool, temperate and cooling-intensive designs, without measured weather.
   No electricity is charged for missing capacity in the allocated results.

Replay with different evidence
-------------------------------

Copy the exported `hub assumptions <../_static/lab/continental-capacity/continental_hubs.csv>`_
to a separate CSV. Replace each ``grid_mw`` with the incremental facility
power supported by your evidence. Use zero for an excluded hub. Set
``local_mw`` for the additional Local test, ``training`` to 0 or 1 and
``source`` to a packaged key or HTTPS URL. Keep one or more hubs per region.
To test domestic-only inference and a tighter latency budget, run

.. code-block:: bash

   python -m datacenter_simulator.analysis.continental_capacity --hubs my-hubs.csv --max-rtt-ms 10 --domestic-inference --output outputs/domestic

Test changes individually before combining them. Using the packaged data
and changing only the latency limit to 10 ms raises Europe's Reference
gap to 0.94 GW. Restricting only inference to same-country routes at 20 ms
raises it to 1.63 GW. A missing domestic candidate in this limited set can
create a gap even when other real providers exist.

To reproduce the public-domain map subset from a local clone of
`Natural Earth vector <https://github.com/nvkelso/natural-earth-vector>`_,
run ``python tools/prepare_capacity_geography.py /path/to/natural-earth-vector``.
The script reads a pinned revision. For higher-fidelity follow-up, check
utility offers, connection timing, dry-year supply, water, hazards, cooling,
land and route diversity. For Spain, continue in :doc:`site_selection`.
The :doc:`API reference <../reference/continental_capacity>` exposes the allocator
and energy calculation for independent cases.
