"""T-57 S2 (heavy tier): the fixture of the lab's 41 tissues, and that the generator under test is the product's.

The per-tissue reproduction of the S1 reference arrays (41 tissues x 2 modes, bit for bit) used to live here, calling
`tetgen.generate` directly on the S1 inputs. Since T-57 S5a the same digests (content, ownership, tips, counts, halvings)
are compared in tests/test_t57_real.py on the documents that the real `import-bundle` and `scene edit set_tet_mesh` store for
the demo bundle, together with the checks this file made (rows on the surface, positive volumes, bytes round trip), so each
real tissue is generated once per mode in the release level, there. The expected values are
`tests/fixtures/t57/lab_reference_digests.json`: digests and counts only, no lab coordinates (the lab's data never enter the repo).
"""

import subprocess
import sys

import pytest
import t57_support as s

pytest.importorskip("asrp_core.tetgen")
from asrp_core import tetgen  # noqa: E402

TABLE = s.lab_table()
GEOS = sorted((g for g in TABLE if g.startswith("zGeo")), key=lambda g: int(g[4:]))


def test_the_fixture_lists_all_41_tissues_with_both_modes():
    assert len(GEOS) == 41
    for g in GEOS:
        row = TABLE[g]
        assert {"split", "welded"} <= set(row) and row["vertex_count"] > 0 and row["face_count"] > 0
        assert row["split"]["tets"] > 0 and row["welded"]["tets"] > 0 and len(row["surface_reference_sha256"]) == 64


def test_the_entry_point_under_test_is_the_one_the_cli_will_use():
    """Cheap guard that this file's `tetgen.generate` is the product function and not a stand-in (a stub that returned fixed arrays
    would pass the digest tests only by being the reference; here it must come from src/)."""
    assert tetgen.__file__.replace("\\", "/").endswith("src/asrp_core/tetgen.py")
    assert subprocess.run([sys.executable, "-c", "import asrp_core.tetgen"], capture_output=True).returncode == 0
