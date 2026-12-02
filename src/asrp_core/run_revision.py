"""Private inputs and the publication boundary of a cold scene run."""

import os
import shutil
from contextlib import contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from asrp_core import jobs, legacy_results, results, revision_store, run, v1_revision
from asrp_core.revision_store import RevisionError, canonical, sha256, verify_digest


def _revision_source(store: Path, revision: str,
                     expected_store_id: str | None) -> tuple[v1_revision.V1Revision, dict, Path]:
    root = store.resolve()
    if not root.exists():
        raise RevisionError("missing", "Scene store is missing", store)
    store_id = revision_store.open_store(root, expected_store_id)
    frozen = revision_store.read_revision(root, revision)
    binding = {
        "format": results.BINDING_FORMAT,
        "store_id": store_id,
        "revision": revision,
        "display_names": {row["id"]: row["display_name"] for row in frozen.manifest["entities"]},
        "scene_input_sha256": frozen.manifest["scene"]["sha256"],
    }
    return frozen, binding, root


def _file_source(source: Path) -> v1_revision.V1Revision:
    root = source.parent.resolve()

    def resolve(name):
        try:
            return revision_store.resolved_under(root, name)
        except RevisionError as exc:
            raise RevisionError(exc.details["code"], run.scrub_paths(str(exc), root), name) from exc

    declaration = resolve(source.name)

    def read_file(name, target):
        try:
            return revision_store.read_regular(root, target)
        except RevisionError as exc:
            raise RevisionError(exc.details["code"], str(exc), name) from exc
        except OSError as exc:
            raise RevisionError("io", f"Cannot read file: {exc.strerror or type(exc).__name__}", name) from exc

    def read_files(names):
        targets = {name: resolve(name) for name in names}
        for name, target in targets.items():
            if revision_store.same_path(target, declaration):
                raise RevisionError("invalid", "A dependency aliases the scene declaration", name)
        return {name: read_file(name, target) for name, target in targets.items()}

    return v1_revision.assemble_v1(read_file(source.name, declaration), read_files, source.name)


@contextmanager
def scene_source(scene: str, motion: Path, store: Path | None, expected_store_id: str | None):
    """Give the generator private copies of the same bytes the run will archive."""
    if store is None:
        frozen, binding, store_root = _file_source(Path(scene)), None, None
    else:
        frozen, binding, store_root = _revision_source(store, scene, expected_store_id)
    with TemporaryDirectory(prefix="asrp-run-", ignore_cleanup_errors=True) as private:
        root = Path(private)
        scene_path = frozen.materialize(root / "scene")
        if store is None and scene_path.name != Path(scene).name:
            scene_path = scene_path.rename(scene_path.with_name(Path(scene).name))
        motion_path = root / "motion" / motion.name
        motion_path.parent.mkdir()
        try:
            shutil.copyfile(motion, motion_path)
        except OSError as exc:
            code = "missing" if isinstance(exc, FileNotFoundError) else "io"
            raise RevisionError(code, f"Cannot copy trajectory: {exc.strerror or type(exc).__name__}", motion.name) \
                from exc
        yield scene_path, motion_path, tuple(frozen.files), binding, store_root


class RunArchive:
    """Record the start of a scene run and install its verified results after post-processing."""

    def __init__(self, binding: dict | None, job: jobs.Job | None = None):
        self.bindings = {}
        if binding is not None:
            self.bindings[results.BINDING_NAME] = canonical(binding)
        if job is not None:
            self.bindings[results.JOB_BINDING_NAME] = job.binding
        self.job = job
        self.barrier = revision_store.TestBarrier()

    def start(self, root: Path) -> None:
        members = {results.REQUIRED_NAME: canonical({"format": results.REQUIRED_FORMAT}), **self.bindings}
        for name, data in members.items():
            try:
                revision_store.write_new(root / name, data)
            except OSError as exc:
                raise RevisionError("io", f"Cannot write run metadata: {exc.strerror or type(exc).__name__}", name) \
                    from exc
        root = root.resolve()
        if self.job is not None:
            self.job.start_run(root)
        self.barrier.reach("run_started", root)

    def publish(self, root: Path) -> results.ResultsRead:
        root = root.resolve()
        self.barrier.reach("results_pending", root)
        results.check_required_marker(root)
        sealed = {}
        for name in (results.BINDING_NAME, results.JOB_BINDING_NAME):
            if name in self.bindings:
                data = results.read_member(root, name)
                verify_digest(data, sha256(self.bindings[name]), name)
                sealed[name] = data
            elif os.path.lexists(root / name):
                raise RevisionError("invalid", "The run acquired an unexpected binding", name)

        read = legacy_results.read_run_folder(root, allow_binding=True, sealed_files=sealed)
        if self.job is not None:
            self.job.check_motion(read.manifest)
        data = canonical(read.manifest)
        name = results.RESULTS_NAME
        stage = None
        try:
            stage = Path(mkdtemp(prefix=".results-", dir=root))
            candidate = stage / name
            revision_store.write_new(candidate, data)
            if not revision_store.install_new(candidate, root / name):
                existing = results.read_member(root, name)
                revision_store.verify_bytes(existing, data, name)
        except OSError as exc:
            raise RevisionError("io", f"Cannot publish results: {exc.strerror or type(exc).__name__}", name) from exc
        except RevisionError as exc:
            details = exc.details
            message = run.scrub_paths(str(exc), root)
            raise RevisionError(details["code"], message, name, details["expected"], details["actual"]) from exc
        finally:
            if stage is not None:
                with suppress(OSError):
                    shutil.rmtree(stage)
        if self.job is not None:
            self.barrier.reach("results_committed", root)
        return read
