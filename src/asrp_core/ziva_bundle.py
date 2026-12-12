"""Adopt the supported declarations from a sealed static Ziva export."""

from stat import S_ISREG

from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.asset import coords
from asrp_core.asset.coords import DEFAULT_MM_PER_SCENE_UNIT as MM
from asrp_core.asset.coords import PHYSICS_LENGTH_SCALE
from asrp_core.revision_store import RevisionError
from asrp_core.scene_v2 import invalid, number, parameter, pointer, require, source

ATTRS = "ziva_attributes.json"
MAPS = "ziva_maps.json"
MESHES = "ziva_meshes.json"
REPORT = "session_report.json"
BODIES = {"bone": ("zBone", "bone"), "cloth": ("zCloth", "skin"), "tissue": ("zTissue", "tissue")}
OUTPUTS = ("oGo", "oGeo")
INPUTS = ("iGo", "iGeo")


def _object(value, at):
    require(isinstance(value, dict), at, "Expected an object")
    return value


def _enum(value, allowed, at):
    require(value in allowed, at, "Unexpected label", actual=value)
    return value


def _scalar(value, at, *, low=0, high=None, positive=False):
    require(number(value) and (value > low if positive else value >= low) and (high is None or value <= high),
            at, "Number out of range", actual=value)
    return value


def _boolean(value, at):
    require(type(value) is bool, at, "Expected a boolean", actual=value)
    return value


def _integer(value, at):
    require(type(value) is int, at, "Expected an integer", actual=value)
    return value


def _sealed_path(path, at):
    try:
        safe = store.logical_path(path) == path
    except RevisionError:
        safe = False
    require(safe, at, "Expected a safe relative path")
    return path


class Capture:
    def __init__(self, root):
        self.root = root.resolve()
        seal = self._parse("seal.json", self._read("seal.json"))
        v2._keys(seal, "seal.json#", ("files",))
        entries = _object(seal["files"], "seal.json#/files")
        self.files, names = {}, set()
        for name, info in sorted(entries.items()):
            at = "seal.json#/files" + pointer(name)
            _sealed_path(name, at)
            require(name.casefold() not in names and name.casefold() != "seal.json", at, "Duplicate or self-sealed path")
            names.add(name.casefold())
            v2._keys(info, at, ("bytes", "sha256"))
            require(v2.count(info["bytes"]) and info["bytes"] > 0, at + "/bytes")
            require(v2.digest(info["sha256"]), at + "/sha256")
            data = self._read(name)
            store.verify_digest(data, info["sha256"], self.root / name)
            require(len(data) == info["bytes"], self.root / name, "Sealed file length differs", actual=len(data))
            self.files[name] = data
        lines = "".join(f"{name}\t{entry['sha256']}\n" for name, entry in sorted(entries.items()))
        self.sha256 = store.sha256(lines.encode("utf-8"))
        report = self.json(REPORT)
        # The scale MM (ADR-31) is defined for a scene authored in centimetres only.
        for key, want, what in (("format", "asrp-ziva-capture/2", "Expected a static capture"),
                                ("stage", "static", "Expected a static capture"),
                                ("linear_unit", "cm", "Expected a capture in centimetres")):
            if key not in report:
                invalid(REPORT + "#" + pointer(key), "Missing capture discriminator")
            if report[key] != want:
                raise RevisionError("unsupported_format", what, REPORT + "#" + pointer(key), want, report[key])
        self.attrs, self.maps = self.json(ATTRS), self.json(MAPS)

    def _read(self, name):
        path = store.resolved_under(self.root, name)
        try:
            require(S_ISREG(path.stat().st_mode), path, "Expected a regular file")
            return path.read_bytes()
        except FileNotFoundError as exc:
            raise RevisionError("missing", "File is missing", path) from exc

    @staticmethod
    def _parse(name, data):
        return _object(store.strict_json(data, name), name + "#")

    def member(self, name):
        if name not in self.files:
            if not store.resolved_under(self.root, name).exists():
                raise RevisionError("missing", "Required file is missing", self.root / name)
            raise RevisionError("missing", "Required seal entry is missing", "seal.json#/files" + pointer(name))
        return self.files[name]

    def json(self, name):
        return self._parse(name, self.member(name))

    def nodes(self):
        kinds = {}
        for name in sorted(self.attrs.keys() | self.maps.keys()):
            a, m = ATTRS + "#" + pointer(name), MAPS + "#" + pointer(name)
            attrs = _object(self.attrs.get(name), a)
            row = _object(self.maps.get(name), m)
            kind = attrs.get("type")
            require(isinstance(kind, str) and bool(kind), a + "/type")
            _object(attrs.get("attributes"), a + "/attributes")
            require(row.get("type") == kind, m + "/type")
            require(("weight_maps" in row) != ("error" in row), m, "Expected weight maps or an exporter error")
            if "error" in row:
                require(isinstance(row["error"], str) and bool(row["error"]), m + "/error")
            else:
                _object(row["weight_maps"], m + "/weight_maps")
            wires = _object(row.get("connections"), m + "/connections")
            for direction in ("in", "out"):
                at = m + pointer("connections", direction)
                require(isinstance(wires.get(direction), list), at)
                for i, pair in enumerate(wires[direction]):
                    require(isinstance(pair, list) and len(pair) == 2 and all(
                        isinstance(p, str) and all(p.partition(".")[::2]) for p in pair), at + pointer(i))
            kinds[name] = kind
        return kinds

    def incoming(self, name, ports, allowed, *, optional=False):
        base = MAPS + "#" + pointer(name, "connections", "in")
        found = None
        for i, (start, end) in enumerate(self.maps[name]["connections"]["in"]):
            if end.partition(".")[2] not in ports:
                continue
            node, _, port = start.partition(".")
            if optional and (found is not None or node not in allowed or port not in OUTPUTS
                             or end.partition(".")[0] != name):
                return None
            require(found is None and node in allowed and port in OUTPUTS and end.partition(".")[0] == name,
                    base + pointer(i), "Unexpected or repeated incoming wire")
            found = node
        require(found is not None or optional, base, "Required incoming wire is absent")
        return found

    def fields(self, node):
        return Attributes(node, self.attrs[node]["attributes"])

    def raw_edge(self, node):
        row = self.maps[node]
        return dict(attributes=self.attrs[node]["attributes"], connections_in=row["connections"]["in"],
                    source_weights=row.get("weight_maps", {}).get("0"), map_error=row.get("error"),
                    target_weights=None, envelope_weights=None)


