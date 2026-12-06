"""Freeze the input closure of a v1 scene without rewriting its declaration."""

import os
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from asrp_core import revision_store, tetmesh
from asrp_core.revision_store import (
    SCENE_NAME,
    RevisionError,
    read_regular,
    resolved_under,
    same_path,
    sha256,
    strict_json,
)

FORMAT = "asrp-v1-revision/1"
SCENE_FORMAT = "asrp-scene/1"
OBJ = ("reference_mesh", "obj")
TET = ("preferred_tet_mesh", "asrp-tetmesh/1")
SKIN = "landmark_binding"
RESERVED = frozenset({
    SCENE_NAME, "trajectory.json", "model.feb", "model.log", "model.xplt", "positions.txt",
    "cancel", "provenance.json", "provenance.json.tmp", "run_report.json", "physics", "final",
    "playback.json", "playback.pc2", "playback_final.pc2", "results.json", "results-required.json",
    "scene-binding.json", "job-binding.json",
})
ENTITY_GROUPS = (
    ("tissue", "soft_tissues"), ("bone", "bones"), ("anchor", "anchors"),
    ("driver", "drivers"), ("attachment", "attachments"),
)


def _blob(data: bytes, purpose: str, format_name: str) -> dict:
    return dict(purpose=purpose, format=format_name, bytes=len(data), sha256=sha256(data))


def logical_path(name: str) -> str:
    return revision_store.logical_path(name, RESERVED)


# Known v1 object keys, including optional fields that the legacy serializer may omit.
PARAM = dict.fromkeys(("value", "source", "note"))
FILE = dict.fromkeys(("path", "sha256"))
SOURCE = dict.fromkeys(("file", "sha256", "world_matrix"))
SCHEMA = {
    "format_version": None,
    "origin": dict.fromkeys(("asset", "export", "tool", "notes")),
    "units": dict(system=None, mm_per_scene_unit=PARAM, physics_length_scale=PARAM, axes_from_source=None),
    "soft_tissues": [dict(name=None, mesh=FILE, source_obj=SOURCE, tet_mesh=dict.fromkeys(("path", "content_sha256")),
                          material=dict(model=None, E_mpa=PARAM, nu=PARAM, density_t_per_mm3=PARAM))],
    "bones": [dict(name=None, mesh=FILE, source_obj=SOURCE, mass_t=PARAM, motion=None, driver=None)],
    "anchors": [dict.fromkeys(("name", "driver", "note"))],
    "drivers": [dict(name=None, hinge=dict.fromkeys(("pivot_mm", "axis", "source", "note")),
                     blend=dict(of=None, factor=PARAM, relative_to=None), absent_means_rest=None)],
    "attachments": [{"name": None, "from": None, "to": None, "kind": None, "stiffness": PARAM, "weights": None}],
    "landmarks": dict(names=None, rest_positions_mm=None, weights=FILE, note=None),
    "solver": dict(analysis=None, **dict.fromkeys(("fps", "substeps_per_frame", "damping", "gravity_mm_per_s2",
                                                 "numerical_damping_rhoi", "motion_between_frames"), PARAM)),
    "simplifications": None,
}


def _unknown_fields(value, schema, path=""):
    if isinstance(schema, dict) and isinstance(value, dict):
        for key, child in value.items():
            field = (f"{path}.{key}" if path else key) if key.isidentifier() else f"{path}[{key!r}]"
            if key in schema:
                yield from _unknown_fields(child, schema[key], field)
            else:
                yield f"{field}: unknown v1 field preserved"
    elif isinstance(schema, list) and isinstance(value, list):
        for index, child in enumerate(value):
            yield from _unknown_fields(child, schema[0], f"{path}[{index}]")


def _declaration_groups(tree, at) -> dict[str, list[dict]]:
    # These are the v1 manifest's inputs. The execution validator can evolve independently.
    if not isinstance(tree, dict):
        raise RevisionError("invalid", "Expected a v1 scene object", at)
    if "format_version" not in tree:
        raise RevisionError("invalid", "Missing v1 scene format_version", at)
    if tree["format_version"] != SCENE_FORMAT:
        raise RevisionError("unsupported_format", "Expected an asrp-scene/1 declaration", at,
                            SCENE_FORMAT, tree.get("format_version"))
    groups = {}
    for _, group in ENTITY_GROUPS:
        items = tree.get(group, [] if group == "anchors" else None)
        if not isinstance(items, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("name"), str) for item in items
        ):
            raise RevisionError("invalid", f"Expected a list of named entities in {group}", at)
        groups[group] = items
    return groups


