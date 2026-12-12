"""The normalized scene manifest, its verified blob closure and its compact view."""

from uuid import uuid4

from asrp_core import revision_store as store
from asrp_core.revision_store import RevisionError, canonical, sha256
from asrp_core.scene_view import COORDINATES, reference_sha256
from asrp_core.solver_settings import MOTION_BETWEEN_FRAMES, MOVED, NEWMARK_RHOI

FORMAT = "asrp-scene/2"
REST = "asrp-rest-mesh/1"
WEIGHTS = "asrp-weights/1"
TET = "asrp-tetmesh/1"
TET_GENERATED = "asrp-tetmesh/2"  # a tissue mesh generated when the revision was published (ADR-64)
SKIN = "asrp-skin/1"
# what a display binding's `final` is laid on: the surface's `physics` layer, or its rest shape
BASES = ("physics", "rest")
MATERIAL_PARAMS = {"neo-Hookean": ("E_mpa", "nu", "density_t_per_mm3")}
ROLES = ("tissue", "skin", "bone", "anchor", "reference_only")
HANDLING = (
    "copied", "unit_converted", "asrp_setting", "legacy_exact", "filled_default", "empty_sparse",
    "not_exported", "unreadable", "not_applicable", "uninterpreted_map_slots", "unsupported_sliding",
    "unsupported_vertex_id", "unsupported_no_offset", "unsupported_material_layers", "source_only",
    "missing_body", "missing_fiber_direction",
)
KINDS = dict(objects="object", surfaces="surface", materials="material",
             attachments="attachment", fibers="fiber", drivers="driver")
OBJECT_KEYS = "id display_name role surface_id driver_id preferred_tet material_ids handling"
SURFACE_KEYS = "id object_id vertex_count face_count reference_sha256 mesh"
EDGE_KEYS = "id display_name source_surface_id target_object_id target_surface_id gradient handling"
MAP_KEYS = ("source_weights", "target_weights", "envelope_weights")
BLOCKING = {
    "mode": (lambda v: v == "sliding", "unsupported_sliding"),
    "correspondence": (lambda v: v == "vertexID", "unsupported_vertex_id"),
    "maintain_offset": (lambda v: v is False, "unsupported_no_offset"),
    "material_ids": (lambda v: len(v) > 1, "unsupported_material_layers"),
}


def blocking_reason(field, value):
    applies, reason = BLOCKING[field]
    return reason if applies(value) else None


def pointer(*parts):
    return "".join("/" + str(p).replace("~", "~0").replace("/", "~1") for p in parts)


def source(path, *parts, name=None):
    ref = dict(path=path, pointer=pointer(*parts) if parts else None)
    return ref if name is None else dict(ref, name=name)


def parameter(value, *sources, handling=("copied",)):
    return dict(value=value, source=list(sources), handling=list(handling))


def invalid(at, message="Invalid value", *, actual=None):
    raise RevisionError("invalid", message, at, actual=actual)


def require(condition, at, message="Invalid value", *, actual=None):
    if not condition:
        invalid(at, message, actual=actual)


def number(value):
    return type(value) in (float, int) and abs(value) <= 1.7976931348623157e308


def count(value):
    return type(value) is int and value >= 0


def digest(value):
    return isinstance(value, str) and bool(store.HEX64.fullmatch(value))


def closure_digest(files):
    return sha256("".join(f"{path}\t{sha256(data)}\n" for path, data in sorted(files.items())).encode("utf-8"))


def project(row, keys):
    return {key: row[key] for key in keys.split()}


def valid_channel(value):
    return isinstance(value, str) and bool(value) and value.isascii()


