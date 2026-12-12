References and provenance
=================================

The architecture follows basic energy and network balances. The following
primary references inform the terminology, topology options and engineering
context; the package does not claim to reproduce a validated model from them.

* US Department of Energy / FEMP, **Best Practices Guide for Energy-Efficient
  Data Center Design**, 2024. IT demand, airflow, cooling, electrical systems,
  liquid cooling and heat recovery.
  `Guide and publication page <https://www.energy.gov/cmei/femp/articles/best-practices-guide-energy-efficient-data-center-design>`_.
* Open Compute Project, **Rack & Power** specifications and Open Rack V3
  contribution catalog. Context for 48 V rack distribution and evolving
  higher-voltage power architectures. No OCP compliance is asserted.
  `OCP Rack & Power <https://www.opencompute.org/projects/rack-and-power/>`_.
* US National Bureau of Standards, **Copper Wire Tables**, Circular 31, third
  edition. Copper resistivity and temperature coefficient; rounded constants
  are used by the cable convenience constructor.
  `NIST archival publication <https://nvlpubs.nist.gov/nistpubs/Legacy/circ/nbscircular31e3.pdf>`_.
* Plotly, **Interactive HTML export**. Self-contained interactive figures and
  browser visualization.
  `Official documentation <https://plotly.com/python/interactive-html-export/>`_.

The additional methods, actual data snapshots and optional solver comparisons
are documented in :doc:`research/engineering`.

Preset provenance
-------------------------

All rack ratings, efficiencies, cooling COPs, capture fractions, auxiliary
coefficients, capacities, geometry and hourly profiles in the reference use case
are **illustrative developer-selected assumptions**. They are neither measured
records nor specifications extracted from these references. Replace them with
traceable manufacturer or measurement data before evaluating a real facility.

Created by `ASVA Consulting <https://asvaconsulting.com>`_.
Contact: contacto@asvaconsulting.com.

GPU measurement and inference
-----------------------------

The :ref:`gpu-primary-sources` section records the reviewed official NVML API,
NVIDIA Python bindings, Zeus v0.16.0 and UCI/scikit-learn dataset provenance.
GPU gallery traces and performance curves are synthetic fixtures; hardware
measurements and facility calibration remain pending.

Synthetic infrastructure content
--------------------------------

The :doc:`equipment-content study <user_guide/infrastructure>` transcribes twelve
unverified image rates supplied by the user. The linked post was inaccessible;
no market-price verification or vendor-performance calibration is asserted.
The packaged evidence JSON records the source limitations, assumed denominator,
unpriced scope and primary DOE/FEMP/Eaton engineering context.


Development risk context
------------------------

Robinson Meyer, Heatmap, October 6, 2026: "Exclusive: Data Center Cancellations
Top $260 Billion in 2026". User-supplied excerpt; underlying proprietary records
not independently verified. Aggregate claims are context only, not probability
calibration. See :doc:`user_guide/development` for provenance and boundaries.

Unified facility telemetry
--------------------------

* InfluxData, **Unified Telemetry Strategy for Data Centers**, supplied four-page
  PDF excerpt. Page 3 motivates a shared time-series layer and the operator/supplier
  audiences; page 4 describes BMS, EPMS and DCIM responsibilities. The later
  contents entries are not available evidence. Filename, SHA-256 and page-level
  claims are in ``data/telemetry_evidence.json``; the PDF is not redistributed.
* InfluxData, **Data Center Telemetry in the AI Era**, 23 October 2026.
  Supplemental cross-layer and sampling motivation; vendor performance claims
  are not treated as calibration.
  `Official article <https://www.influxdata.com/blog/data-center-telemetry/>`_.
* InfluxData, **InfluxDB 3 Enterprise line protocol reference**.
  Typed serialization, escaping, point identity and duplicate-write limitations.
  `InfluxDB line protocol documentation <https://docs.influxdata.com/influxdb3/enterprise/reference/line-protocol/>`_.