def _dependencies(groups: dict[str, list[dict]], landmarks, at) -> dict:
    tissues = groups["soft_tissues"]
    refs = [(item, "mesh", OBJ) for item in (*tissues, *groups["bones"])]
    refs.extend((item, "tet_mesh", TET) for item in tissues)
    if landmarks is not None:
        refs.append((landmarks, "weights", (SKIN, "opaque-v1")))
    by_path = {}
    spelling = {}
    for item, field, role in refs:
        ref = item.get(field) if isinstance(item, dict) else None
        if not isinstance(ref, dict) or not isinstance(ref.get("path"), str):
            raise RevisionError("invalid", f"Expected a dependency path in {field}", at)
        name = ref["path"]
        path = logical_path(name)
        parts = path.split("/")
        for count in range(1, len(parts) + 1):
            prefix = "/".join(parts[:count])
            entry = (prefix, count == len(parts))
            if spelling.setdefault(prefix.casefold(), entry) != entry:
                raise RevisionError("invalid", f"Conflicting dependency path aliases for {prefix!r}", name)
        role_refs = by_path.setdefault(path, (role, []))
        if role_refs[0] != role:
            raise RevisionError("invalid", "A dependency is used in conflicting roles", name)
        role_refs[1].append(ref)
    return by_path


LABEL_MAX = 120
LABEL_FORBIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp"})


def valid_display_name(label) -> bool:
    """The one rule for an entity label: text, not blank, at most 120 characters, no control, format or
    line/paragraph separator character."""
    return (isinstance(label, str) and bool(label.strip()) and len(label) <= LABEL_MAX
            and not any(unicodedata.category(c) in LABEL_FORBIDDEN for c in label))


def _entities(groups: dict[str, list[dict]], labels: dict, at) -> list[dict]:
    entities = []
    identities = set()
    for kind, group in ENTITY_GROUPS:
        for item in groups[group]:
            name = item["name"]
            identity = f"{kind}.{name}"
            if identity in identities:
                raise RevisionError("invalid", "Duplicate entity ID", identity)
            identities.add(identity)
            surface = f"surface.{identity}.rest" if kind in ("tissue", "bone") else None
            label = labels.get(identity, name)
            if not valid_display_name(label):
                raise RevisionError("invalid", "Invalid entity display name", identity)
            entities.append(dict(id=identity, kind=kind, legacy_key=name, display_name=label, surface_id=surface))
    if labels.keys() - identities:
        raise RevisionError("invalid", "Display names refer to unknown entity IDs", at)
    return entities


def _verify_declared_digest(refs: list[dict], digest: str, path: str) -> None:
    for ref in refs:
        expected = ref.get("sha256")
        if not isinstance(expected, str):
            raise RevisionError("invalid", "Missing dependency SHA-256", path)
        if expected != digest:
            raise RevisionError("digest_mismatch", "SHA-256 differs", path, expected, digest)


@dataclass
class V1Revision:
    declaration: bytes
    files: dict[str, bytes]
    manifest: dict
    warnings: list[str]

    def blobs(self):
        yield self.manifest["scene"]["sha256"], self.declaration
        for row in self.manifest["files"]:
            yield row["blob"]["sha256"], self.files[row["path"]]

    def materialize(self, directory: Path) -> Path:
        """Write independent copies to a caller-owned, empty directory."""
        for name, data in ((SCENE_NAME, self.declaration), *self.files.items()):
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with path.open("xb", encoding=None) as stream:
                    stream.write(data)
            except FileExistsError as exc:
                raise RevisionError("invalid", "Materialized input would overwrite an existing file", path) from exc
        expected = 1 + len(self.files)
        actual = sum(path.is_file() for path in directory.rglob("*"))
        if actual != expected:
            raise RevisionError("invalid", "Materialized file count differs", directory, expected, actual)
        return directory / SCENE_NAME


def assemble_v1(declaration: bytes, read_files: Callable[[list[str]], dict[str, bytes]], at,
                *, display_names: dict[str, str] | None = None) -> V1Revision:
    """The revision of a v1 declaration and the files it refers to, in memory: manifest, entity table, closure and
    the declared digests, the same R an import gives. It does not run the v1 scene check and writes nothing; making a
    new revision (`freeze_v1`) adds that eligibility check, reading an archived one does not."""
    tree = strict_json(declaration, at)
    groups = _declaration_groups(tree, at)
    entities = _entities(groups, display_names or {}, at)
    dependencies = _dependencies(groups, tree.get("landmarks"), at)
    names = sorted(dependencies)
    files = read_files(names)
    rows = []
    for name in names:
        (purpose, format_name), refs = dependencies[name]
        data = files[name]
        descriptor = _blob(data, purpose, format_name)
        if purpose == TET[0]:
            header = strict_json(data, name)
            if (not isinstance(header, dict) or header.get("units") != "mm"
                    or header.get("up_axis") != "Z"):
                raise RevisionError("invalid", "Tet mesh must declare mm and Z up", name)
            if header.get("format") != tetmesh.FORMAT or header.get("format_version") != tetmesh.FORMAT_VERSION:
                raise RevisionError("unsupported_format", "Unknown tet mesh format", name, TET[1],
                                    [header.get("format"), header.get("format_version")])
        else:
            _verify_declared_digest(refs, descriptor["sha256"], name)
        if purpose == SKIN:
            try:
                binding = strict_json(data, name)
            except RevisionError:
                binding = None
            if isinstance(binding, dict) and binding.get("format") == "asrp-skin/1":
                descriptor["format"] = "asrp-skin/1"
        rows.append(dict(path=name, blob=descriptor))

    manifest = dict(format=FORMAT, scene=_blob(declaration, "scene_declaration", SCENE_FORMAT),
                    files=rows, entities=entities)
    return V1Revision(declaration, files, manifest, [])


