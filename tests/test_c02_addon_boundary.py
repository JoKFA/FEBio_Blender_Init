"""C02 / T-44 ticket 011, check 3: nothing in the Blender add-on reads a scene.json itself (spec section 7, "面板与静态
约束"): the add-on consumes the core's public scene view and results manifest; a user's chosen path may only be handed
on to the `asrp` command line as an opaque argument.

Two checks, each able to fail:
1. A static check over every `blender_addon/asrp_blender/**/*.py` (`scene_json_reads` below) that follows a path
   naming scene.json into a read, directly or through the add-on's own helper functions (across its modules), aliases
   of the read functions and module constants. It is proved on known-bad samples (an indirect Path.read_text through
   a helper, a wrapper of open, an alias, a split literal, a module constant, a two-module helper chain), each of
   which, added as a file to a copy of the add-on, makes it fail, and on a known-good sample (the path handed to
   subprocess) that passes.
2. The add-on's real Open, Load (attach, Load run folder, Load result), layer switch, Compare (with its timer callback),
   the two Compare check boxes, a frame change and the highlight are run in a headless Blender while every file the
   add-on's Python opens is recorded (builtins.open, io.open, os.open); none may be a scene.json, whatever its name:
   the bytes of every recorded file are compared with every scene.json of the set-up (the run's sealed v1 scene, the
   source folder's, the revision manifests; a blob of the store is the same bytes under another name).

WHAT THE STATIC CHECK CAN SEE: string constants that are a scene.json file name or end in /scene.json, any case (also
"scene" + ".json" folded, f-strings; a sentence that only mentions scene.json is not a path);
names assigned from them in a function or at module level; joins with "/" and calls such as Path(...), str(...),
os.path.join(...) that contain such a value; reads by open / io.open / os.open / codecs.open, x.read_text(),
x.read_bytes(), x.open(), Path.read_text(x), numpy load/fromfile; the add-on's own functions whose parameter reaches
such a read (resolved by name across all modules of the add-on, to a fixed point) and whose return value is such a
path; aliases made by assigning a read function or a reading helper to a name.
The value of any other call is not taken to be the path (the CLI's output, a parsed view), so a function that
turns a scene.json path into something else and is then read is not followed unless it returns the path itself.
WHAT IT CANNOT SEE: names built at run time (getattr with a computed name, eval, importlib), paths that come from
data (a JSON field, a Blender property, a file listing) without a scene.json literal in the code, reads through a
third-party or standard-library function it does not list (shutil.copy then a read of the copy, zipfile, sqlite),
lambdas and nested functions' closures, and the Windows short-name form (SCENE~1.JSO). Calls are resolved by the
function's name only (self.helper(...) and module.helper(...) alike), so two functions of one name count as one. `.parent`, `.name`, `.stem`, `.suffix` of a scene.json path are not scene.json and end the
trail. Check 2 covers what the static check cannot, on the paths it runs.
"""

import ast
import re
import shutil
import textwrap
from pathlib import Path

import c02_guard_support as g
import pytest
from c02_guard_support import F_T, O_T, done, ok, run_blender

REPO = Path(__file__).resolve().parents[1]
ADDON = REPO / "blender_addon" / "asrp_blender"

# --- the static check ---------------------------------------------------------------------------------------------

SINK_FUNCS = {"open"}  # open(x), io.open(x), os.open(x), codecs.open(x), builtins.open(x)
SINK_MODULE_FUNCS = {("io", "open"), ("os", "open"), ("codecs", "open"), ("builtins", "open"), ("np", "load"),
                     ("numpy", "load"), ("np", "fromfile"), ("numpy", "fromfile")}
SINK_METHODS = {"read_text", "read_bytes", "open"}  # x.read_text(), Path(x).open(), Path.read_text(x)
CLEAN_ATTRS = {"parent", "parents", "name", "stem", "suffix", "suffixes", "anchor", "drive"}
PATH_MAKERS = {"Path", "PurePath", "WindowsPath", "PureWindowsPath", "PosixPath", "PurePosixPath", "str", "fspath",
               "fsdecode", "join", "abspath", "normpath", "realpath", "expanduser", "joinpath"}
