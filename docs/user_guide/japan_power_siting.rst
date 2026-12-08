Japan: the business value of earlier power access
=================================================

**Decision:** how much additional upfront site cost can a developer justify
for a connection that enables a 100 MW IT campus to operate earlier?

This case compares complete site proposals, including grid capacity, building
and fibre readiness, PUE, electricity prices, storage and site-specific costs.
It screens electrical feasibility before calculating incremental site NPV.
The intended users are data-centre developers, infrastructure investors and
utilities evaluating a site shortlist or a conditional early connection.

News and evidence
-----------------

The user-provided `CNA / Reuters report of 2 December 2026
<https://www.channelnewsasia.com/business/japan-steer-data-centres-power-rich-sites-meet-rising-demand-6599361>`_
describes Japan's plans to direct data-centre development toward sites with
available power infrastructure. The `Cabinet Secretariat's primary package,
document 1, page 3
<https://www.cas.go.jp/jp/seisaku/gx_jikkou_kaigi/dai18/shiryo1.pdf#page=3>`_
anticipates more than 10 GW of AI data-centre investment demand in five years.
It proposes siting near spare power infrastructure, earlier connections for
large users accepting import restrictions, and flexible electricity demand.

These are policy-development measures as of 2 December 2026. They do not
establish that a particular site has spare firm capacity, a granted connection,
a confirmed tariff, subsidy eligibility or an approved commissioning date.
The national demand figure supplies context only and is not a model input.

**Every numerical site, battery and financial input in this example is an
illustrative assumption.** The packaged JSON keeps the source ledger and
assumption ledger separate from the model parameters. No actual Japanese
site is identified, ranked or represented as available.

Run and replay
--------------

From an installed checkout:

.. code-block:: bash

   python -m pip install -e .
   python -m datacenter_simulator.analysis.japan_power_siting \
     --output outputs/japan-power-siting

   # Edit the exported input document, then compare the changed assumptions.
   python -m datacenter_simulator.analysis.japan_power_siting \
     --inputs outputs/japan-power-siting/inputs.json \
     --output outputs/japan-power-siting-replay

Open ``japan-power-siting.html`` for the self-contained interactive report.
It includes embedded Plotly code and needs no credentials or runtime network
access. The export also contains:

* ``inputs.json``: editable assumptions, source ledger and commercial scope.
* ``comparison.csv``: eligibility, timing, energy, NPV and additional capex headroom.
* ``daily_dispatch.csv``: each site's hourly grid, storage, losses and unmet demand,
  for the initial and upgraded capacity phases.
* ``monthly_cashflows.csv``: commissioning, contributions, electricity, site O&M,
  capex and discounted cashflows from month zero through the common horizon.
* ``sensitivities.csv``: contribution, electricity-price and alternative
  connection-delay stresses, with feasibility recalculated for every row.
* ``summary.json``: machine-readable comparison and highest feasible incremental NPV;
  no preferred site is returned when every candidate is infeasible.

`Open the built interactive study
<../_static/lab/japan-power-siting/japan-power-siting.html>`_
or run the :ref:`gallery example <sphx_glr_gallery_analysis_plot_japan_power_siting.py>`.

Synthetic commercial scenario
-----------------------------

The IT profile is 70 MW for 20 hours and 100 MW from hours 16 through 19:
75 MW average and 657,000 MWh of IT demand per normalized 8,760-hour year.
Demand and commercial contribution are constant from opening, without a
customer or hardware ramp. This assumption should be replaced for underwriting.

The comparison uses a 120-month common horizon, an 8% real annual discount
rate, and 60,000 JPY per delivered IT MWh of contribution before facility
electricity and site fixed O&M. That contribution is a commercial proxy
after other variable service costs; it does not convert watts into GPU
throughput or establish a rent or compute-service quotation.

.. list-table:: Editable site assumptions
   :header-rows: 1
   :widths: 31 16 15 10 14 14

   * - Proposal
     - Import limit (MW)
     - Ready after month
     - PUE
     - JPY/kWh
     - Total site capex (JPY bn)
   * - Metro reinforcement
     - 130
     - 42
     - 1.25
     - 24
     - 12
   * - Power-rich firm connection
     - 125
     - 20
     - 1.20
     - 20
     - 18
   * - Constrained connection + BESS
     - 100, then 125 after month 36
     - 18
     - 1.20
     - 20
     - 20
   * - Constrained connection without BESS
     - 100, then 125 after month 36
     - 18 proposed
     - 1.20
     - 20
     - 14
   * - Wait for reinforcement
     - 125
     - 36
     - 1.20
     - 20
     - 14
   * - Energy-short site + BESS
     - 80
     - 18 proposed
     - 1.20
     - 18
     - 16

Construction is ready after month 18 for all proposals. The power-rich firm
case has a grid connection after month 18 but fibre only after month 20.
Its first full operating month is therefore 21. Site capex includes assumed
land, connection, fibre and planned reinforcement. Storage adds 6 billion JPY
to the two BESS proposals. Annual site O&M is 0.6 billion JPY for the metro,
0.8 billion for the other non-BESS cases, and 0.9 billion for the BESS cases.

