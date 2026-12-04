Inference bridge capacity before a large campus
===============================================

Decision
--------

Does serving inference demand at existing 20-30 MW facilities create enough
incremental value to pay for retrofit, leases, energy and migration to a later
campus? This case compares the **same demand, hardware budget, horizon and
eventual campus tranche** across three committed strategies:

* Wait for the campus, with no interim cloud fallback.
* Lease one 25 MW facility, then migrate its active hardware.
* Lease three facilities of 20, 25 and 30 MW, then migrate their active hardware.

The model screens independently deployable inference replicas. Multiple sites
do not become a single connected training cluster. MW are electrical capacity,
not tokens per second or measured useful work. This complements the generation
and storage analysis in :doc:`speed_to_power` by modeling **interim site leases,
workload eligibility and transition obligations**.

Run and replay
--------------

.. code-block:: bash

   python -m datacenter_simulator.analysis.bridge_capacity --output outputs/bridge-capacity
   # Edit the exported JSON and repeat the same calculation:
   python -m datacenter_simulator.analysis.bridge_capacity \
     --inputs outputs/bridge-capacity/inputs.json --output outputs/bridge-replay

Open the :download:`offline interactive report
</_static/lab/bridge-capacity/bridge-capacity.html>` or the
:doc:`runnable gallery example <../gallery/analysis/plot_bridge_capacity>`.
No account, API key, GPU or network request is required to run the example.

The export contains versioned ``inputs.json``, ``comparison.csv``,
``monthly.csv``, ``sites.csv``, ``sensitivity.csv``, ``delay_thresholds.csv``,
``sources.json`` and a manifest with the input SHA-256. The monthly ledger
retains service, unserved demand, energy, each cost category, discount factors
and terminal commitments. Site exclusions retain their contractual costs.

News and evidence boundaries
----------------------------

The `December 3, 2026 Digest article
<https://www.datacenterdigest.net/openai-and-anthropic-seek-20-30-mw-data-centers-while-gigawatt-campuses-lag/>`_
summarizes `September 22 reporting by Tom's Hardware
<https://www.tomshardware.com/tech-industry/data-centers/openai-and-anthropic-are-reportedly-seeking-out-smaller-data-center-deals-to-meet-current-demand-20-30-mw-facilities-to-provide-capacity-as-mega-structures-undergo-construction>`_,
which attributes the potential transactions to a September 18 CNBC report.
These are reported discussions, not verified signed leases or operating sites.
The reported **20-30 MW electrical boundary is unspecified**. Interpreting the
fictional sites as facility import limits is an explicit modeling choice.

Primary sources establish the broader context:

* `OpenAI's April 29 infrastructure statement
  <https://openai.com/index/building-the-compute-infrastructure-for-the-intelligence-age/>`_
  describes infrastructure commitments and dependencies on power, land,
  transmission, permits and partner readiness. Commitments are not operating MW.
* `OpenAI's August 17 PORTS-Pike announcement
  <https://openai.com/index/openai-joins-ports-pike-project/>`_
  describes an approximately 8 GW-IT agreement with phased delivery and an
  expected buildout through 2032. The fictional campus below is not PORTS-Pike.
* `Anthropic's April 20 Amazon announcement
  <https://www.anthropic.com/news/anthropic-amazon-compute>`_
  describes staged capacity and inference expansion. It does not confirm the
  small-site transactions or provide prices for this case.

**Every numerical model input is synthetic and user-replaceable.** No source
provides the preset's PUE, usable rack/cooling capacity, lease terms, energy
tariffs, readiness dates, latency or contribution. No financial amount from a
bundled GPU-services agreement is converted into facility CAPEX or rent.

Illustrative inputs and result
------------------------------

The common horizon is 60 fixed 730-hour months. Demand and the hardware budget
are each 60 MW IT. Replicas require 1 MW IT each. The campus is a **leased
60 MW IT allocation**, available at month 30 with PUE 1.15, a USD 6 million
monthly lease and USD 0.07/kWh facility energy. The economics of the remainder
of a large campus are outside the comparison.

.. list-table:: Synthetic bridge sites
   :header-rows: 1
   :widths: 23 25 25 27

   * - Input
     - Site A
     - Site B
     - Site C
   * - Facility import limit
     - 20 MW
     - 25 MW
     - 30 MW
   * - PUE
     - 1.25
     - 1.25
     - 1.25
   * - Usable IT capacity
     - 16 MW
     - 20 MW
     - 24 MW
   * - First ready month
     - 3
     - 6
     - 9
   * - Retrofit paid at decision
     - USD 10 million
     - USD 12.5 million
     - USD 15 million
   * - Monthly lease / network
     - USD 2m / 0.1m
     - USD 2.5m / 0.125m
     - USD 3m / 0.15m

All three leases start at month 0 with a 36-month minimum term. Facility
electricity costs USD 0.09/kWh. The synthetic network latency limit is 35 ms;
the site assumptions are 18, 22 and 28 ms. Migration takes one model month and
costs USD 150 per migrated IT kW. The annual discount rate is 10%.

The assumed contribution is USD 0.45 per served IT kWh **after service-linked
non-facility costs and before modeled facility costs**. This is a user-supplied
service cash-value proxy, not a quoted GPU rental rate. Fixed compute capital is
assumed identical and cancels. Different idle commitments, procurement timing
or hardware refresh need separate cash-flow analysis. Accounting depreciation
is not an additional cash expense in this model. Reported NPV is the value
of the incremental facility decision, not a full-project investment valuation.

.. list-table:: Default result; illustrative USD
   :header-rows: 1
   :widths: 28 24 24 24

   * - Metric
     - Wait
     - Single 25 MW site
     - Three sites
   * - First service month
     - 30
     - 6
     - 3
   * - Additional IT MWh vs wait
     - 0
     - 335,800
     - 989,880
   * - Incremental NPV
     - 0
     - +USD 1.327 million
     - -USD 1.301 million
   * - Break-even contribution
     - Not applicable
     - USD 0.445449/IT kWh
     - USD 0.451514/IT kWh

More early capacity does not automatically improve the financial outcome.
The portfolio serves more demand but its additional commitments outweigh that
value under these assumptions. The single site provides 350,400 IT MWh before
the campus opens, then loses 14,600 IT MWh relative to waiting during migration,
leaving 335,800 additional IT MWh over the common horizon.

At the default contribution, scanning integer campus dates from month 0 to 60
first gives nonnegative incremental value at **month 30** for the single site
and **month 31** for the portfolio. These are first tested crossings, not a
claim of monotonicity or an estimated real-world delay. Lower demand and
earlier campus delivery can make both bridges unattractive.

Physical accounting
-------------------

For site :math:`s`, facility import :math:`P_s`, cooling IT limit :math:`C_s`,
rack IT limit :math:`R_s` and replica size :math:`q`, usable IT capacity is:

.. math::

   U_s = q\left\lfloor\frac{\min(P_s/\mathrm{PUE}_s,C_s,R_s)}q\right\rfloor.

Readiness is the latest power, retrofit, network, GPU, permit and lease-start
month. Region/data-residency and latency are explicit Boolean/threshold
eligibility checks supplied by the user; no geographic, legal or network
performance assessment is inferred. A full replica must fit at one site.
``gpu_ready_month`` is deployment readiness at that particular bridge site;
the common hardware pool is assumed available when the campus opens, except
units in transit. This is not a global GPU manufacturing or delivery schedule.

Each month, free hardware is allocated to ready eligible sites in the declared
strategy order. Hardware stays at its first bridge site until campus migration;
it cannot silently move to a later site. Demand and the common hardware budget
bound total allocation. Fractional demand below a complete replica remains
unserved. The fixed demand represents continuous full-power service, without
an independent utilization or idle-power curve.