class Attributes:
    def __init__(self, node, values):
        self.node, self.values = node, values

    def location(self, key):
        return ATTRS + "#" + pointer(self.node, "attributes", key)

    def get(self, key, check):
        return check(self.values.get(key), self.location(key))

    def param(self, key, check=_scalar, *, conversion=None):
        value = self.get(key, check)
        handling = ["copied"]
        if conversion is not None:
            value, handling = conversion(value), ["unit_converted"]
            require(number(value), self.location(key), "Converted value out of range")
        return parameter(value, source(ATTRS, self.node, "attributes", key), handling=handling)

    def exponential(self, key, divisor, *, positive):
        mantissa = self.get(key, _scalar)
        exp_key = key + "Exp"
        exponent = self.get(exp_key, _integer)
        try:
            value = mantissa * (10.0 ** exponent) / divisor if mantissa else 0.0
        except OverflowError:
            value = float("inf")
        _scalar(value, self.location(key), positive=positive)
        return parameter(value, *(source(ATTRS, self.node, "attributes", k) for k in (key, exp_key)),
                         handling=("unit_converted",))

    def optional(self, fields):
        return {name: self.param(key, check, conversion=conversion) for name, key, check, conversion in fields
                if key in self.values}


def _rest(data, name, geo, at):
    try:
        lines = data.decode("utf-8").splitlines()
    except UnicodeError as exc:
        raise RevisionError("invalid", "Expected UTF-8 OBJ", name) from exc
    vertices, faces = [], []
    for line in lines:
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        kind, *values = parts
        path = name + "#" + pointer("vertices" if kind == "v" else "faces",
                                     len(vertices) if kind == "v" else len(faces))
        if kind == "v":
            try:
                row = [float(v) for v in values]
            except ValueError:
                invalid(path, "Malformed OBJ vertex")
            require(len(row) == 3 and all(map(number, row)), path, "Expected three finite coordinates")
            vertices.append(row)
        elif kind == "f":
            face = []
            for i, value in enumerate(values):
                corner = path + pointer(i)
                try:
                    index = int(value) - 1
                except ValueError:
                    invalid(corner, "Expected a positive OBJ index", actual=value)
                require(index >= 0 and index not in face, corner, "Nonpositive or repeated face corner", actual=index + 1)
                face.append(index)
            require(len(face) >= 3, path, "A polygon needs three corners")
            faces.append(face)
        else:
            invalid(name, "Unexpected OBJ row", actual=kind)
    for key, rows in (("vertices", vertices), ("faces", faces)):
        require(v2.count(geo.get(key)) and len(rows) > 0 and geo[key] == len(rows), at + pointer(key),
                "OBJ count differs from the declared count", actual=geo.get(key))
    for i, face in enumerate(faces):
        for j, index in enumerate(face):
            require(index < len(vertices), name + "#" + pointer("faces", i, j), actual=index + 1)
    return coords.to_mm_zup(vertices, MM).tolist(), faces


