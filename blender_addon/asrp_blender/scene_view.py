"""What the add-on knows of a published scene revision: the view the core prints, and the marks on the meshes built from it.

The add-on never reads a scene.json or a file of the store. It asks the core for `asrp scene import-v1` and
`asrp scene inspect` (a subprocess, like every other command), and builds meshes, landmark dots and the Physics setup
rows from the view that comes back (docs of ticket 009; the format is `asrp-scene-view/1`).

Every mesh built from a view carries marks on its datablock: the store id, the revision, the object id, the surface id,
the reference fingerprint and a per-point INT attribute `asrp_source_row` holding the row of the source surface. Objects
and attachments are reached by those marks, never by a Blender name, a display label or a vertex count. A mesh without
the marks (an old .blend) is never given them on the spot: it is opened again from a verified view.
"""

import json
import os
import subprocess

from .session import core_command

VIEW_FORMAT = "asrp-scene-view/1"
COORDINATES = {"length_unit": "mm", "up": "Z", "space": "world", "vertex_order": "source_rows_0_based"}
ROW_ATTR = "asrp_source_row"
MARK_STORE, MARK_REVISION, MARK_OBJECT = "asrp_store_id", "asrp_revision", "asrp_object_id"
MARK_SURFACE, MARK_REFERENCE, MARK_SCOPE = "asrp_surface_id", "asrp_reference_sha256", "asrp_order_scope"
CORE_TIMEOUT_S = 900
SOURCE_PHRASE = {"lab_setting": "measured in Ziva", "ours": "our value", "ziva_default": "Ziva default"}


# --- asking the core ----------------------------------------------------------------------------------------------------


def error_text(proc: subprocess.CompletedProcess) -> str:
    """The sentence of a failed command: the message of its JSON error object (code and place), else its last line."""
    lines = [x.strip() for x in proc.stderr.splitlines() if x.strip()]
    for line in reversed(lines):
        try:
            err = json.loads(line)
        except ValueError:
            continue
        if isinstance(err, dict) and isinstance(err.get("message"), str):
            at = f" ({err['at']})" if err.get("at") else ""
            return f"{err.get('code', 'error')}: {err['message']}{at}"
    return lines[-1] if lines else f"the command ended with exit code {proc.returncode} and printed nothing"


class CoreError(ValueError):
    """The core ran and refused, or did not finish; `code` is its error code (an English token), "" when there is none."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def error_code(proc: subprocess.CompletedProcess) -> str:
    for line in reversed([x.strip() for x in proc.stderr.splitlines() if x.strip()]):
        try:
            err = json.loads(line)
        except ValueError:
            continue
        if isinstance(err, dict) and isinstance(err.get("code"), str):
            return err["code"]
    return ""


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop a command and everything it started (uv, then the Python under it)."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        proc.kill()


def run_tree(cmd: list, timeout: float, env: dict | None = None) -> subprocess.CompletedProcess:
    """`subprocess.run` that, on a timeout, kills the whole process tree. (`run` kills only the first process: the Python that
    `uv run` started keeps the pipes open and the call then waits for it, measured with a child that hangs.) Raises TimeoutExpired."""
    kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True,
                            encoding="utf-8", errors="replace", env=env, **kw)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass  # something got out of the tree and holds the pipes: the caller still gets its error
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def run_core_json(*args: str, timeout: float = CORE_TIMEOUT_S) -> dict:
    """Run `asrp <args>` and return the one JSON object it printed. CoreError (a ValueError) with the core's message when it fails."""
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    try:
        proc = run_tree(core_command(*args), timeout, env)
    except subprocess.TimeoutExpired as exc:
        raise CoreError(f"The command asrp {args[0]} {args[1]} did not finish in {int(timeout)} s", "timeout") from exc
    if proc.returncode != 0:
        raise CoreError(error_text(proc), error_code(proc))
    try:
        out = json.loads(proc.stdout)
    except ValueError as exc:
        raise ValueError(f"The command printed something that is not JSON ({exc})") from exc
    if not isinstance(out, dict):
        raise ValueError("The command did not print a JSON object")
    return out


def import_v1(source: str, store: str, store_id: str | None = None) -> dict:
    """`asrp scene import-v1 <source> --store S`: {store_id, revision, event_id, warnings}."""
    args = ["scene", "import-v1", str(source), "--store", str(store)]
    if store_id:
        args += ["--expect-store-id", store_id]
    out = run_core_json(*args)
    if not isinstance(out.get("store_id"), str) or not isinstance(out.get("revision"), str):
        raise ValueError("The import did not say which store and revision it made")
    return out


def inspect(store: str, revision: str, store_id: str | None) -> dict:
    """`asrp scene inspect R --store S --expect-store-id U`, and a check that what came back is the view asked for."""
    args = ["scene", "inspect", revision, "--store", str(store)]
    if store_id:
        args += ["--expect-store-id", store_id]
    view = run_core_json(*args)
    if view.get("format") != VIEW_FORMAT:
        raise ValueError(f"The core printed a scene view of format {view.get('format')!r}, this add-on reads {VIEW_FORMAT!r}")
    if view.get("revision") != revision or (store_id and view.get("store_id") != store_id):
        raise ValueError("The scene view is not of the store and revision that were asked for")
    if view.get("coordinates") != COORDINATES:
        raise ValueError(f"The scene view's coordinates are {view.get('coordinates')!r}; the add-on draws mm, Z up, source row order")
    return view