class Scene:
    def __init__(self, kind, origin_digest, coordinates):
        self.manifest = dict(format_version=FORMAT, origin=dict(kind=kind, sha256=origin_digest),
                             coordinates=dict(COORDINATES, **coordinates), source_to_id={}, display_bindings=[],
                             solver={}, session_defaults={}, simplifications=[], warnings=[], **{table: [] for table in KINDS})
        self.payloads = {}

    @property
    def warnings(self):
        return self.manifest["warnings"]

    def blobs(self):
        return self.payloads.items()

    def add(self, table, key, **row):
        identity = str(uuid4())
        self.manifest["source_to_id"][f"{KINDS[table]}/{key}"] = identity
        entity = dict(id=identity, **row)
        self.manifest[table].append(entity)
        return entity

    def blob(self, fmt, data):
        if not isinstance(data, bytes):
            data = canonical(data)
        key = sha256(data)
        self.payloads.setdefault(key, data)
        return dict(format=fmt, bytes=len(data), sha256=key)

    def surface(self, key, owner, vertices, faces, handling, *refs):
        return self.add("surfaces", key, object_id=owner, vertex_count=len(vertices), face_count=len(faces),
                        reference_sha256=reference_sha256(vertices, faces),
                        mesh=self.blob(REST, dict(vertices_mm=vertices, faces=faces)),
                        source=list(refs), handling=[handling])

    def weights(self, surface, ref, status, default=None, pairs=(), *, legacy=False):
        """A table that exists (`present`, or `empty_sparse` with no rows listed) is stored dense: rows it does not
        list take `default`. That is the sparse rule of the source (tools/ziva_machine_export.py `weight_maps`; a v1
        attachment lists only its nonzero rows and passes default 0.0)."""
        dense, defaulted, positive, gradient = None, 0, 0, False
        handling = [status]
        if status in ("present", "empty_sparse"):
            dense = [default] * surface["vertex_count"]
            for index, weight in pairs:
                dense[index] = weight
            defaulted = len(dense) - len(pairs)
            positive = sum(w > 0 for w in dense)
            gradient = any(0 < w < 1 for w in dense)
            codes = {"legacy_exact"} if legacy else set()
            if defaulted:
                codes.add("filled_default")
            if status == "empty_sparse":
                codes.add("empty_sparse")
            handling = [code for code in HANDLING if code in codes] or ["copied"]
        order = [i for i, _ in pairs] if legacy else None
        fingerprint = surface["reference_sha256"]
        blob = None if dense is None else self.blob(WEIGHTS, dict(
            weights=dense, legacy_order=order, reference_sha256=fingerprint))
        return dict(surface_id=surface["id"], reference_sha256=fingerprint, status=status,
                    blob=blob, default=default, listed_count=len(pairs), defaulted_count=defaulted,
                    positive_count=positive, source=[ref], handling=handling), gradient


def absent_map(surface_id, ref, status):
    return dict(surface_id=surface_id, status=status, blob=None, source=[ref], handling=[status])


def _keys(value, at, required, optional=()):
    require(isinstance(value, dict), at, "Expected an object")
    for key in value:
        require(key in required or key in optional, at + pointer(key), "Unknown field")
    for key in required:
        require(key in value, at + pointer(key), "Required field is absent")


def _shape(value, spec, at):
    """Closed records. A singleton list describes array items and None leaves a value unconstrained."""
    if isinstance(spec, dict):
        _keys(value, at, spec)
        for key, child in spec.items():
            _shape(value[key], child, at + pointer(key))
    elif isinstance(spec, list):
        require(isinstance(value, list), at, "Expected an array")
        for i, item in enumerate(value):
            _shape(item, spec[0], at + pointer(i))
    elif spec is not None:
        require(spec(value), at)


def _sources(refs):
    if not isinstance(refs, list) or not refs:
        return False
    for ref in refs:
        if not isinstance(ref, dict):
            return False
        if set(ref) == {"rule"} and isinstance(ref["rule"], str) and ref["rule"]:
            continue
        if (set(ref) - {"name"} != {"path", "pointer"} or not isinstance(ref["path"], str)
                or ("name" in ref and (not isinstance(ref["name"], str) or not ref["name"]))
                or (ref["pointer"] is not None
                    and (not isinstance(ref["pointer"], str) or not ref["pointer"].startswith("/")))):
            return False
        try:
            if store.logical_path(ref["path"]) != ref["path"]:
                return False
        except RevisionError:
            return False
    return True


