import json
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from uuid import uuid4

from datacenter_simulator.workbench.engine import PRESETS, Scenario, parse_scenario, simulate_day
from datacenter_simulator.workbench.server import StudyStore


class FacilityWorkbenchTests(unittest.TestCase):
    def test_constant_load_matches_meter_and_import_totals(self) -> None:
        s = Scenario(
            racks=10,
            rack_kw=100,
            utilization_pct=100,
            profile="steady",
            pv_mw=0,
            battery_mw=0,
            battery_mwh=0,
        )
        run = simulate_day(s)
        summary = run["summary"]
        self.assertAlmostEqual(summary["it_mwh"], 24)
        self.assertAlmostEqual(summary["facility_mwh"], summary["grid_mwh"])
        self.assertAlmostEqual(summary["grid_cost_eur"], summary["grid_mwh"] * 120)
        self.assertAlmostEqual(summary["pue"], summary["facility_mwh"] / 24)
        self.assertAlmostEqual(
            summary["facility_mwh"], 24 + summary["cooling_mwh"] + summary["other_mwh"]
        )
        self.assertEqual(list(range(24)), [h["hour"] for h in run["hours"]])

    def test_all_presets_close_hourly_power_and_storage_balances(self) -> None:
        for scenario in PRESETS.values():
            with self.subTest(preset=scenario.name):
                result = simulate_day(scenario)
                previous = scenario.battery_mwh * 500
                for h in result["hours"]:
                    self.assertAlmostEqual(h["balance_error_kw"], 0)
                    self.assertAlmostEqual(
                        h["battery_energy_kwh"],
                        previous + 0.96 * h["charge_kw"] - h["discharge_kw"] / 0.96,
                    )
                    previous = h["battery_energy_kwh"]
                    self.assertGreaterEqual(previous, scenario.battery_mwh * 100 - 1e-8)
                    self.assertLessEqual(previous, scenario.battery_mwh * 950 + 1e-8)
                self.assertAlmostEqual(previous / 1000, result["summary"]["final_storage_mwh"])
                json.dumps(result, allow_nan=False)

    def test_supply_and_cooling_limits_are_independent(self) -> None:
        case = Scenario(pv_mw=0, battery_mw=0, battery_mwh=0, grid_mw=0)
        summary = simulate_day(case)["summary"]
        self.assertEqual(summary["grid_cost_eur"], 0)
        self.assertAlmostEqual(summary["unserved_mwh"], summary["facility_mwh"])
        self.assertTrue(summary["thermally_feasible"])
        summary = simulate_day(replace(case, grid_mw=100, cooling_mw_th=0.1))["summary"]
        self.assertTrue(summary["electrically_feasible"])
        self.assertGreater(summary["unmet_heat_mwh_th"], 0)

    def test_validation_precedes_simulation(self) -> None:
        inputs = asdict(Scenario())
        self.assertEqual(parse_scenario(inputs), Scenario())
        for key, invalid in (
            ("racks", True),
            ("grid_mw", float("nan")),
            ("battery_mw", 0),
            ("name", "a\nb"),
            ("profile", "unknown"),
            ("cooling", []),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                parse_scenario(inputs | {key: invalid})

    def test_saved_study_survives_reopen_and_retries(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "studies.sqlite3"
            ident = str(uuid4())
            result = simulate_day(PRESETS["edge"])
            receipt = StudyStore(path).save(ident, result)
            self.assertEqual(StudyStore(path).save(ident, result), receipt)
            self.assertEqual(StudyStore(path).get(ident)["result"], result)
            self.assertEqual(len(StudyStore(path).list()), 1)
            with self.assertRaises(FileExistsError):
                StudyStore(path).save(ident, simulate_day(PRESETS["inference"]))