At campus readiness, active bridge hardware stops service for the specified
migration period. Previously unused hardware can serve the campus immediately.
No hardware is counted simultaneously at the bridge and campus. All bridges
close at this transition, even if the campus slice cannot serve all demand.
This fixed migration policy is visible, not optimized.

For allocations :math:`A_{s,m}` and :math:`A_{c,m}` and month-hours :math:`h`:

.. math::

   E^{IT}_m &= h\left(\sum_s A_{s,m}+A_{c,m}\right),\\
   E^{facility}_m &= h\left(\sum_s A_{s,m}\mathrm{PUE}_s
                             +A_{c,m}\mathrm{PUE}_c\right).

These energies are MWh. Multiplication by 1,000 converts to kWh for tariffs
and contribution. Unserved demand is retained explicitly. There is no
standby facility consumption at zero dispatched load; add measured idle power
in a more detailed energy model when that cost is material.

Cash flow, commitments and break-even
-------------------------------------

Retrofit and any common campus upfront payment occur at decision time zero.
Operating-period cash flow is paid at the end of each month. Site rent and
network costs run from lease start until the later of minimum-term completion
or bridge closure. They continue during retrofit and after migration when
contractually due, even if a selected site fails eligibility. A selected site
represents a committed contract, not a free unexercised option.

The effective discount factor for occupancy month :math:`m` is
:math:`d_m=(1+r)^{-(m+1)/12}`. With net service-value input :math:`v`, initial
cost :math:`C_0`, facility/transition operating cost :math:`C_m`, and minimum
contract commitments after horizon :math:`H` valued as :math:`T_H` at that
horizon:

.. math::

   NPV = -C_0 + \sum_{m=0}^{H-1}d_m
          (1000vE^{IT}_m-C_m) - (1+r)^{-H/12}T_H.

The terminal liability is the discounted sum of unavoidable post-horizon
lease and network payments. It is not a continuation value and does not add
future revenue. In the exported ledger it is charged once in the last month;
upfront cost is a separate time-zero field. Common campus obligations beyond
the horizon are excluded equally from the incremental decision. No interest,
tax, inflation or salvage value is inferred.

Subtract the waiting strategy to obtain incremental NPV. For positive
additional discounted IT kWh :math:`\Delta Q`, the break-even contribution is
:math:`v^*=\Delta C/\Delta Q`, where :math:`\Delta C` includes all discounted
facility, retrofit, transition and terminal cost differences. If
:math:`\Delta Q\leq0`, the threshold is undefined and is not reported as zero.

Signed upfront premium headroom equals incremental NPV. Only a positive value
can support an **additional one-time payment at the decision date**, with all
other inputs fixed. It is not an affordable monthly rent increase or per-MW
lease premium. A negative result means the tested strategy already needs a
cost reduction or greater service value; clipping the affordable positive
payment to zero does not make that strategy acceptable.

Validation and scope
--------------------

Independent tests use hand-summed energy and cash flows, zero/positive discount
rates, exact break-even replay, all readiness gates, cooling/rack/replica
constraints, lease tails beyond the horizon, future-start commitments and
migration conservation. Negative, zero-demand and zero-delay outcomes remain
visible. Exported JSON reproduces the physical and financial ledgers.

This is a deterministic facility/procurement screen. It does not optimize the
portfolio, estimate uncertainty probabilities, predict tokens per second, prove
an uptime SLA, simulate outages, model detailed cooling/electrical transients,
or evaluate cloud fallback. It also does not model changing demand, geographic
demand allocation, migration overlap, inter-site egress charges separately from
the user-supplied migration cost, or differences in hardware lifetime. Apply
the relevant device, thermal, power and workload studies before treating any
candidate as a deployable engineering design.

See :doc:`../reference/bridge_capacity` for the reusable API.