def _handling(value):
    return isinstance(value, list) and bool(value) and value == [code for code in HANDLING if code in value]


def _row(keys, **fields):
    spec = dict.fromkeys(keys.split())
    return dict(spec, **fields)


def _one_of(*values):
    return lambda value: value in values


EVIDENCE = dict(source=_sources, handling=_handling)
PARAM = dict(value=None, **EVIDENCE)
BLOB = dict(format=None, bytes=count, sha256=digest)
SIDE_MAP = dict(surface_id=None, status=_one_of("not_exported", "unreadable", "not_applicable"),
                blob=_one_of(None), **EVIDENCE)
SOURCE_MAP = dict(surface_id=None, reference_sha256=digest, status=_one_of(
    "present", "empty_sparse", "not_exported", "unreadable"), blob=None, default=None,
    listed_count=count, defaulted_count=count, positive_count=count, **EVIDENCE)
ROW_SCHEMAS = dict(
    objects=_row(OBJECT_KEYS, role=_one_of(*ROLES), material_ids=[store.is_uuid4], fields=None, **EVIDENCE),
    surfaces=_row(SURFACE_KEYS, mesh=BLOB, vertex_count=count, face_count=count, reference_sha256=digest, **EVIDENCE),
    materials=dict(id=None, fields=None),
    attachments=_row(EDGE_KEYS, gradient=lambda value: type(value) is bool, fields=None,
                     source_weights=SOURCE_MAP, target_weights=SIDE_MAP, envelope_weights=SIDE_MAP, **EVIDENCE),
    fibers=_row("id display_name object_id", **EVIDENCE),
    drivers=_row("id display_name hinge blend", channel=valid_channel, absent_means_rest=PARAM),
)
FIELD_NAMES = {
    "objects": "enabled model_compression_resistance collisions tet_size_mm split_openings motion mass_t",
    "materials": "model E_mpa nu density_t_per_mm3 volume_conservation",
    "attachments": "kind mode correspondence maintain_offset K_n_per_mm3 stiffness_n_per_mm damping envelope",
    "solver": "analysis fps damping gravity_mm_per_s2",
    # what a session takes when its `--settings` file leaves a value out; no build reads it (card T-47 change 7)
    "session_defaults": " ".join(MOVED),
}


def _positive(value):
    return number(value) and value > 0


def _nonnegative(value):
    return number(value) and value >= 0


def _bool(value):
    return type(value) is bool


def _vec3(value):
    return isinstance(value, list) and len(value) == 3 and all(map(number, value))


VALUE_CHECKS = {
    "enabled": _bool, "collisions": _bool, "maintain_offset": _bool, "tet_size_mm": _positive, "split_openings": _bool,
    "model_compression_resistance": _nonnegative, "motion": _one_of("fixed", "prescribed"), "mass_t": _positive,
    "model": _one_of(*MATERIAL_PARAMS, "StVK", "BaraffWitkinZiva"), "E_mpa": _positive,
    "nu": lambda v: number(v) and 0 <= v < 0.5, "density_t_per_mm3": _positive, "volume_conservation": _nonnegative,
    "kind": _one_of("hard", "spring"), "mode": _one_of("fixed", "sliding"),
    "correspondence": _one_of("worldSpace", "vertexID"), "K_n_per_mm3": _nonnegative,
    "stiffness_n_per_mm": _positive, "damping": _nonnegative, "envelope": lambda v: number(v) and 0 <= v <= 1,
    "analysis": _one_of("dynamic"), "fps": _positive, "substeps_per_frame": lambda v: _positive(v) and v == int(v),
    "gravity_mm_per_s2": _vec3, "numerical_damping_rhoi": lambda v: number(v) and (v == NEWMARK_RHOI or 0 <= v <= 1),
    "motion_between_frames": _one_of(*MOTION_BETWEEN_FRAMES),
}


