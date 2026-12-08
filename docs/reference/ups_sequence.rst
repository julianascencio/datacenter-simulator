:orphan:

UPS sequence replay
===================

``simulate_ups_sequence`` composes the existing finite ``Battery`` / ``dispatch``
energy accounting and protected-path allocator. ``UPSController.advance`` exposes
the same inventory authority for coupled electrical/thermal simulations. Source
points are piecewise constant, already accepted AC input capacities: generator
start, fuel and governor dynamics are supplied by another model (the trajectory
adapter is the integration boundary for generator work in issue #33).

States and electrical boundaries
--------------------------------

The replay distinguishes normal inverter operation, battery bridge, static bypass,
maintenance bypass and unavailable output. Utility return requires a continuous
qualification interval and declared synchronism acceptance. Source transfer and
retransfer delays are explicit; the battery supports the inverter during the
input gap. Declared output gaps apply to battery-path or bypass transitions.
A failed inverter may use an available bypass. Bypass has no battery path in this
model and cannot recharge storage; alternative hardware needs an explicit model.

Source input is AC kW. Rectifier efficiency converts it to the internal DC link.
The protected IT and selected auxiliary loads share the output kW/kVA envelope;
power factors are declared lagging values and aggregate P/Q is bounded. Inverter
losses and declared DC auxiliary consumption draw from the DC link. Battery
charge/discharge efficiencies then connect DC-link power to the one stored-energy
state. Recharge uses only source headroom after protected loads and losses, capped
by both the charger setting and battery charge capability.

External usable converter limits can be passed in ``UPSInput`` without importing
an unmerged converter implementation. A custom ``DistributionNetwork`` has one
UPS output source and explicitly routed protected loads. Source-to-load eligibility
and shared downstream capacity are evaluated before electrical service is counted.
Stored energy cannot bypass an open or isolated path.

``hold_up_s`` is a conservative, non-renewing service-interruption tolerance for
explicit output-transfer gaps, not another stored-energy source. Electrical
unserved energy remains in the accounting even within that tolerance. The replay
does not model capacitor charging or reset the tolerance after restoration. Use
zero unless a site/equipment declaration supports it. The finite UPS battery is
never reset or independently rearmed by any transition.

Time resolution and exported evidence
-------------------------------------

Exogenous source/state events, qualification, transfer completion, battery bounds
and hold-up expiry split the requested time step. Constant-power segment energy
is exact within floating point tolerance. Refining ``step_s`` preserves those
boundaries and energy for these declared piecewise constant inputs. No RMS/EMT
waveform-level transfer stability or protection selectivity is inferred.

Results include source draw, battery inventory and losses, per-load electrical
service and interruption, permitted paths, modes, transition reasons and an event
timeline. ``initial_energy_kwh`` accepts a previous dispatch's actual inventory.
Power/energy limits, including reserve limits supplied through the Battery
configuration, remain active throughout repeated interruptions and recovery.

Run ``python examples/methods/plot_ups_sequence.py`` offline. Focused independent
checks cover loss arithmetic, exact depletion, generator staged pickup,
qualification and input-limited recharge, a second outage, bypass modes,
shared kVA and broken distribution paths.

Evidence and limits
-------------------

NERC's large-load incident review motivates distinguishing lost utility demand
from interrupted IT service:
https://www.nerc.com/globalassets/our-work/reports/event-reports/incident_review_large_load_loss.pdf

Eaton's xStorage documentation is a product-specific example of islanding support
that does not imply UPS transfer performance:
https://www.eaton.com/us/en-us/catalog/energy-storage/xstorage-battery-energy-storage-system.html

The example settings are synthetic. They are neither universal transfer limits
nor evidence of certification, a safe operating duration, or a particular vendor's
performance.

.. automodule:: datacenter_simulator.methods.ups_sequence
   :members:
