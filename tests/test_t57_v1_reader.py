"""T-57: the v1 readers keep refusing an `asrp-tetmesh/2` document (DESIGN 2.2: a v1 reader that ignored the ownership would embed
by coordinates and silently pick the wrong side of a coincident pair). The documents are the hand-sealed goldens of
tests/fixtures/t57 (tests/t57_support.py writes them independently of the product).
"""

import json

import pytest
import t57_support as s

from asrp_core import build_mesh, tetmesh
from asrp_core.revision_store import RevisionError


@pytest.mark.parametrize("name", ["split", "welded"])
def test_the_v1_loader_refuses_a_version_2_document(name):
    doc = s.golden(name)
    assert doc["format"] == tetmesh.FORMAT and doc["format_version"] == 2  # guard: the fixture is what the test says
    with pytest.raises(ValueError, match="version 2"):
        tetmesh.load(tetmesh.TetMeshDocument("golden", doc))


@pytest.mark.parametrize("name", ["split", "welded"])
def test_the_build_side_reader_refuses_it_as_an_unsupported_format(name):
    data = json.dumps(s.golden(name)).encode("utf-8")
    with pytest.raises(RevisionError) as err:
        build_mesh._archive_mesh(data, "blobs/x", "scene.json#/objects/0/preferred_tet", {"object_id": "x"})
    assert err.value.details["code"] == "unsupported_format"
    assert err.value.details["at"].endswith("#/format_version")


def test_the_generated_kind_is_not_a_v1_kind():
    assert "generated" not in tetmesh.KINDS and tetmesh.FORMAT_VERSION == 1