def _fields(fields, table, at, required=(), admit=True):
    _keys(fields, at, required, FIELD_NAMES[table].split())
    for key, value in fields.items():
        path = at + pointer(key)
        _shape(value, PARAM, path)
        absent = (value["value"] is None and (key in ("mass_t", "stiffness_n_per_mm")
                  or key in ("mode", "correspondence", "maintain_offset", "damping", "envelope")
                  and "not_applicable" in value["handling"]
                  or key == "envelope" and "unreadable" in value["handling"]))
        require(not admit or absent or VALUE_CHECKS[key](value["value"]), path + "/value")


def descriptors(manifest):
    for row in manifest["surfaces"]:
        yield row["mesh"]
    for row in manifest["objects"]:
        if row["preferred_tet"] is not None:
            yield row["preferred_tet"]["blob"]
    for row in manifest["attachments"]:
        if row["source_weights"]["blob"] is not None:
            yield row["source_weights"]["blob"]
    for row in manifest["display_bindings"]:
        yield row["blob"]


def _blob(value, fmt, at, *others):
    _shape(value, BLOB, at)
    if value["format"] != fmt and value["format"] not in others:
        raise RevisionError("unsupported_format", "Unexpected blob format", at + "/format",
                            [fmt, *others] if others else fmt, value["format"])


def _link(value, rows, at, *, nullable=False):
    if nullable and value is None:
        return None
    require(isinstance(value, str) and value in rows, at, "Unknown entity ID", actual=value)
    return rows[value]


def _source_key(table, row, capture):
    # Material and driver parameters already point to their original declaration or node.
    refs = (row["fields"]["E_mpa"] if table == "materials" else
            row["absent_means_rest"] if table == "drivers" else row)["source"]
    ref = refs[-1] if table == "surfaces" else refs[0]
    parts = (ref.get("pointer") or "").split("/")[1:]
    if not capture:
        if (ref.get("path") == "scene.json" and len(parts) >= 2 and parts[1].isascii()
                and parts[1].isdigit() and "name" in ref):
            return f"{parts[0]}/{ref['name']}"
    else:
        offset = int(table in ("objects", "surfaces"))
        if len(parts) > offset and (not offset or parts[0] == "geos"):
            return parts[offset].replace("~1", "/").replace("~0", "~")
    return None


def migrated_source_name(table, row):
    """Name of the v1 declaration that the migrated row came from, if any."""
    key = _source_key(table, row, capture=False)
    return None if key is None else key.partition("/")[2]