# --- the view's parts ---------------------------------------------------------------------------------------------------


def checked_surface(surface: dict) -> tuple[list, list]:
    """(vertices, faces) of a view surface as tuples for from_pydata; ValueError when the view is not what the core promises."""
    vertices, faces = surface["vertices_mm"], surface["faces"]
    n = len(vertices)
    if n != surface["vertex_count"] or any(len(v) != 3 for v in vertices):
        raise ValueError(f"{surface['id']}: the vertex rows are not {surface['vertex_count']} triples")
    for face in faces:
        if len(face) < 3 or any(type(c) is not int or not 0 <= c < n for c in face):
            raise ValueError(f"{surface['id']}: a face names a vertex outside the {n} rows")
    return [tuple(v) for v in vertices], [tuple(f) for f in faces]


def legacy_key(object_id: str) -> str:
    """The v1 name of an object: its id without the kind ("tissue.lips" is "lips")."""
    return object_id.split(".", 1)[1]


def source_phrase(source) -> str:
    return SOURCE_PHRASE.get(source, "source not stated")


def parameters(view: dict, owner: str) -> dict:
    return {p["field"]: p for p in view["parameters"] if p["owner_id"] == owner}


def material_line(view: dict) -> str:
    """"Material: 12 kPa, 0.4 (measured in Ziva)" for the first soft tissue, from the view's parameter rows."""
    tissue = next((o for o in view["objects"] if o["role"] == "tissue"), None)
    try:
        rows = parameters(view, tissue["id"])
        e, nu = rows["material.E_mpa"], rows["material.nu"]
        where = {"lab_setting": "measured in Ziva", "ours": "our own values", "ziva_default": "Ziva's defaults"}.get(e["source"], "source not stated")
        return f"Material: {float(e['value']) * 1000:g} kPa, {float(nu['value']):g} ({where})"
    except (KeyError, TypeError, ValueError):
        return "Material: not readable from the scene"


def units_line(view: dict) -> str:
    """"Units: mm (1 scene unit = 0.962 mm)" from the view's scene parameters."""
    try:
        return f"Units: mm (1 scene unit = {float(parameters(view, 'scene')['units.mm_per_scene_unit']['value']):g} mm)"
    except (KeyError, TypeError, ValueError):
        return "Units: not readable from the scene"


def setup_rows(view: dict) -> dict:
    """The Physics setup section as the sentences the panel shows, one entry per tissue, bone and attachment, each with the
    id the highlight button carries; and the binding the scene keeps of what was opened (store, revision, per object the
    surface, fingerprint and row count, per attachment its source and participating rows), which a highlight checks the
    meshes against. The wording comes from the view's fields, not from names."""
    labels = {o["id"]: o["display_name"] for o in view["objects"]}
    drivers = {d["id"]: d["display_name"] for d in view["drivers"]}
    surfaces = {s["object_id"]: s for s in view["surfaces"]}
    edges = view["attachments"]
    used = {e["source_object_id"] for e in edges} | {e["target_object_id"] for e in edges}
    tissues, bones, atts = [], [], []
    for o in view["objects"]:
        if o["role"] == "tissue":
            rows = parameters(view, o["id"])
            e, nu, rho = rows["material.E_mpa"], rows["material.nu"], rows["material.density_t_per_mm3"]
            numbers = [f"{float(e['value']) * 1000:g} kPa", f"nu {float(nu['value']):g}", f"{float(rho['value']) * 1e12:g} kg/m3"]
            sources = [p["source"] for p in (e, nu, rho)]
            if len(set(sources)) == 1:
                material = f"{', '.join(numbers)} ({source_phrase(sources[0])})"
            else:
                material = ", ".join(f"{n} ({source_phrase(x)})" for n, x in zip(numbers, sources))
            model = "neo-Hookean" if all(p["editable"] for p in (e, nu, rho)) else "material"  # only a neo-Hookean tissue is editable
            tet = o["tet"]
            tissues.append({"id": o["id"], "name": labels[o["id"]], "line": f"{labels[o['id']]}: {tet['tets']} tets, {tet['kind']} mesh",
                            "material": f"{model}: {material}"})
        elif o["role"] == "bone":
            does = "fixed" if o["motion"] == "fixed" else f"follows {drivers.get(o['driver_id'], '?')}"
            if o["id"] not in used:
                does = f"display only ({does})"  # no attachment of the scene touches it
            bones.append({"id": o["id"], "name": labels[o["id"]], "line": f"{labels[o['id']]}: {does}"})
    pairs: dict = {}
    for e in edges:
        pairs.setdefault((e["source_object_id"], e["target_object_id"]), []).append(legacy_key(e["id"]).split("_"))
    for e in edges:
        k = e["stiffness"]
        if e["kind"] == "hard":
            how = "hard"
        else:
            # the per-volume stiffness of a "lab_setting" spring is Ziva's, the area rule that turns it into N/mm is ours
            phrase = "Ziva's stiffness, our area rule" if k["source"] == "lab_setting" else source_phrase(k["source"])
            how = f"{e['kind']} {float(k['value']):g} N/mm ({phrase})" if k.get("value") is not None else str(e["kind"])
        # two attachments between the same objects are told apart by the words of their own names that differ (left / right)
        same = pairs[(e["source_object_id"], e["target_object_id"])]
        common = set.intersection(*[set(x) for x in same])
        who = " ".join(w for w in legacy_key(e["id"]).split("_") if w not in common) if len(same) > 1 else ""
        atts.append({"id": e["id"], "name": e["display_name"],
                     "line": f"{labels[e['source_object_id']]} to {labels[e['target_object_id']]}{f' ({who})' if who else ''}: "
                             f"{len(e['participants'])} vertices, {how}"})
    # Ticket 012 replaces this binding by the saved `asrp_ref` and a new `scene inspect`. No machine path is kept in it.
    binding = {"store_id": view["store_id"], "revision": view["revision"],
               "objects": {oid: {"surface_id": s["id"], "reference_sha256": s["reference_sha256"], "vertex_count": s["vertex_count"]}
                           for oid, s in surfaces.items()},
               "attachments": {e["id"]: {"source_object_id": e["source_object_id"], "source_surface_id": e["source_surface_id"],
                                         "rows": [int(row) for row, _w in e["participants"]]} for e in edges}}
    return {"tissues": tissues, "bones": bones, "attachments": atts, "binding": binding}