* InfluxData, **The Telegraf data pipeline**. Context for buffering and delivery;
  scalar-observation sizing here is not a Telegraf metric-throughput benchmark.
  `Telegraf pipeline documentation <https://docs.influxdata.com/telegraf/v1/concepts/data-pipeline/>`_.

Sources reviewed 13 November 2026. The :doc:`telemetry guide <user_guide/telemetry>`
documents independent engineering extensions, equations, financial assumptions
and missing source material. No vendor-specific device specifications, measured
savings or product prices are inferred from the excerpt.


E-STATCOM power-quality planning
--------------------------------

The :doc:`user_guide/power_quality` guide separates the user-supplied post's
reported PSCAD case from the synthetic planning model. Its source ledger
(``data/power_quality_sources.json``) records screenshot hashes, missing
validation evidence and primary Siemens Energy, IEC 61000-4-15 and IEEE
1453-2022 links. Manufacturer material motivates the architecture only;
voltage excursion is not Pst and no reproduction of the post is claimed.

Speed-to-power technoeconomics
------------------------------

* Newkirk, A. C., Gerber, D. L., Fuchs, E. R. H., Hubbard, A., Morgan, M. G.,
  Shehabi, A., Smith, S. J. and Samaras, C. (2026). **Speed-to-Power Dominates
  Energy Costs for AI Data Centers: Technoeconomic Analysis of Powering AI in
  the Continental United States**. `arXiv:2611.17098v1
  <https://arxiv.org/abs/2611.17098v1>`_, 12 November 2026. User-supplied
  80-page PDF including supplementary information; Figure 2, S1.1-S1.3.3,
  Eqs. 1-2 and S17-S18 are the core methodological sources.
* `Authors' public repository
  <https://github.com/acnewkirk/AI-Datacenter-Microgrid-Analysis>`_, commit
  ``729569fc32582ce4baa4426b5b025d073870f31a``. The 100,000-GPU subset of
  ``output_tables/lcoe_results.csv`` is packaged with checksums and its MIT
  license notice. Retrieved 16 November 2026. No upstream model code,
  trained pickle or paper PDF is redistributed.

See :doc:`user_guide/speed_to_power` for the knowledge-to-implementation mapping,
source result replay, native screening assumptions and unavailable fidelity.
Imported results are not observations or an independently re-executed study.

.. _anthropic-gas-sources:

Anthropic gas exposure
----------------------

* Better Data Center Project, 16 November 2026. Source of the candidate sites,
  capacity range, regional and marginal factors and operating assumptions.
  `Case study <https://betterdatacenterproject.com/2026/11/16/how-ai-is-powered-a-breakdown-of-byop-and-grid-power/>`_
  and `public site workbook, tab 880500164 <https://docs.google.com/spreadsheets/d/1XSqa0lJFJs6pQcmcTlBwUqLsQBEtDybNhjEiFGj-vbE/edit?gid=880500164>`_.
* Anthropic, PBC, 17 November 2026. The filing describes fuel-cost pass-through
  at certain planned facilities on p. 43 and compute and infrastructure
  commitments under Contractual Obligations.
  `SEC Form S-1/A <https://www.sec.gov/Archives/edgar/data/2130357/000162828026074338/anthropicpbc-sx1ax3.htm>`_.
* Financial Times, 8 November 2026. Reporting on commitments for 1.7 GW of
  generators from OnePWR Solutions for $3.4 billion.
  `Equipment deal <https://www.ft.com/content/41bf5c6a-9735-4f1a-a8e3-2bcccad58ba0>`_.
* US EIA, Electric Power Annual 2024, table 8.1. The 2024 natural gas operating
  heat rate of 7,754 Btu/kWh supplies the grid-fuel conversion benchmark.
  `Final 2024 tables <https://www.eia.gov/electricity/annual/archive/2024/pdf/epa.pdf>`_.

.. _continental-evidence:

Continental data centre demand and locations
--------------------------------------------

Reviewed 12 December 2026 for :doc:`user_guide/continental_capacity`.

* Samuel Dempsey, EU Perspectives, 25 July 2026,
  `How many data centres does Europe actually need?
  <https://euperspectives.eu/2026/07/how-many-data-centres-europe-needs/>`_.
  The contrast between training and inference motivates different siting rules.
* McKinsey, 24 October 2024,
  `The role of power in unlocking the European AI revolution
  <https://www.mckinsey.com/industries/electric-power-and-natural-gas/our-insights/the-role-of-power-in-unlocking-the-european-ai-revolution>`_.
  Exhibit 1 and footnote 1 give the 35 GW reference and geography.
* McKinsey, 29 October 2024,
  `AI power
  <https://www.mckinsey.com/industries/technology-media-and-telecommunications/our-insights/ai-power-expanding-data-center-capacity-to-meet-growing-demand>`_,
  exhibit 1. The global range is 171 to 219 GW with a less likely 298 GW case.
* McKinsey Global Institute, 30 June 2026,
  `Colocation data centers
  <https://www.mckinsey.com/mgi/our-research/colocation-data-centers-the-infrastructure-race-behind-ai>`_.
  Use the 82 GW total and 44 GW AI in 2025 and the 2030 components
  of 62, 93 and 64 GW. Its two 2025 AI component figures do not reconcile
  to the 44 GW subtotal. The model splits that subtotal evenly by assumption.
* World Platinum Investment Council, 18 November 2026,
  `Platinum Quarterly Q3, slide 26
  <https://platinuminvestment.com/files/844758/WPIC_Platinum_Quarterly_Q3_2026_Presentation.pdf#page=26>`_.
  Regional market weights only. The slide combines several industry sources.
  Banco de España, `Data centres in Latin America, box 1
  <https://www.bde.es/f/webbe/SES/Secciones/Publicaciones/InformeEconomiaLatinoamericana/2026/S2/Files/EconomiaLatinoamericana_box1_022026_Ing.pdf#page=1>`_,
  supplies the Mexican share used for the Americas approximation.
* IEA, 16 November 2025, `European grid constraints
  <https://www.iea.org/commentaries/overcoming-energy-constraints-is-key-to-delivering-on-europe-s-data-centre-goals>`_,
  and `Energy and AI, figure 2.27
  <https://www.iea.org/files/dd7c2387-2f60-4b60-8c5f-6563b6aa1e4c/EnergyandAI.pdf#page=96>`_.
  Delay motivates a 20% shock to incremental connection budgets alone.
  Irish `CRU connection policy
  <https://www.cru.ie/en-ie/about-us/news/the-cru-publishes-its-decision-on-new-electricity-connection-policy-for-data-centres/>`_
  and `Singapore allocation process
  <https://www.edb.gov.sg/en/about-edb/media-releases-publications/four-data-centre-proposals-selected-as-part-of-second-data-centre.html>`_
  motivate conservative holds. No legal restriction or site capacity is inferred.
* Each hub points to a source through ``data/hub_sources.json``. Sources include
  the `Oracle <https://www.oracle.com/cloud/public-cloud-regions/>`_ and
  `Azure <https://learn.microsoft.com/en-us/azure/reliability/regions-list>`_
  region lists, operator directories and announcements. These establish
  market context only. For example, the
  `Sines developer <https://www.startcampus.pt/about-us>`_ describes a 1.2 GW
  campus and `Stargate Norway <https://openai.com/index/introducing-stargate-norway/>`_
  describes an initial 230 MW and a possible additional 290 MW. Neither
  number is a verified incremental utility commitment for a whole metro.
* Made with `Natural Earth <https://www.naturalearthdata.com/about/terms-of-use/>`_
  (public domain). The `populated places methodology
  <https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-populated-places/>`_
  explains the historical metro population estimates. The generation script
  pins the vector revision and records exclusions and simplification.