def _geos(capture, scene, kinds):
    document = capture.json(MESHES)
    _integer(document.get("frame"), MESHES + "#/frame")
    rows = _object(document.get("geos"), MESHES + "#/geos")
    require(set(rows) == {n for n in kinds if kinds[n] == "zGeo"}, MESHES + "#/geos", "Geo inventory differs")
    objects, surfaces, owners, modes, files = {}, {}, {}, {}, set()
    for name, row in sorted(rows.items()):
        ref = source(MESHES, "geos", name)
        at = MESHES + "#" + ref["pointer"]
        _object(row, at)
        file = row.get("file")
        require(isinstance(file, str) and file.lower().endswith(".obj") and "/" not in file, at + "/file")
        _sealed_path(file, at + "/file")
        require(file.casefold() not in files, at + "/file", "OBJ already belongs to another geo")
        files.add(file.casefold())
        name_path = "ziva_meshes/" + file
        mesh_root = capture.root / "ziva_meshes"
        require(store.resolved_under(capture.root, name_path).is_relative_to(mesh_root), at + "/file",
                "Mesh resolves outside ziva_meshes")
        mode = capture.fields(name).get("mode__label", lambda value, path: _enum(value, tuple(BODIES), path))
        modes[name] = mode
        for key in ("body", "body_type", "scene_mesh"):
            require(key in row and (row[key] is None or isinstance(row[key], str)), at + pointer(key))
        body = row["body"]
        kind, role = BODIES[mode]
        if body is None:
            require(row["body_type"] is None, at + "/body_type")
            require(not any(start in (f"{name}.oGo", f"{name}.oGeo") and dst.partition(".")[2] in INPUTS
                            for n, t in kinds.items() if t in {b[0] for b in BODIES.values()}
                            for start, dst in capture.maps[n]["connections"]["in"]), at + "/body")
        else:
            require(kinds.get(body) == kind and body not in owners, at + "/body", "Wrong or duplicate body owner")
            require(row["body_type"] == kind, at + "/body_type")
            body_wires = [start for start, end in capture.maps[body]["connections"]["in"]
                          if end in (f"{body}.iGo", f"{body}.iGeo")]
            require(len(body_wires) == 1 and body_wires[0] in (f"{name}.oGo", f"{name}.oGeo"), at + "/body")
        vertices, faces = _rest(capture.member(name_path), name_path, row, at)
        obj = scene.add("objects", name, display_name=body or name, role=role if body else "reference_only",
                        surface_id=None, driver_id=None, preferred_tet=None, material_ids=[], fields={}, source=[ref],
                        handling=["copied"] if body else ["copied", "missing_body"])
        surface = scene.surface(name, obj["id"], vertices, faces, "unit_converted", source(name_path), ref)
        obj["surface_id"] = surface["id"]
        objects[name], surfaces[name] = obj, surface
        if body is not None:
            owners[body] = obj
    for name, kind in kinds.items():
        if kind in {b[0] for b in BODIES.values()}:
            require(name in owners, ATTRS + "#" + pointer(name), "Body has no geo")
    return objects, surfaces, owners, modes


def _positive(value, at):
    return _scalar(value, at, positive=True)


def _positive_int(value, at):
    return _integer(_positive(value, at), at)


def _poisson(value, at):
    _scalar(value, at)
    require(value < 0.5, at, actual=value)
    return value


def _materials(capture, scene, kinds, owners):
    tets, routes, body_tets = {}, {}, {}
    for name, kind in kinds.items():
        if kind == "zTet":
            body = capture.incoming(name, INPUTS, {n for n in owners if kinds[n] == "zTissue"})
            require(body not in body_tets, MAPS + "#" + pointer(name, "connections", "in"), "Multiple owned tets")
            tets[name], body_tets[body] = body, name
    mats = {n for n, k in kinds.items() if k == "zMaterial"}
    upstream = {n: capture.incoming(n, INPUTS, mats | tets.keys() | {b for b in owners if kinds[b] == "zCloth"})
                for n in sorted(mats)}
    for name in upstream:
        chain, node = [], name
        while node in mats:
            require(node not in chain, MAPS + "#" + pointer(node, "connections", "in"), "Cyclic material stack")
            chain.append(node)
            node = upstream[node]
        routes[name] = (tets.get(node, node), tuple(reversed(chain)))
    for name in sorted(routes, key=lambda n: routes[n][1]):
        body = routes[name][0]
        model = capture.fields(body).param("material__label",
                                          lambda v, p: _enum(v, ("StVK", "BaraffWitkinZiva"), p))
        attrs = capture.fields(name)
        density = attrs.param("massDensity", _positive, conversion=lambda v: v / 1e12)
        _positive(density["value"], attrs.location("massDensity"))
        material = scene.add("materials", name, fields=dict(
            model=model, E_mpa=attrs.exponential("youngsModulus", 1e6, positive=True),
            nu=attrs.param("poissonsRatio", _poisson),
            density_t_per_mm3=density,
            **attrs.optional((("volume_conservation", "volumeConservation", _scalar, None),))))
        owners[body]["material_ids"].append(material["id"])
    for body, obj in owners.items():
        attrs = capture.fields(body)
        obj["fields"].update(attrs.optional((("enabled", "enable", _boolean, None),
                                             ("collisions", "collisions", _boolean, None),
                                             ("model_compression_resistance", "compressionResistance", _scalar, None))))
        if body in body_tets:
            tet = capture.fields(body_tets[body])
            obj["fields"].update(tet.optional((("tet_size_mm", "tetSize", _positive, lambda v: v * MM),)))
            # The tissue's mesh is generated at publish (ADR-64): welded unless `scene edit set_tet_mesh` says split.
            # It stands in for the zTet node, so the source points there (the ADR-65 precedent).
            obj["fields"]["split_openings"] = parameter(False, source(ATTRS, body_tets[body], "attributes"),
                                                        handling=("asrp_setting",))
        if obj["role"] in ("skin", "tissue"):
            require(bool(obj["material_ids"]), ATTRS + "#" + pointer(body), "Soft body has no material")
        if reason := v2.blocking_reason("material_ids", obj["material_ids"]):
            obj["handling"].append(reason)
    return routes


def _weights(capture, scene, name, surface):
    row = capture.maps[name]
    slots = row.get("weight_maps", {})
    ref = source(MAPS, name, "error") if "error" in row else source(MAPS, name, "weight_maps", "0")
    if "0" not in slots:
        return scene.weights(surface, ref, "unreadable" if "error" in row else "not_exported")
    at = MAPS + "#" + ref["pointer"]
    table = _object(slots["0"], at)
    default = _scalar(table.get("default"), at + "/default", high=1)
    indices, values = table.get("indices"), table.get("values")
    require(isinstance(indices, list), at + "/indices")
    require(isinstance(values, list) and len(values) == len(indices), at + "/values")
    implicit = _boolean(table.get("implicit_default", False), at + "/implicit_default")
    require(not implicit or not indices, at + "/implicit_default")
    pairs, seen = [], set()
    for i, (index, weight) in enumerate(zip(indices, values, strict=True)):
        require(v2.count(index) and index < surface["vertex_count"] and index not in seen,
                at + pointer("indices", i), "Invalid or repeated source row", actual=index)
        seen.add(index)
        pairs.append((index, _scalar(weight, at + pointer("values", i), high=1)))
    return scene.weights(surface, ref, "present" if pairs else "empty_sparse", default, pairs)


