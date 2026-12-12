"""Sphinx configuration; build the offline interactive lab alongside the gallery."""

import tomllib
from pathlib import Path

from sphinx_gallery.sorting import ExplicitOrder

from datacenter_simulator.analysis.acoustics import export_noise_study
from datacenter_simulator.analysis.bridge_capacity import export_bridge_capacity_study
from datacenter_simulator.analysis.cfd import export_cfd_study
from datacenter_simulator.analysis.continental_capacity import export_capacity_study
from datacenter_simulator.analysis.design import export_design_study
from datacenter_simulator.analysis.engineering import export_engineering_study
from datacenter_simulator.analysis.faraday import export_faraday_study
from datacenter_simulator.analysis.infrastructure import export_infrastructure_study
from datacenter_simulator.analysis.japan_power_siting import export_japan_power_siting_study
from datacenter_simulator.analysis.power_architecture import export_power_architecture_study
from datacenter_simulator.analysis.power_quality import export_power_quality_study
from datacenter_simulator.analysis.scada import export_scada_model
from datacenter_simulator.analysis.site_selection import export_siting_study
from datacenter_simulator.analysis.speed_to_power import export_speed_power_study
from datacenter_simulator.analysis.telemetry import export_telemetry_study
from datacenter_simulator.analysis.wyoming import export_wyoming_study
from datacenter_simulator.cli import generate_reference

project = "Data Center Simulator"
author = "ASVA Consulting"
ROOT = Path(__file__).resolve().parents[1]
release = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
version = release
copyright = "2026, ASVA Consulting TFE SL"
extensions = [
    "sphinx.ext.autodoc",
    "sphinx.ext.autosummary",
    "sphinx.ext.napoleon",
    "sphinx.ext.mathjax",
    "sphinx.ext.viewcode",
    "sphinx_gallery.gen_gallery",
]
html_theme = "pydata_sphinx_theme"
html_title = "Data Center Simulator"
html_show_sourcelink = False
html_theme_options = {
    "github_url": "https://github.com/julianascencio/datacenter-simulator",
    "use_edit_page_button": True,
    "show_toc_level": 2,
    "show_prev_next": False,
    "navbar_align": "left",
}
html_context = {
    "github_user": "julianascencio",
    "github_repo": "datacenter-simulator",
    "github_version": "main",
    "doc_path": "docs",
}
autosummary_generate = True
autodoc_typehints = "description"
autodoc_member_order = "bysource"
napoleon_google_docstring = True
napoleon_numpy_docstring = True
html_static_path = ["_static"]
html_css_files = ["datacenter.css"]
exclude_patterns = ["_build", "auto_examples"]
sphinx_gallery_conf = {
    "examples_dirs": str(ROOT / "examples"),
    "gallery_dirs": "gallery",
    "filename_pattern": r"plot_",
    "subsection_order": ExplicitOrder(
        [
            "../examples/methods",
            "../examples/connectors",
            "../examples/analysis",
            "../examples/gpu_lab",
        ]
    ),
    "within_subsection_order": "ExampleTitleSortKey",
    "download_all_examples": False,
    "abort_on_example_error": True,
    "remove_config_comments": True,
    "matplotlib_animations": False,
}
generate_reference(Path(__file__).parent / "_static" / "lab")

export_engineering_study(str(Path(__file__).parent / "_static" / "lab"))
export_wyoming_study(Path(__file__).parent / "_static" / "lab" / "wyoming")

export_infrastructure_study(Path(__file__).parent / "_static" / "lab" / "infrastructure")

export_scada_model(Path(__file__).parent / "_static" / "lab" / "scada")

export_telemetry_study(Path(__file__).parent / "_static" / "lab" / "telemetry")

export_design_study(Path(__file__).parent / "_static" / "lab" / "design")

export_cfd_study(Path(__file__).parent / "_static" / "lab" / "cfd", check_mesh=True)

export_noise_study(Path(__file__).parent / "_static" / "lab" / "noise")

export_power_architecture_study(Path(__file__).parent / "_static" / "lab" / "power")

export_faraday_study(Path(__file__).parent / "_static" / "lab" / "faraday")

export_power_quality_study(Path(__file__).parent / "_static" / "lab" / "power-quality")

export_speed_power_study(Path(__file__).parent / "_static" / "lab" / "speed-to-power")

export_bridge_capacity_study(Path(__file__).parent / "_static" / "lab" / "bridge-capacity")
export_capacity_study(Path(__file__).parent / "_static" / "lab" / "continental-capacity")
export_japan_power_siting_study(Path(__file__).parent / "_static" / "lab" / "japan-power-siting")
export_siting_study(Path(__file__).parent / "_static" / "lab" / "site-selection")