def validate(manifest, *, admit=True):
    """Check a manifest. `admit=False` is the read of a published revision (ADR-56): the record's own structure,
    links, source keys, blob descriptors and the handling reasons its view shows. The parameter value ranges run
    only when a revision is created, so a later, stricter range never makes an old revision unreadable."""
    at = "scene.json#"
    if isinstance(manifest, dict) and isinstance(manifest.get("solver"), dict):
        # First, so a revision from before the three session settings left `solver` is refused at that key.
        _keys(manifest["solver"], at + "/solver", (), FIELD_NAMES["solver"].split())
    if isinstance(manifest, dict) and "display_binding" in manifest:
        # ADR-62: the single binding became the list `display_bindings`; a revision with the old key is not read.
        invalid(at + "/display_binding", "The single display_binding key is no longer read; import the scene again")
    _keys(manifest, at, (*KINDS, "format_version", "origin", "coordinates", "source_to_id",
                         "display_bindings", "solver", "session_defaults", "simplifications", "warnings"))
    _shape(manifest["origin"], dict(kind=_one_of("ziva_static", "scene_v1"), sha256=digest), at + "/origin")
    capture = manifest["origin"]["kind"] == "ziva_static"
    coord = manifest["coordinates"]
    scales = ("mm_per_scene_unit", "physics_length_scale")
    _keys(coord, at + "/coordinates", (*COORDINATES, *scales), ("axes_from_source",))
    for key, value in COORDINATES.items():
        require(coord[key] == value, at + "/coordinates/" + key)
    for key in scales:
        _shape(coord[key], PARAM, at + "/coordinates/" + key)
        require(not admit or number(coord[key]["value"]) and coord[key]["value"] > 0,
                at + "/coordinates/" + key + "/value")
    if "axes_from_source" in coord:
        require(isinstance(coord["axes_from_source"], str), at + "/coordinates/axes_from_source")
    _fields(manifest["solver"], "solver", at + "/solver", admit=admit)
    _fields(manifest["session_defaults"], "session_defaults", at + "/session_defaults", admit=admit)
    if capture:
        _keys(manifest["solver"], at + "/solver", (), ("fps", "damping"))
        _keys(manifest["session_defaults"], at + "/session_defaults", (), ("substeps_per_frame",))
    for key in ("simplifications", "warnings"):
        _shape(manifest[key], [lambda value: isinstance(value, str)], at + "/" + key)
    require(manifest["warnings"] == sorted(set(manifest["warnings"])), at + "/warnings")

    all_ids, tables = {}, {}
    for table, kind in KINDS.items():
        base = at + "/" + table
        rows = manifest[table]
        require(isinstance(rows, list), base)
        tables[table] = {}
        for i, row in enumerate(rows):
            path = base + pointer(i)
            _shape(row, ROW_SCHEMAS[table], path)
            identity = row["id"]
            require(store.is_uuid4(identity) and identity not in all_ids, path + "/id")
            if "display_name" in row:
                require(isinstance(row["display_name"], str) and bool(row["display_name"]), path + "/display_name")
            tables[table][identity] = row
            all_ids[identity] = kind, table, row

    for i, row in enumerate(manifest["materials"]):
        _fields(row["fields"], "materials", at + pointer("materials", i, "fields"),
                ("model", "E_mpa", "nu", "density_t_per_mm3"), admit)

    ids = manifest["source_to_id"]
    require(isinstance(ids, dict), at + "/source_to_id")
    seen = set()
    for key, identity in ids.items():
        kind, _, name = key.partition("/")
        loc = at + "/source_to_id" + pointer(key)
        require(bool(name) and isinstance(identity, str) and identity in all_ids and identity not in seen, loc)
        actual_kind, table, row = all_ids[identity]
        require(actual_kind == kind and _source_key(table, row, capture) == name, loc)
        seen.add(identity)
    require(seen == set(all_ids), at + "/source_to_id", "Source keys must identify every entity once")

    objects, surfaces, materials, drivers = (tables[k] for k in ("objects", "surfaces", "materials", "drivers"))
    for i, row in enumerate(manifest["objects"]):
        path = at + pointer("objects", i)
        _fields(row["fields"], "objects", path + "/fields", admit=admit)
        surface = _link(row["surface_id"], surfaces, path + "/surface_id", nullable=row["role"] == "anchor")
        require((surface is None if row["role"] == "anchor" else surface["object_id"] == row["id"]),
                path + "/surface_id")
        _link(row["driver_id"], drivers, path + "/driver_id", nullable=row["role"] != "anchor")
        for j, identity in enumerate(row["material_ids"]):
            _link(identity, materials, path + pointer("material_ids", j))
        reason = blocking_reason("material_ids", row["material_ids"])
        require(reason is None or reason in row["handling"], path + "/handling")
        tet = row["preferred_tet"]
        if tet is not None:
            _shape(tet, dict(blob=BLOB, content_sha256=digest), path + "/preferred_tet")
            _blob(tet["blob"], TET, path + "/preferred_tet/blob", TET_GENERATED)
        if admit:
            _tet_fields(row, path)
    for i, row in enumerate(manifest["surfaces"]):
        path = at + pointer("surfaces", i)
        owner = _link(row["object_id"], objects, path + "/object_id")
        require(owner["surface_id"] == row["id"], path + "/object_id")
        _blob(row["mesh"], REST, path + "/mesh")
    for i, row in enumerate(manifest["attachments"]):
        path = at + pointer("attachments", i)
        stiffness = "K_n_per_mm3" if capture else "stiffness_n_per_mm"
        _fields(row["fields"], "attachments", path + "/fields",
                ("kind", "mode", "correspondence", "maintain_offset", "damping", "envelope", stiffness), admit)
        for field in ("mode", "correspondence", "maintain_offset"):
            param = row["fields"][field]
            reason = blocking_reason(field, param["value"])
            if reason is not None:
                require(reason in param["handling"], path + pointer("fields", field, "handling"))
                require(reason in row["handling"], path + "/handling")
        require(len(row["fields"]) == 7, path + "/fields/" + ("stiffness_n_per_mm" if capture else "K_n_per_mm3"))
        if admit and row["fields"]["kind"]["value"] == "spring":
            require(_positive(row["fields"][stiffness]["value"]), path + pointer("fields", stiffness, "value"))
        surface = _link(row["source_surface_id"], surfaces, path + "/source_surface_id")
        target = _link(row["target_object_id"], objects, path + "/target_object_id")
        require(row["target_surface_id"] == target["surface_id"], path + "/target_surface_id")
        for key, expected in zip(MAP_KEYS, (surface["id"], target["surface_id"], surface["id"]), strict=True):
            require(row[key]["surface_id"] == expected, path + pointer(key, "surface_id"))
        weights = row["source_weights"]
        path += "/source_weights"
        require(weights["reference_sha256"] == surface["reference_sha256"], path + "/reference_sha256")
        status = weights["status"]
        default = weights["default"]
        require(number(default) and 0 <= default <= 1 if status in ("present", "empty_sparse") else default is None,
                path + "/default")
        listed, filled, positive = (weights[k] for k in ("listed_count", "defaulted_count", "positive_count"))
        if status in ("present", "empty_sparse"):
            _blob(weights["blob"], WEIGHTS, path + "/blob")
            require((listed > 0) == (status == "present") and listed + filled == surface["vertex_count"],
                    path + "/listed_count")
            require(positive <= surface["vertex_count"], path + "/positive_count")
        else:
            require(weights["blob"] is None, path + "/blob")
            require((listed, filled, positive) == (0, 0, 0), path + "/listed_count")
    for i, row in enumerate(manifest["fibers"]):
        _link(row["object_id"], objects, at + pointer("fibers", i, "object_id"), nullable=True)
    channels = set()
    for i, row in enumerate(manifest["drivers"]):
        path = at + pointer("drivers", i)
        require(row["channel"] not in channels, path + "/channel", "Driver channel must be unique")
        channels.add(row["channel"])
        require(not admit or _bool(row["absent_means_rest"]["value"]), path + "/absent_means_rest/value")
        if row["hinge"] is not None:
            _shape(row["hinge"], dict(pivot_mm=PARAM, axis=PARAM), path + "/hinge")
            for field in ("pivot_mm", "axis"):
                require(not admit or _vec3(row["hinge"][field]["value"]), path + pointer("hinge", field, "value"))
        if row["blend"] is not None:
            _shape(row["blend"], dict(of=None, relative_to=None, factor=PARAM), path + "/blend")
            _link(row["blend"]["of"], drivers, path + "/blend/of")
            _link(row["blend"]["relative_to"], drivers, path + "/blend/relative_to", nullable=True)
            factor = row["blend"]["factor"]["value"]
            require(not admit or number(factor) and 0 <= factor <= 1, path + "/blend/factor/value")
    require(isinstance(manifest["display_bindings"], list), at + "/display_bindings", "Expected an array")
    bound = set()
    for i, binding in enumerate(manifest["display_bindings"]):
        path = at + pointer("display_bindings", i)
        _shape(binding, dict(surface_id=None, blob=BLOB, rest_positions_mm=PARAM, base=_one_of(*BASES), **EVIDENCE),
               path)
        _link(binding["surface_id"], surfaces, path + "/surface_id")
        require(binding["surface_id"] not in bound, path + "/surface_id", "A surface takes one display binding")
        bound.add(binding["surface_id"])
        _blob(binding["blob"], SKIN, path + "/blob")
        _shape(binding["rest_positions_mm"]["value"], [_vec3], path + "/rest_positions_mm/value")


