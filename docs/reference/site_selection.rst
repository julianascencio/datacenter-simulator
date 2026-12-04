Site selection
==============

The workflow and evidence boundaries are in :doc:`../user_guide/site_selection`.

Models
------

.. automodule:: datacenter_simulator.models.site_selection
   :members:

Spatial and climate methods
---------------------------

.. automodule:: datacenter_simulator.methods.site_selection
   :members:

Ingestion, export and local server
----------------------------------

.. automodule:: datacenter_simulator.analysis.site_selection
   :members:

.. automodule:: datacenter_simulator.connectors.site_selection_bundle
   :members:

Country profile and demonstration
---------------------------------

.. automodule:: datacenter_simulator.use_cases.site_selection
   :members:

Display utilities
-----------------

.. automodule:: datacenter_simulator.utilities.site_selection
   :members:

Optional live connectors
------------------------

Install ``datacenter-simulator[site-selection]`` for network and raster adapters.
These source modules preserve source provenance and explicit coverage gaps:

* ``datacenter_simulator.connectors.site_selection_grid``: CNMC and REE demand access.
* ``datacenter_simulator.connectors.site_selection_land``: Catastro, MITECO and Natura 2000.
* ``datacenter_simulator.connectors.site_selection_edi``: local inventory and hourly weather.
* ``datacenter_simulator.connectors.site_selection_imagery``: optional Orbital PV and STAC.
* ``datacenter_simulator.connectors.site_selection_terrain``: bounded IGN terrain evidence.

Native EDI and Orbital PV runtime requirements can exceed the simulator's Python
minimum. Cached inputs and synthetic examples remain supported on Python 3.11.
