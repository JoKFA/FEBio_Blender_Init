"""`asrp session list-states` (store-and-results-interface.md 2.9): the states of one session as a tree, read only.

Every folder under `states/` is read through its identity (state.json) and its segment file, never its archive or
the continuation cache, so a cleared state lists the same. A parent that is gone is reported by its id
(`missing_parent_ids`), never guessed; a state of another session, a folder named unlike its identity, a cycle or a
current pointer to no state is refused.
"""

from pathlib import Path

from asrp_core import results, session_results, session_store
from asrp_core import revision_store as store
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError


def list_states(args) -> dict:
    session = Path(args.session).resolve()
    meta = results.read_json_member(session, "session.json")
    if not isinstance(meta, dict) or meta.get("format") != "asrp-session/1":
        raise RevisionError("unsupported_format", "Unsupported session", "session.json#/format")
    from asrp_core import sessions  # here: `sessions` dispatches this command

    sessions._check_seal(meta)  # a session.json changed after creation is no listing's ground
    # The pointer is read before the states: a publish renames the state in first and moves the pointer after, so the
    # pointer read here can only name a state the listing below sees (a consistent snapshot without a retry).
    current = results.read_json_member(session, session_store.CURRENT)
    v2.require(isinstance(current, dict) and current.get("format") == session_store.CURRENT_FORMAT
               and current.get("session_id") == meta["session_id"], session_store.CURRENT)
    states = {}
    folder = session / "states"
    if not folder.is_symlink() and not folder.exists():
        raise RevisionError("missing", "The session has no states folder", "states")
    v2.require(not folder.is_symlink() and not folder.is_junction() and folder.is_dir(), "states",
               "states must be a plain folder (no file or link)")
    for entry in sorted(folder.iterdir(), key=lambda p: p.name):
        at = f"states/{entry.name}/state.json"
        v2.require(not entry.is_symlink() and not entry.is_junction() and entry.is_dir(), f"states/{entry.name}",
                   "Only state folders belong in states/ (no file or link)")
        state = session_store.state_folder(session, entry.name)
        identity = session_results.read_identity(state)
        v2.require(session_results.digest(identity) == entry.name, at, "The folder is not named by its state's identity")
        v2.require(identity["session_id"] == meta["session_id"], at + "#/identity/session_id",
                   "The state belongs to another session")
        v2.require(identity["build_id"] == meta["build_id"], at + "#/identity/build_id",
                   "The state was built by another build than the session's")
        parent = identity["parent_state_id"]
        v2.require(parent is None or v2.digest(parent), at + "#/identity/parent_state_id", "Expected null or 64 hex")
        # the frames come from input.json, which the identity binds (input_sha256); segment.json is bound by nothing
        data = results.read_member(state, "input.json")
        if store.sha256(data) != identity["input_sha256"]:
            raise RevisionError("digest_mismatch", "Published member differs from the state identity",
                                f"states/{entry.name}/input.json")
        effective = store.strict_json(data, "input.json")
        v2.require(isinstance(effective, dict), f"states/{entry.name}/input.json", "Expected a JSON object")
        start, end = effective.get("start_frame"), effective.get("end_frame")
        v2.require(v2.count(start) and v2.count(end) and end > start, f"states/{entry.name}/input.json")
        states[entry.name] = dict(state_id=entry.name, parent_state_id=parent,
                                  start_frame=start + (parent is not None), end_frame=end)
    for state_id in states:  # a parent chain that comes back to itself is no tree
        seen, at = set(), state_id
        while at in states and at not in seen:
            seen.add(at)
            at = states[at]["parent_state_id"]
        v2.require(at not in seen, f"states/{state_id}", "The states' parents form a cycle")
    pointer = current["state_id"]
    v2.require(pointer is None or pointer in states, session_store.CURRENT + "#/state_id",
               "The current pointer names no state of this session", actual=pointer)
    out = dict(session_id=meta["session_id"], current_state_id=pointer, states=list(states.values()))
    missing = sorted({p for s in states.values() if (p := s["parent_state_id"]) is not None and p not in states})
    if missing:
        out["missing_parent_ids"] = missing
    return out