def _tet_fields(row, path):
    """Creation rules of a generated tissue mesh that the manifest alone can check (P1-13). Whether the document agrees
    with the object needs the blob: scene_tet.check_creation does that, on import and on every edit."""
    fields, tet = row["fields"], row["preferred_tet"]
    if "split_openings" in fields:
        require(row["role"] == "tissue", path + "/fields/split_openings", "Only a tissue takes split_openings")
    if tet is not None and tet["blob"]["format"] == TET_GENERATED:
        for key in ("split_openings", "tet_size_mm"):
            require(key in fields, path + pointer("fields", key), f"A generated tet mesh needs the object's {key}")


def verified_blobs(root, manifest):
    validate(manifest, admit=False)
    return _verified_blobs(root, descriptors(manifest))


def _verified_blobs(root, blobs):
    checked = {}
    for desc in blobs:
        if desc["sha256"] not in checked:
            checked[desc["sha256"]] = desc["bytes"]
            yield desc["sha256"], store._read_blob(root, desc)
        elif checked[desc["sha256"]] != desc["bytes"]:
            raise RevisionError("invalid", "Blob length differs", root / "blobs" / desc["sha256"],
                                desc["bytes"], checked[desc["sha256"]])


def read_surface(root, surface, data):
    desc = surface["mesh"]
    at = str(root / "blobs" / desc["sha256"]) + "#"
    mesh = store.strict_json(data, at)
    _shape(mesh, dict(vertices_mm=[[number]], faces=[[count]]), at)
    vertices, faces = mesh["vertices_mm"], mesh["faces"]
    require(len(vertices) == surface["vertex_count"] and all(len(v) == 3 for v in vertices), at + "/vertices_mm")
    require(len(faces) == surface["face_count"] and all(
        len(f) >= 3 and len(set(f)) == len(f) and max(f) < len(vertices) for f in faces), at + "/faces")
    require(reference_sha256(vertices, faces) == surface["reference_sha256"], at, "Reference fingerprint differs")
    return mesh


