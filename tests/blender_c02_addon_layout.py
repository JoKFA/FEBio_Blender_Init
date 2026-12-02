"""Run INSIDE Blender, headless (tests/test_c02_addon_layout.py starts it): T-44 ticket 018, the inventory of what the
add-on registers.

    blender --background --factory-startup --python-exit-code 1 --python tests/blender_c02_addon_layout.py -- <result.json>

It loads the add-on from blender_addon/ the way the other drivers do, registers it, and writes one JSON object:

    classes     every class the add-on gave to bpy.utils.register_class, taken from the registration call itself
                (not from a list the add-on keeps): operators with bl_idname, bl_label, options and every property
                (name, type, subtype, default, ...), panels with bl_idname, bl_label, bl_parent_id, options (so
                "closed by default" is in it), space, region, category, context; property groups and add-on
                preferences with their properties. Operators and the rest are sorted by bl_idname; the panels are
                a list in the order they were registered, which is the order Blender draws them in.
    properties  what registering added to every type of bpy.types (Scene, WindowManager, ...): name, type, subtype
                and, for a pointer or a collection, what it points to; found by comparing every type before and
                after, so a property on a type nobody thought of is in it too.
    handlers    what registering added to every list of bpy.app.handlers (load_post, save_pre, save_post,
                save_post_fail, ...): the function's name and whether it is persistent.
    on_demand   what the add-on arms later and not in register(): the timers (their function's name; Blender gives no list
                of timers, so each is seen to become registered) and the frame-change handler. The
                driver arms them through the package (ensure_timer, ensure_compare_timer, compare.install_handler)
                and disarms them again.
    after_unregister  what is left over once unregister() has run: properties and handlers that were not there before
                registering (a clean add-on leaves nothing).
    package     for each name given after the result path: the type of what the package holds under it, or
                "<missing>"; package_panels_in_dir: the ASRP_PT_* names dir(package) lists (the other drivers find the
                panels that way); package_class_identity: whether the package holds, under each registered class's
                Python name, that very class. (Ticket 018, part C, compares these with its own list.)
    class_names the Python names of the registered classes (not compared: where a class lives is not pinned).
"""

import json
import sys
from pathlib import Path

import bpy

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "blender_addon"))

KINDS = ("Operator", "Panel", "PropertyGroup", "AddonPreferences", "Menu", "Header", "UIList")
SKIP_PROPS = {"rna_type"}


def kind_of(cls) -> str:
    for kind in KINDS:
        if issubclass(cls, getattr(bpy.types, kind)):
            return kind
    return "Other"


def describe_prop(p) -> dict:
    out = {"type": p.type, "subtype": p.subtype}
    if p.type in ("POINTER", "COLLECTION"):
        out["fixed_type"] = p.fixed_type.identifier if p.fixed_type is not None else None
    else:
        try:
            default = p.default_array[:] if getattr(p, "is_array", False) or p.array_length else p.default
        except (AttributeError, TypeError, RuntimeError):
            default = None
        out["default"] = list(default) if isinstance(default, (tuple, list)) else default
    if p.type == "ENUM":
        out["enum"] = [item.identifier for item in p.enum_items]
    return out


def class_props(cls) -> dict:
    """The properties the add-on declared on the class: for an operator its own (the operator type's, as bpy.ops gives
    them), for a property group or the preferences the ones in the class body (Blender adds `name` and others itself)."""
    if issubclass(cls, bpy.types.Operator):
        category, name = cls.bl_idname.split(".")
        rna = getattr(getattr(bpy.ops, category), name).get_rna_type()
        return {p.identifier: describe_prop(p) for p in rna.properties if p.identifier not in SKIP_PROPS}
    declared = set()
    for klass in cls.__mro__:
        if not klass.__module__.startswith(("bpy", "builtins")):
            declared.update(klass.__dict__.get("__annotations__", {}))
    return {p.identifier: describe_prop(p) for p in cls.bl_rna.properties if p.identifier in declared}


def describe_class(cls) -> dict:
    kind = kind_of(cls)
    out = {"kind": kind, "bl_idname": getattr(cls, "bl_idname", None) or cls.bl_rna.identifier}
    for attr in ("bl_label", "bl_parent_id", "bl_space_type", "bl_region_type", "bl_category", "bl_context"):
        if hasattr(cls, attr):
            out[attr] = getattr(cls, attr)
    if hasattr(cls, "bl_options"):
        out["bl_options"] = sorted(cls.bl_options)
    if kind != "Panel":
        out["properties"] = class_props(cls)
    return out


