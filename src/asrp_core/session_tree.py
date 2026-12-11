"""`asrp session list-states` (store-and-results-interface.md 2.9): the states of one session as a tree, read only.

Every folder under `states/` is read through its identity (state.json) and its segment file, never its archive or
the continuation cache, so a cleared state lists the same. A parent that is gone is reported by its id
(`missing_parent_ids`), never guessed; a state of another session, a folder named unlike its identity, a cycle or a
current pointer to no state is refused.
"""

from pathlib import Path

from asrp_core import results, session_results, session_store
from asrp_core import scene_v2 as v2
from asrp_core.revision_store import RevisionError


def list_states(args) -> dict:
    session = Path(args.session).resolve()
    meta = results.read_json_member(session, "session.json")
    if not isinstance(meta, dict) or meta.get("format") != "asrp-session/1":
        raise RevisionError("unsupported_format", "Unsupported session", "session.json#/format")
    # The pointer is read before the states: a publish renames the state in first and moves the pointer after, so the
    # pointer read here can only name a state the listing below sees (a consistent snapshot without a retry).
    current = results.read_json_member(session, session_store.CURRENT)
    v2.require(isinstance(current, dict) and current.get("format") == session_store.CURRENT_FORMAT
               and current.get("session_id") == meta["session_id"], session_store.CURRENT)
    states = {}
    folder = session / "states"
    for entry in sorted(folder.iterdir() if folder.is_dir() else (), key=lambda p: p.name):
        at = f"states/{entry.name}/state.json"
        state = session_store.state_folder(session, entry.name)
        identity = session_results.read_identity(state)
        v2.require(session_results.digest(identity) == entry.name, at, "The folder is not named by its state's identity")
        v2.require(identity["session_id"] == meta["session_id"], at + "#/identity/session_id",
                   "The state belongs to another session")
        frames = session_results._sealed_frames(state, identity)
        states[entry.name] = dict(state_id=entry.name, parent_state_id=identity["parent_state_id"],
                                  start_frame=frames[0], end_frame=frames[-1])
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