def freeze_v1(declaration: bytes, read_files: Callable[[list[str]], dict[str, bytes]], at,
              *, display_names: dict[str, str] | None = None) -> V1Revision:
    """A new revision: `assemble_v1`, then today's v1 scene check on a private copy, whose warnings it keeps."""
    revision = assemble_v1(declaration, read_files, at, display_names=display_names)
    check_eligibility(revision, at)
    return revision


def check_eligibility(revision: V1Revision, at) -> None:
    from asrp_core import scene

    tree = strict_json(revision.declaration, at)
    with TemporaryDirectory(prefix="asrp-v1-", ignore_cleanup_errors=True) as private:
        root = Path(private)
        try:
            checked = scene.check(revision.materialize(root), reference_path=lambda ref: root / logical_path(ref))
        except (TypeError, OverflowError) as exc:
            raise RevisionError("invalid", f"Invalid v1 dependencies: {exc}", at) from exc
        if not checked.ok:
            message = "\n".join(checked.errors).replace(str(root) + os.sep, "")
            raise RevisionError("invalid", message, at)
    revision.warnings = sorted([*_unknown_fields(tree, SCHEMA), *checked.warnings])


def _check_blob_label(descriptor, purpose: str, at) -> None:
    if (not isinstance(descriptor, dict) or set(descriptor) != {"purpose", "format", "bytes", "sha256"}
            or descriptor["purpose"] != purpose or not isinstance(descriptor["format"], str)
            or not descriptor["format"]):
        raise RevisionError("invalid", f"Invalid blob descriptor for {purpose}", at)


def read_frozen_v1(manifest: dict, read_blob: Callable[[dict], bytes], at) -> V1Revision:
    scene_blob = manifest["scene"]
    _check_blob_label(scene_blob, "scene_declaration", at)
    declaration = read_blob(scene_blob)
    tree = strict_json(declaration, at)
    groups = _declaration_groups(tree, at)

    labels = {}
    for row in manifest["entities"]:
        if (not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in labels
                or "display_name" not in row):
            raise RevisionError("invalid", "Invalid revision entity entry", at)
        labels[row["id"]] = row["display_name"]
    if manifest["entities"] != _entities(groups, labels, at):
        raise RevisionError("invalid", "Revision entity table differs from the scene declaration", at)

    dependencies = _dependencies(groups, tree.get("landmarks"), at)
    paths = []
    for row in manifest["files"]:
        if not isinstance(row, dict) or set(row) != {"path", "blob"} or not isinstance(row["path"], str):
            raise RevisionError("invalid", "Invalid revision file entry", at)
        paths.append(row["path"])
    if paths != sorted(dependencies):
        raise RevisionError("invalid", "Revision file inventory differs from the scene declaration", at)

    files = {}
    for row in manifest["files"]:
        path, descriptor = row["path"], row["blob"]
        (purpose, _), refs = dependencies[path]
        _check_blob_label(descriptor, purpose, path)
        files[path] = read_blob(descriptor)
        if purpose != TET[0]:
            _verify_declared_digest(refs, descriptor["sha256"], path)
    return V1Revision(declaration, files, manifest, [])


def read_source(path: Path, *, check=True) -> tuple[Path, V1Revision]:
    source = path / SCENE_NAME if path.is_dir() else path
    root = source.parent.resolve()
    declaration = resolved_under(root, source.name)

    def read_files(names):
        targets = {name: resolved_under(root, name) for name in names}
        for name, target in targets.items():
            if same_path(target, declaration):
                raise RevisionError("invalid", "A dependency aliases the scene declaration", name)
        return {name: read_regular(root, target) for name, target in targets.items()}

    assemble = freeze_v1 if check else assemble_v1
    return root / source.name, assemble(read_regular(root, declaration), read_files, root / source.name)
