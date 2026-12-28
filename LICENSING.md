# Licensing scope

Copyright (c) 2026 ASVA Consulting TFE SL.

The original software and accompanying documentation are source-available under
ASVA Noncommercial Software License 1.0 (see LICENSE). Commercial use is not
permitted by that license. This is not an OSI-approved open-source license.

Dependencies, vendored code, datasets, imagery, papers, and other third-party
materials retain their original licenses, attribution, and access conditions.
The project license neither overrides those terms nor grants rights the company
does not hold. Preserve all existing third-party notices when redistributing.
The software license does not establish a new blanket license for retrieved data
or repository catalogues; consult their source-specific notices and permissions.

This licensing change does not revoke permissions validly granted for copies
previously distributed under another license. Existing releases and tags are
not rewritten or republished by this change.

New contributions must be submitted under the project license by someone with
authority to grant those rights. Identify third-party material and its license;
do not submit code whose terms conflict with the project license. Contributors
retain their copyrights unless a separate written agreement provides otherwise.

The published speed-to-power result subset in
`src/datacenter_simulator/data/speed_to_power_published.csv` originates from
Alex C. Newkirk's AI-Datacenter-Microgrid-Analysis repository and retains its MIT
terms. The full notice is in `speed_to_power_upstream_LICENSE.txt` alongside
the dataset; source commit, selection and checksums are in
`speed_to_power_sources.json`. The native integration code is original project
code under the project license. The paper itself is not redistributed.

The continental atlas uses public-domain Natural Earth populated places and
country outlines in `capacity_cities.csv` and `capacity_outlines.json`. See
[the source terms](https://www.naturalearthdata.com/about/terms-of-use/) and
`tools/prepare_capacity_geography.py` for the upstream revision and processing.
The forecast and operator references are linked in the documentation and
`hub_sources.json`. Their publications and maps are not bundled.