The battery has 30 MW charge/discharge ratings, 160 MWh energy capacity,
95% efficiency in each direction and 10–90% SOC bounds. Only 128 MWh of
internal energy lies within those bounds. These are design-performance
assumptions, with battery maintenance included in site O&M.

Physical and financial method
-----------------------------

Facility demand is IT demand multiplied by PUE. The optional peak-support
battery's losses are additional to that facility boundary. When facility
demand exceeds the grid limit, the battery discharges within its power and
SOC limits. It charges only from unused grid import capacity. Charging and
discharging cannot occur simultaneously.

The dispatcher solves a cyclic 24-hour inventory boundary. Start and end
energy must match, so an initially full battery cannot conceal a persistent
energy shortage. Both hourly power balances and inventory/loss balances are
exported. ``initial_soc`` does not grant recurring free energy. One-time
precharge and inventory transitions between capacity phases are excluded.

For the constrained BESS case, the facility peak is 120 MW against a 100 MW
connection. Storage supplies 20 MW for four hours: 80 MWh per day. Recharging
requires 80 / (0.95 x 0.95) = 88.64266 MWh, so losses add 8.64266 MWh/day.
The off-peak facility demand is 84 MW, leaving enough import headroom to recharge.
After reinforcement, the larger grid connection supplies the peak directly;
the installed battery earns no separate service revenue or sale proceeds.

A proposal is eligible only if all of its operating phases serve the complete
requested facility demand. Unserved demand in a phase before the building
can open is not disqualifying. An ineligible early-opening proposal receives
no operating revenue and no ranked NPV. Delaying its opening is a separate
proposal, represented here by ``Wait for reinforcement``.

Readiness is the maximum of grid, construction and fibre readiness. A date
at the end of month k permits the first full operating cashflow in month k+1.
An upgrade completed at the end of month k applies from k+1. Normalized
months have 365/12 representative days. The calculation is:

.. math::

   CF_m = E_{IT,m} v - E_{grid,m} (1000 p) - O_m - K_m

.. math::

   NPV = \sum_{m=0}^{H} \frac{CF_m}{(1+r)^{m/12}}

Here both energy terms are MWh, v is contribution per IT MWh, p is grid
price per kWh, O is site fixed O&M and K is site/BESS capital. All capital
is paid at month zero; fixed O&M begins with operation. Prices and the
discount rate are both real, in one currency.

**NPV is incremental site economics, not whole-project NPV.** Common
data-centre and compute hardware capex is excluded. Differences also include
tariff, PUE and site O&M effects; the entire NPV gain must not be attributed
solely to earlier commissioning. A positive NPV gain relative to the baseline
is the maximum additional month-zero premium that preserves the modeled
advantage, holding all other assumptions fixed. Relative metrics are absent
when either the candidate or the baseline is infeasible.

Reproduced default results
--------------------------

.. list-table:: Results from the packaged assumptions
   :header-rows: 1
   :widths: 40 20 20 20

   * - Feasible proposal
     - First operating month
     - Site NPV (JPY bn)
     - Gain vs metro (JPY bn)
   * - Constrained connection + BESS
     - 19
     - 105.98
     - 43.56
   * - Power-rich firm connection
     - 21
     - 105.25
     - 42.83
   * - Wait for reinforcement
     - 37
     - 83.86
     - 21.44
   * - Metro reinforcement
     - 43
     - 62.42
     - 0.00

The constrained connection without BESS leaves 80 MWh/day unmet in its
proposed initial operating phase. The 80 MW energy-short site leaves
240 MWh/day unmet even with storage: its import limit is below demand in
every hour, so there is no recharge opportunity. Both are excluded from ranking.

The default BESS proposal leads the firm power-rich connection by only about
0.73 billion JPY of incremental NPV. Lowering the contribution assumption
by 25% changes the preferred feasible choice to the firm connection.
At half the default contribution, even the highest incremental site NPV
is negative. This is a conditional comparison, not a forecast of project returns.

Commercial use and next evidence
--------------------------------

An ASVA site-screening engagement can use the model to produce a reproducible
shortlist, compare the cost of waiting with an early-capacity offer, and set
a conditional upper bound for a site or connection premium. A utility can
use the hourly import envelope to discuss a proposed connection restriction.

Before a real decision, replace the fixture with a written connection offer
and restriction envelope, delivery milestones, fibre dates and latency
requirements, measured or designed demand/PUE profiles, procurement quotes,
customer contribution assumptions and full project capital requirements.
The current model has a fixed import cap within each phase, not arbitrary
utility curtailment events. It does not model seasonal variation, demand
charges, taxes, financing, grants, depreciation, battery degradation or
replacement, terminal value, generator contingencies or stochastic outages.
It cannot establish an uptime SLA, planning approval or a low-carbon power
contract from proximity to a generator.

Validation
----------

``tests/test_power_siting.py`` checks independent hand-calculated energy and
NPV fixtures, grid and storage limits, cyclic inventory, persistent shortfalls,
PUE boundaries, fibre and upgrade timing, premium/ranking reversals, invalid
inputs, sensitivity arithmetic, infeasible-baseline handling and exact
input/export replay. The API is documented in :doc:`../reference/power_siting`.
