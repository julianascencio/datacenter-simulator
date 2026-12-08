"""Scalar electrical and thermal balance at the facility meter."""

from datacenter_simulator.methods.cooling import CoolingPlant
from datacenter_simulator.models.devices import finite, fraction


def infrastructure_balance(
    it_kw: float,
    plant: CoolingPlant,
    *,
    ambient_c: float,
    downstream_efficiency: float = 0.98,
    ups_efficiency: float = 0.97,
    main_efficiency: float = 0.99,
    auxiliary_kw: float = 0,
) -> dict[str, float]:
    """IT terminals <- distribution <- UPS <- main distribution <- utility meter.

    IT includes servers AND networking. Downstream distribution losses heat the
    hall; UPS/main losses and site auxiliaries dissipate outside the hall. The
    cooling plant sits outside the UPS branch. UPS protects IT only, not cooling.
    Power ratios are instantaneous, not measured annual PUE. Unmet cooling is
    reported rather than silently resizing the plant or claiming serviceability.
    """
    finite("it_kw", it_kw)
    finite("auxiliary_kw", auxiliary_kw)
    for name, value in (
        ("downstream_efficiency", downstream_efficiency),
        ("ups_efficiency", ups_efficiency),
        ("main_efficiency", main_efficiency),
    ):
        fraction(name, value, positive=True)
    ups_output = it_kw / downstream_efficiency
    ups_input = ups_output / ups_efficiency
    cooled = plant.evaluate(ups_output, ambient_c)
    before_main = ups_input + cooled.electric_kw + auxiliary_kw
    meter = before_main / main_efficiency
    return {
        "it_kw": it_kw,
        "distribution_loss_kw": ups_output - it_kw,
        "ups_output_kw": ups_output,
        "ups_input_kw": ups_input,
        "ups_loss_kw": ups_input - ups_output,
        "hall_heat_kw": ups_output,
        "liquid_heat_kw": cooled.liquid_heat_kw,
        "air_heat_kw": cooled.air_heat_kw,
        "cooling_kw": cooled.electric_kw,
        "compressor_kw": cooled.compressor_kw,
        "cooling_auxiliary_kw": cooled.auxiliaries_kw,
        "rejected_heat_kw": cooled.rejected_heat_kw,
        "unmet_heat_kw": cooled.unmet_heat_kw,
        "liquid_flow_kg_s": cooled.liquid_flow_kg_s,
        "air_flow_m3_s": cooled.air_flow_m3_s,
        "auxiliary_kw": auxiliary_kw,
        "main_loss_kw": meter - before_main,
        "facility_kw": meter,
        "instantaneous_pue": meter / it_kw if it_kw else float("nan"),
    }