# --- the marks, and finding an object by them --------------------------------------------------------------------------


def mark_mesh(mesh, view: dict, surface: dict) -> None:
    """Write the marks and the per-point row attribute onto a mesh made from `surface` of `view`."""
    mesh[MARK_STORE], mesh[MARK_REVISION] = view["store_id"], view["revision"]
    mesh[MARK_OBJECT], mesh[MARK_SURFACE] = surface["object_id"], surface["id"]
    mesh[MARK_REFERENCE] = surface["reference_sha256"]  # asrp_order_scope appears only when a result is attached
    attr = mesh.attributes.new(ROW_ATTR, "INT", "POINT")
    attr.data.foreach_set("value", list(range(len(mesh.vertices))))


def strip_marks(mesh) -> None:
    """Take the marks off a copy of a marked mesh (a highlight copy is not an instance of the object)."""
    for key in [k for k in mesh.keys() if k.startswith("asrp_")]:
        del mesh[key]


def marked_meshes(scene) -> list:
    """Every mesh object of the Blender Scene whose mesh carries an object mark."""
    return [o for o in scene.objects if o.type == "MESH" and o.data is not None and o.data.get(MARK_OBJECT) is not None]


def instances(scene, object_id: str) -> list:
    """The objects of this Blender Scene (and only this one) whose mesh is marked `object_id`."""
    return [o for o in marked_meshes(scene) if o.data.get(MARK_OBJECT) == object_id]


def verified_instance(scene, object_id: str, binding: dict):
    """The one object of this Scene that is `object_id` of the opened revision: marks equal to the open binding, the point
    attribute holding every row number, the vertex count of the surface. ValueError (and nothing changed) when there is none,
    two, or the one there is was not made from the opened revision."""
    entry = (binding.get("objects") or {}).get(object_id)
    if entry is None:
        raise ValueError(f"{object_id} is not an object of the open scene. Press Open asset again.")
    found = instances(scene, object_id)
    if not found:
        raise ValueError(f"{object_id} is not in this scene (deleted, or a mesh without its marks). Press Open asset again.")
    if len(found) > 1:
        raise ValueError(f"{len(found)} objects of this scene are {object_id}: {', '.join(o.name for o in found)}. "
                         "Delete the copies or press Open asset again.")
    obj = found[0]
    mesh = obj.data
    want = {MARK_STORE: binding["store_id"], MARK_REVISION: binding["revision"], MARK_SURFACE: entry["surface_id"],
            MARK_REFERENCE: entry["reference_sha256"]}
    wrong = [k for k, v in want.items() if mesh.get(k) != v]
    if wrong:
        raise ValueError(f"{obj.name} is marked for another scene or surface ({', '.join(wrong)}). Press Open asset again.")
    if obj.mode != "OBJECT":
        raise ValueError(f"{obj.name} is in {obj.mode.lower()} mode: its points are not final. Leave it first.")
    n = len(mesh.vertices)
    attr = mesh.attributes.get(ROW_ATTR)
    if n != entry["vertex_count"] or attr is None or attr.domain != "POINT" or attr.data_type != "INT":
        raise ValueError(f"{obj.name} no longer has the {entry['vertex_count']} marked rows of {object_id}. Press Open asset again.")
    rows = [0] * n
    attr.data.foreach_get("value", rows)
    if rows != list(range(n)):
        raise ValueError(f"The row numbers of {obj.name} are not the source rows. Press Open asset again.")
    return obj
