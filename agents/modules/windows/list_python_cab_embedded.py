# Copyright (C) 2026 Checkmk GmbH - License: GNU General Public License v2
# This file is part of Checkmk (https://checkmk.com). It is subject to the terms and
# conditions defined in the file COPYING, which is part of this source code package.
"""Write the components python-3.cab brings along inside its packages

The output is read by //omd/dependency_management:list_dependencies.py as
python_cab_embedded.json.
"""

import argparse
import json
from pathlib import Path

from cabarchive import CabArchive  # type: ignore[attr-defined, import-not-found, unused-ignore]
from python_cab_embedded import embedded_components, normalized


def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cab", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    archive = CabArchive(args.cab.read_bytes())
    members = {normalized(name): bytes(archive[name].buf) for name in archive}
    args.out.write_text(
        json.dumps(
            [
                {
                    "purl": c.purl,
                    "license": c.license,
                    "cpe": c.cpe,
                    "paths": sorted(c.paths),
                }
                for c in embedded_components(members)
            ],
            indent=2,
        )
    )


if __name__ == "__main__":
    _main()