PATH_METHODS = {"resolve", "absolute", "as_posix", "expanduser", "joinpath", "with_segments"}


def _const_str(node):
    """The value of a string expression made only of constants ("scene" + ".json", f"{'scene'}.json"), else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        a, b = _const_str(node.left), _const_str(node.right)
        return a + b if a is not None and b is not None else None
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            s = _const_str(v.value if isinstance(v, ast.FormattedValue) else v)
            if s is None:
                return None
            parts.append(s)
        return "".join(parts)
    return None


def _names_scene(text) -> bool:
    """A string that is a scene.json file name or a path ending in one (a sentence that mentions scene.json, such
    as a message or a docstring, is not a path)."""
    return isinstance(text, str) and re.search(r"(^|[\\/])scene\.json$", text.strip(), re.IGNORECASE) is not None


class _Functions:
    """Every function of the add-on by name (a name defined twice keeps every definition)."""

    def __init__(self, trees: dict):
        self.defs: dict = {}
        self.module_consts: dict = {}
        self.module_aliases: dict = {}
        for path, tree in trees.items():
            consts, aliases = set(), {}
            for node in tree.body:
                if not isinstance(node, ast.Assign):
                    continue
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if _names_scene(_const_str(node.value)):
                    consts |= set(names)
                v = node.value
                read = v.id if isinstance(v, ast.Name) else v.attr if isinstance(v, ast.Attribute) else None
                if read in SINK_FUNCS | SINK_METHODS:
                    aliases.update({n: read for n in names})
            self.module_consts[path] = consts
            self.module_aliases[path] = aliases
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.defs.setdefault(node.name, []).append((path, node))
        self.reads_param: dict = {}  # name -> set of parameter positions/names that reach a read
        self.returns_path: set = set()  # names whose return value is a scene.json path


def _params(fn) -> list:
    return [a.arg for a in fn.args.posonlyargs + fn.args.args + fn.args.kwonlyargs]


class _Scan(ast.NodeVisitor):
    """One pass over one function (or a module body) with some names known to hold a scene.json path."""

    def __init__(self, funcs: _Functions, tainted: set, aliases: dict):
        self.funcs, self.tainted, self.aliases = funcs, set(tainted), dict(aliases)
        self.hits: list = []  # (line, what)
        self.returns = False

    # which expressions hold a scene.json path
    def holds(self, node) -> bool:
        if node is None:
            return False
        if _names_scene(_const_str(node)):
            return True
        if isinstance(node, ast.Name):
            return node.id in self.tainted
        if isinstance(node, ast.Attribute):
            return False if node.attr in CLEAN_ATTRS else self.holds(node.value)
        if isinstance(node, ast.BinOp):
            return self.holds(node.left) or self.holds(node.right)
        if isinstance(node, ast.JoinedStr):
            return any(self.holds(v.value if isinstance(v, ast.FormattedValue) else v) for v in node.values)
        if isinstance(node, ast.Call):
            callee = self.callee(node)
            if callee is not None and callee in self.funcs.returns_path:
                return True
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr in PATH_METHODS and self.holds(f.value):
                return True  # p.resolve(), p.absolute(), ...: still that path
            name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
            if name in PATH_MAKERS:  # Path(p), str(p), os.path.join(run, "scene.json"), bpy.path.abspath(p)
                return any(self.holds(a) for a in node.args) or any(self.holds(k.value) for k in node.keywords)
            return False  # what any other call returns is not the path (the CLI's output, a parsed view, ...)
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            return any(self.holds(e) for e in node.elts)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            return self.holds(node.elt)
        if isinstance(node, ast.IfExp):
            return self.holds(node.body) or self.holds(node.orelse)
        if isinstance(node, ast.NamedExpr):
            return self.holds(node.value)
        return False

    def callee(self, call: ast.Call):
        f = call.func
        name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
        return self.aliases.get(name, name)

    def is_sink(self, call: ast.Call) -> bool:
        f = call.func
        args = list(call.args) + [k.value for k in call.keywords]
        if isinstance(f, ast.Name):
            name = self.aliases.get(f.id, f.id)
            if name in SINK_FUNCS or name in {"read_text", "read_bytes"}:
                return any(self.holds(a) for a in args)
        if isinstance(f, ast.Attribute):
            if isinstance(f.value, ast.Name) and (f.value.id, f.attr) in SINK_MODULE_FUNCS:
                return any(self.holds(a) for a in args)
            if f.attr in SINK_METHODS:
                return self.holds(f.value) or any(self.holds(a) for a in call.args)  # p.read_text() / Path.read_text(p)
        return False

    def helper_read(self, call: ast.Call) -> bool:
        name = self.callee(call)
        if name not in self.funcs.reads_param:
            return False
        reading = self.funcs.reads_param[name]
        for i, a in enumerate(call.args):
            if (i in reading or "*" in reading) and self.holds(a):
                return True
        return any(k.arg in reading and self.holds(k.value) for k in call.keywords)

    def visit_Assign(self, node):
        self.generic_visit(node)
        value = node.value
        alias = None
        if isinstance(value, (ast.Name, ast.Attribute)):
            name = value.id if isinstance(value, ast.Name) else value.attr
            name = self.aliases.get(name, name)
            if name in SINK_FUNCS | SINK_METHODS | set(self.funcs.reads_param):
                alias = name
        for t in node.targets:
            for n in ast.walk(t):
                if isinstance(n, ast.Name):
                    if self.holds(value):
                        self.tainted.add(n.id)
                    if alias is not None:
                        self.aliases[n.id] = alias

    def visit_AnnAssign(self, node):
        self.generic_visit(node)
        if node.value is not None and isinstance(node.target, ast.Name) and self.holds(node.value):
            self.tainted.add(node.target.id)

    def visit_For(self, node):
        if self.holds(node.iter):
            for n in ast.walk(node.target):
                if isinstance(n, ast.Name):
                    self.tainted.add(n.id)
        self.generic_visit(node)

    def visit_Call(self, node):
        self.generic_visit(node)
        if self.is_sink(node):
            self.hits.append((node.lineno, "reads a scene.json path"))
        elif self.helper_read(node):
            self.hits.append((node.lineno, f"hands a scene.json path to {self.callee(node)}(), which reads it"))

    def visit_Return(self, node):
        self.generic_visit(node)
        if self.holds(node.value):
            self.returns = True

    def visit_FunctionDef(self, node):  # nested functions are scanned on their own
        return

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef


def _scan_function(funcs: _Functions, path: Path, fn, tainted_params=()) -> _Scan:
    s = _Scan(funcs, funcs.module_consts[path] | set(tainted_params), funcs.module_aliases[path])
    for stmt in fn.body:
        s.visit(stmt)
    # a second pass so that names assigned later in a loop are seen at their earlier uses as well
    s2 = _Scan(funcs, s.tainted, s.aliases)
    for stmt in fn.body:
        s2.visit(stmt)
    return s2


def scene_json_reads(root: Path) -> list[str]:
    """Every place under `root` (*.py, recursively) where a scene.json path reaches a read, as "file:line: what"."""
    trees = {p: ast.parse(p.read_text(encoding="utf-8"), filename=str(p)) for p in sorted(root.rglob("*.py"))}
    funcs = _Functions(trees)
    changed = True
    while changed:  # helpers that read a parameter, and helpers that return a scene.json path, to a fixed point
        changed = False
        for name, defs in funcs.defs.items():
            for path, fn in defs:
                params = _params(fn)
                reading = set()
                for i, p in enumerate(params):
                    if _scan_function(funcs, path, fn, [p]).hits:
                        reading |= {i, p}
                if fn.args.vararg is not None and _scan_function(funcs, path, fn, [fn.args.vararg.arg]).hits:
                    reading.add("*")
                base = _scan_function(funcs, path, fn)
                # a parameter counts only if it adds a read the function does not do anyway
                if base.hits:
                    reading = {r for r in reading
                               if len(_scan_function(funcs, path, fn, [params[r] if isinstance(r, int) else r]).hits) > len(base.hits)}
                if reading - funcs.reads_param.get(name, set()):
                    funcs.reads_param[name] = funcs.reads_param.get(name, set()) | reading
                    changed = True
                if base.returns and name not in funcs.returns_path:
                    funcs.returns_path.add(name)
                    changed = True
    found = []
    for path, tree in trees.items():
        rel = path.relative_to(root).as_posix()
        module = _Scan(funcs, funcs.module_consts[path], funcs.module_aliases[path])
        for stmt in tree.body:
            module.visit(stmt)
        found += [f"{rel}:{line}: {what}" for line, what in module.hits]
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found += [f"{rel}:{line}: {what}" for line, what in _scan_function(funcs, path, node).hits]
    return sorted(set(found))


# --- the samples the static check is proved on --------------------------------------------------------------------

BAD = {
    "indirect_read_text.py": """
        from pathlib import Path

        def _load(p):
            return Path(p).read_text(encoding="utf-8")

        def lips(run_dir):
            return _load(Path(run_dir) / "scene.json")
        """,
    "wrapped_open.py": """
        import json

        def opener(p, mode="r"):
            return open(p, mode, encoding="utf-8")

        def read(folder):
            with opener(folder / "scene.json") as f:
                return json.load(f)
        """,
    "alias.py": """
        from pathlib import Path
        reader = Path.read_text

        def read(folder):
            target = folder / "scene.json"
            return reader(target)
        """,
    "split_literal.py": """
        def read(folder):
            name = "scene" + ".json"
            return (folder / name).read_bytes()
        """,
    "module_constant.py": """
        import io
        SCENE = "scene.json"

        def read(run):
            return io.open(str(run) + "/" + SCENE, encoding="utf-8").read()
        """,
    "two_modules_a.py": """
        def raw(path):
            with open(path, "rb") as f:
                return f.read()

        def scene_path(run):
            return run / "scene.json"
        """,
    "two_modules_b.py": """
        from . import two_modules_a

        def read(run):
            return two_modules_a.raw(two_modules_a.scene_path(run))
        """,
}
GOOD = """
    import subprocess
    from pathlib import Path

    def core(*args):
        return subprocess.run(["asrp", *args], capture_output=True, text=True)

    def import_scene(folder, store):
        scene = Path(folder) / "scene.json"
        return core("scene", "import-v1", str(scene.parent), "--store", str(store))

    def show(folder):
        return core("check", str(Path(folder) / "scene.json"))

    def obj_beside(scene_json):
        return (Path(scene_json).parent / "tissue.obj").read_text(encoding="utf-8")

    def note():
        \"\"\"The add-on never reads scene.json; it asks `asrp scene inspect`.\"\"\"
        return "scene.json is read by the core only"
    """


def _sample(folder: Path, files: dict) -> Path:
    folder.mkdir(parents=True)
    (folder / "__init__.py").write_text("", encoding="utf-8")
    for name, text in files.items():
        (folder / name).write_text(textwrap.dedent(text), encoding="utf-8", newline="\n")
    return folder


@pytest.mark.parametrize("bad", ["indirect_read_text.py", "wrapped_open.py", "alias.py", "split_literal.py",
                                 "module_constant.py", "two_modules_b.py"])
def test_the_static_check_finds_each_known_bad_sample(tmp_path, bad):
    """Guard: each bad sample, alone in a package (with the GOOD file beside it), is found, in that file."""
    files = {"good.py": GOOD, bad: BAD[bad]}
    if bad == "two_modules_b.py":
        files["two_modules_a.py"] = BAD["two_modules_a.py"]
    found = scene_json_reads(_sample(tmp_path / "pkg", files))
    assert [f for f in found if f.startswith(bad)], f"{bad} was not found: {found}"
    assert not [f for f in found if f.startswith("good.py")], f"the good sample was flagged: {found}"


def test_the_static_check_passes_plain_argument_forwarding(tmp_path):
    """Guard: a scene.json path handed to the command line, a sibling OBJ read via .parent, a docstring: no finding."""
    assert scene_json_reads(_sample(tmp_path / "pkg", {"good.py": GOOD})) == []


def test_a_known_bad_file_added_to_the_addon_makes_the_check_fail(tmp_path):
    """Guard (ticket check 3): a copy of the real add-on with the wrapped-open sample added fails the check in that
    file; whatever the add-on itself does."""
    copy = tmp_path / "asrp_blender"
    shutil.copytree(ADDON, copy, ignore=shutil.ignore_patterns("__pycache__"))
    (copy / "zz_bad_reader.py").write_text(textwrap.dedent(BAD["wrapped_open.py"]), encoding="utf-8", newline="\n")
    assert [f for f in scene_json_reads(copy) if f.startswith("zz_bad_reader.py")]


def test_nothing_in_the_addon_reads_a_scene_json():
    """Check 3: the static check over the whole add-on finds no read of a scene.json path."""
    files = sorted(ADDON.rglob("*.py"))
    assert len(files) >= 4, files  # __init__, asset, compare, session at least: the walk sees the add-on
    found = scene_json_reads(ADDON)
    assert not found, "the add-on reads scene.json itself:\n" + "\n".join(found)


# --- the reads of the real entry points ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def watched(tmp_path_factory) -> dict:
    tmp = tmp_path_factory.mktemp("c02_boundary")
    a = g.make_archive(tmp)
    ziva = g.make_ziva_export(tmp / "ziva_AA")
    run = g.copy_run(a, tmp / "copy")
    store = str(a["store"])
    steps = [{"do": "open", "store": store, "revision": a["R"], "store_id": a["store_id"]},
             {"do": "attach", "results": str(run), "object_id": O_T, "surface_id": F_T, "layer": "physics"},
             {"do": "load_run_folder", "directory": str(a["run"])},
             {"do": "load_playback", "directory": str(a["run"]), "version": "physics"},
             {"do": "set_layer", "layer": "final"},
             {"do": "ziva_folder", "folder": str(ziva)},
             {"do": "compare"},
             {"do": "prop", "name": "asrp_show_ziva", "value": True},
             {"do": "prop", "name": "asrp_show_heat", "value": True},
             {"do": "frame", "frame": 1},
             {"do": "highlight", "target": "attachment.hold"},
             {"do": "follow"}]
    out = run_blender(tmp / "blender", steps)
    return {"archive": a, "steps": steps, "out": out, "scenes": g.scene_json_bytes(a)}


def test_the_watch_sees_reads(watched):
    """Guard: the watch records the add-on's reads (Compare reads the files the core wrote), so an empty list is not
    a blind spot."""
    compare = watched["out"][6]
    assert "exception" not in compare, compare["exception"]
    assert compare["reads"], f"no read recorded during Compare: {compare}"


def test_no_entry_point_reads_a_scene_json(watched):
    """Check 3: Open, attach, Load run folder, Load result, the layer button, Compare and its timer, the two check
    boxes, a frame change, the highlight and follow_lips open no file whose bytes are a scene.json of the set-up (the
    run's v1 scene, the source folder's, the revision manifests and so their blobs), nor any file called scene.json."""
    for i, what in ((0, "Open R"), (1, "attach"), (2, "Load run folder"), (4, "the layer button"), (6, "Compare"),
                    (10, "highlight")):
        done(watched["out"][i], what)  # the paths really ran, so no read is missed because a step stopped early
    offenders = []
    for step, out in zip(watched["steps"], watched["out"], strict=True):
        ok(out)
        for path in out.get("reads", []):
            p = Path(path)
            named = p.name.lower() == "scene.json"
            same = p.is_file() and p.read_bytes() in watched["scenes"]
            if named or same:
                offenders.append(f"{step['do']}: {path}")
    assert not offenders, "the add-on read a scene.json behind the CLI:\n" + "\n".join(offenders)