def all_type_props() -> dict:
    found = {}
    for name in dir(bpy.types):
        t = getattr(bpy.types, name, None)
        rna = getattr(t, "bl_rna", None)
        if rna is None:
            continue
        try:
            # type and target only: the subtype of Blender's own float properties makes it print a warning each
            found[name] = {p.identifier: [p.type, (p.fixed_type.identifier if p.type in ("POINTER", "COLLECTION")
                                                   and p.fixed_type is not None else None)]
                           for p in rna.properties}
        except (AttributeError, RuntimeError):
            continue
    return found


def added(before: dict, after: dict, own_types=()) -> dict:
    """What is in `after` and not (or not the same) in `before`, each property described in full. `own_types`: the
    add-on's own classes, which show up in bpy.types once registered; they are described under "classes"."""
    out = {}
    for tname, props in after.items():
        if tname in own_types:
            continue
        old = before.get(tname, {})
        new = {}
        for k, v in props.items():
            if k not in old or old[k] != v:
                new[k] = describe_prop(getattr(bpy.types, tname).bl_rna.properties[k])
        if new:
            out[tname] = dict(sorted(new.items()))
    return dict(sorted(out.items()))


def handler_lists() -> dict:
    return {n: list(getattr(bpy.app.handlers, n)) for n in dir(bpy.app.handlers)
            if isinstance(getattr(bpy.app.handlers, n), list)}


def handler_names(fns) -> list:
    return sorted(f"{fn.__name__}{' (persistent)' if hasattr(fn, '_bpy_persistent') else ''}" for fn in fns)


def new_handlers(before: dict, after: dict) -> dict:
    out = {}
    for name, fns in after.items():
        fresh = [fn for fn in fns if fn not in before.get(name, [])]
        if fresh:
            out[name] = handler_names(fresh)
    return dict(sorted(out.items()))


def main() -> None:
    result_path = Path(sys.argv[sys.argv.index("--") + 1])
    registered = []  # the classes, in the order they were registered
    real_register = bpy.utils.register_class

    def spy(cls):
        real_register(cls)
        registered.append(cls)

    bpy.utils.register_class = spy
    props_before = all_type_props()
    handlers_before = handler_lists()

    import asrp_blender  # noqa: E402

    asrp_blender.register()
    bpy.utils.register_class = real_register

    described = [describe_class(cls) for cls in registered]
    panels = [d for d in described if d["kind"] == "Panel"]
    others = sorted((d for d in described if d["kind"] != "Panel"), key=lambda d: (d["kind"], d["bl_idname"]))
    props_after = all_type_props()
    own = {cls.__name__ for cls in registered} | {d["bl_idname"] for d in described}
    handlers_after = handler_lists()
    out = {"classes": {"panels_in_registration_order": panels, "others": others},
           "properties": added(props_before, props_after, own),
           "handlers": new_handlers(handlers_before, handlers_after)}

    # what is armed later: the timers and the frame-change handler, each seen to become registered through the package
    armed = []
    for name in ("ensure_timer", "ensure_compare_timer"):
        fn = getattr(asrp_blender, name, None)
        if fn is None:
            armed.append({"missing": name})
            continue
        before_registered = {}
        for target in ("tick", "compare_tick"):
            f = getattr(asrp_blender, target, None)
            before_registered[target] = f is not None and bpy.app.timers.is_registered(f)
        fn()
        for target in ("tick", "compare_tick"):
            f = getattr(asrp_blender, target, None)
            if f is not None and not before_registered[target] and bpy.app.timers.is_registered(f):
                armed.append({"function": f.__name__, "armed_by": name})
                bpy.app.timers.unregister(f)
    handlers_mid = handler_lists()
    compare = getattr(asrp_blender, "compare", None)
    if compare is not None:
        compare.install_handler()
    on_demand_handlers = new_handlers(handlers_mid, handler_lists())
    if compare is not None:
        compare.remove_handler()
    out["on_demand"] = {"timers": sorted(armed, key=lambda d: str(d)), "handlers": on_demand_handlers}

    asrp_blender.unregister()
    out["after_unregister"] = {"properties": added(props_before, all_type_props(), own),
                               "handlers": new_handlers(handlers_before, handler_lists())}
    # which classes are reachable by their Python name through the package (the names the tests and tools use)
    out["class_names"] = sorted(cls.__name__ for cls in registered)
    out["package"] = {name: (type(getattr(asrp_blender, name)).__name__ if hasattr(asrp_blender, name) else "<missing>")
                      for name in sys.argv[sys.argv.index("--") + 2:]}
    out["package_panels_in_dir"] = sorted(n for n in dir(asrp_blender) if n.startswith("ASRP_PT_"))
    out["package_class_identity"] = {cls.__name__: getattr(asrp_blender, cls.__name__, None) is cls for cls in registered}
    result_path.write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


main()