def _attachment(capture, scene, name, objects, surfaces, modes):
    start = capture.incoming(name, ("iGeo1",), {g for g in objects if objects[g]["role"] in ("skin", "tissue")})
    end = capture.incoming(name, ("iGeo2",), {g for g in objects if g != start and (
        modes[g] == "bone" or objects[g]["role"] == "tissue")})
    origin, target = surfaces[start], surfaces[end]
    attrs = capture.fields(name)
    kind = attrs.param("isHard", _boolean)
    kind["value"] = "hard" if kind["value"] else "spring"
    fields = dict(
        kind=kind,
        mode=attrs.param("attachmentMode__label", lambda v, p: _enum(v, ("fixed", "sliding"), p)),
        correspondence=attrs.param("correspondence__label", lambda v, p: _enum(v, ("worldSpace", "vertexID"), p)),
        maintain_offset=attrs.param("maintainOffset", _boolean),
        K_n_per_mm3=attrs.exponential("stiffness", 1e9, positive=kind["value"] == "spring"),
        damping=attrs.param("damping"),
    )
    envelope = attrs.values.get("envelope")
    fields["envelope"] = (parameter(None, source(ATTRS, name, "attributes", "envelope"), handling=("unreadable",))
                          if isinstance(envelope, str) and envelope.startswith("unreadable: ") else
                          attrs.param("envelope", lambda value, at: _scalar(value, at, high=1)))
    weights, gradient = _weights(capture, scene, name, origin)
    maps = capture.maps[name]
    codes = {"copied"}
    for field in ("mode", "correspondence", "maintain_offset"):
        param = fields[field]
        if reason := v2.blocking_reason(field, param["value"]):
            param["handling"].append(reason)
            codes.add(reason)
    if maps.get("weight_maps", {}).keys() - {"0"}:
        codes.add("uninterpreted_map_slots")
    if objects[end]["role"] == "reference_only":
        codes.add("missing_body")
    ref = source(MAPS, name, "weight_maps")
    envelope_map = (v2.absent_map(origin["id"], source(MAPS, name, "error"), "unreadable") if "error" in maps
                    else v2.absent_map(origin["id"], ref, "not_exported"))
    scene.add("attachments", name, display_name=name, source_surface_id=origin["id"],
              target_object_id=objects[end]["id"], target_surface_id=target["id"], gradient=gradient, fields=fields,
              source=[source(MAPS, name, "connections", "in")], handling=[h for h in v2.HANDLING if h in codes],
              source_weights=weights, target_weights=v2.absent_map(target["id"], ref, "not_exported"),
              envelope_weights=envelope_map)


def adopt(root):
    capture = Capture(root)
    kinds = capture.nodes()
    rule = dict(rule="ADR-31/demo")
    scene = v2.Scene("ziva_static", capture.sha256, dict(
        mm_per_scene_unit=parameter(MM, rule, handling=("asrp_setting",)), axes_from_source=coords.AXES,
        physics_length_scale=parameter(PHYSICS_LENGTH_SCALE, rule, handling=("asrp_setting",))))
    objects, surfaces, owners, modes = _geos(capture, scene, kinds)
    routes = _materials(capture, scene, kinds, owners)
    solvers = [n for n in kinds if kinds[n] == "zSolver"]
    require(len(solvers) <= 1, ATTRS + "#", "Multiple solvers")
    if solvers:
        fields = capture.fields(solvers[0])
        scene.manifest["solver"] = fields.optional((
            ("fps", "framesPerSecond", _positive, None), ("damping", "massDamping", _scalar, None)))
        scene.manifest["session_defaults"] = fields.optional((("substeps_per_frame", "substeps", _positive_int, None),))
    for name, kind in kinds.items():
        if kind == "zAttachment":
            _attachment(capture, scene, name, objects, surfaces, modes)
        if kind == "zFiber":
            material = capture.incoming(name, INPUTS, routes, optional=True)
            owner = owners[routes[material][0]]["id"] if material is not None else None
            codes = ["source_only", "missing_fiber_direction"]
            if owner is None:
                codes.insert(1, "missing_body")
            scene.add("fibers", name, display_name=name, object_id=owner, handling=codes,
                      source=[source(ATTRS, name, "attributes"), source(MAPS, name)])
    v2.validate(scene.manifest)
    return scene