def read_weights(data, surface, at):
    payload = store.strict_json(data, at)
    require(isinstance(payload, dict) and payload.get("reference_sha256") == surface["reference_sha256"],
            at, "Weights belong to another surface")
    _shape(payload, dict(weights=[lambda v: number(v) and 0 <= v <= 1], legacy_order=None,
                         reference_sha256=None), at)
    require(len(payload["weights"]) == surface["vertex_count"], at + "/weights")
    return payload["weights"], payload["legacy_order"]


def _object_view(row):
    """An object row of the summary; a tissue also shows its mesh switch and cell size (null when absent)."""
    out = project(row, OBJECT_KEYS)
    if row["role"] == "tissue":
        fields = row["fields"]
        out["tet_mesh"] = {key: fields[name]["value"] if name in fields else None
                           for key, name in (("split_openings", "split_openings"), ("cell_mm", "tet_size_mm"))}
    return out


def view(manifest, store_id, revision):
    edges = [dict(project(row, EDGE_KEYS), **{key: {k: v for k, v in row[key].items() if k != "source"}
                                            for key in MAP_KEYS}) for row in manifest["attachments"]]
    counts = {role: sum(row["role"] == role for row in manifest["objects"]) for role in ROLES}
    return dict(format="asrp-scene-view/2", source_format=FORMAT, store_id=store_id, revision=revision,
                coordinates=project(manifest["coordinates"], " ".join(COORDINATES)),
                counts=dict(counts, attachments=len(edges), gradient_attachments=sum(e["gradient"] for e in edges),
                            fibers=len(manifest["fibers"])),
                objects=[_object_view(row) for row in manifest["objects"]],
                materials=[dict(id=row["id"], model=row["fields"]["model"]["value"]) for row in manifest["materials"]],
                surfaces=[project(row, SURFACE_KEYS) for row in manifest["surfaces"]], attachments=edges,
                fibers=manifest["fibers"], drivers=[project(row, "id display_name channel") for row in manifest["drivers"]],
                warnings=manifest["warnings"])
