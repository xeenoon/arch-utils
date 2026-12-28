"""Plan changes against the overview snapshot, recheck Sway IDs before acting."""

import json
import subprocess
import time
from dataclasses import dataclass

import desktops
from control_center.settings import sway
from desktops import band_of, desktop_of, local_of
from workspace_shots import parse_tree, workspace_states


class ActionError(RuntimeError):
    pass


CHANGED = "The layout changed. Review the updated overview and try again."


def snapshot():
    """Both queries must agree. A failed read is never an empty desktop."""
    tree = json.loads(_query("get_tree"))
    raw = _query("get_workspaces")
    entries = json.loads(raw)
    if (
        not isinstance(tree, dict)
        or tree.get("type") != "root"
        or not isinstance(entries, list)
        or not entries
        or not all(
            isinstance(e, dict)
            and type(e.get("num")) is int
            and e.get("id")
            and e.get("output")
            and e.get("name")
            for e in entries
        )
    ):
        raise ActionError("Could not read the Sway layout.")
    workspaces = parse_tree(tree, workspace_states(raw))
    if {(w.con_id, w.name, w.output) for w in workspaces} != {
        (e["id"], e["name"], e["output"]) for e in entries if e["num"] > 0
    }:
        raise ActionError(CHANGED)
    return workspaces


def _query(kind):
    return subprocess.run(
        ["swaymsg", "-r", "-t", kind], capture_output=True, text=True, check=True, timeout=2
    ).stdout


@dataclass(frozen=True)
class Source:
    con_id: int
    number: int
    output: str
    windows: tuple[int, ...]


@dataclass(frozen=True)
class Route:
    output: str
    number: int
    existing_id: int | None
    visible_source: int | None

    @property
    def label(self):
        return f"Desktop {desktop_of(self.number)} · Workspace {local_of(self.number)}"


@dataclass(frozen=True)
class Removal:
    desktop: int
    number: int | None  # None means the whole desktop
    sources: tuple[Source, ...]
    routes: tuple[Route, ...]

    @property
    def windows(self):
        return tuple(cid for source in self.sources for cid in source.windows)


def plan(workspaces, reserved, desktop, number=None):
    """Choose one landing place per affected output. Never borrow another screen's slot."""
    if (
        type(desktop) is not int
        or desktop < 1
        or (number is not None and (type(number) is not int or number not in band_of(desktop)))
    ):
        raise ActionError("Choose a numbered workspace.")
    if number is None and desktop == 1:
        raise ActionError("Desktop 1 is always available.")
    sources = [
        w
        for w in workspaces
        if (w.num == number if number is not None else desktop_of(w.num) == desktop)
    ]
    if not sources and (number is not None or desktop not in reserved):
        raise ActionError(CHANGED)
    if any(w.name != str(w.num) for w in sources):
        raise ActionError("Named workspaces are managed by your Sway configuration.")
    taken = {w.num for w in workspaces}
    if len(taken) != len(workspaces):
        raise ActionError("Two workspaces share a number. Give them unique numbers first.")
    if any(type(w.num) is not int or w.num < 1 or not w.con_id for w in workspaces):
        raise ActionError(CHANGED)
    routes = []
    for output in sorted({w.output for w in sources}):
        local = [w for w in workspaces if w.output == output]
        others = [w for w in local if w not in sources and w.name == str(w.num)]
        # Prefer a neighbour on this desktop, then the screen's desktop 1.
        bands = [desktop, 1] if number is not None else [1]
        dest = next((w for d in bands for w in others if desktop_of(w.num) == d), None)
        visible = next((w.num for w in local if w.visible and w in sources), None)
        if dest is None and others and (desktop == 1 or visible is None):
            dest = next((w for w in others if w.visible), others[0])
        if dest:
            target = dest.num
        else:
            if desktop == 1:
                raise ActionError("This screen needs a workspace. Open another one here first.")
            target = next((n for n in band_of(1) if n not in taken), None)
            if not target:
                raise ActionError("Make room on Desktop 1 for this screen first.")
            taken.add(target)
        if not dest and visible is None:
            raise ActionError("Open a workspace on Desktop 1 on this screen first.")
        routes.append(Route(output, target, dest.con_id if dest else None, visible))
    identities = tuple(
        Source(w.con_id, w.num, w.output, tuple(sorted(v.con_id for v in w.windows)))
        for w in sources
    )
    return Removal(desktop, number, identities, tuple(routes))


def _criterion(cid):
    if type(cid) is not int or cid <= 0:
        raise ActionError(CHANGED)
    return f"[con_id={cid}]"


def _close(ids):
    # Ask each known client to close, never a split, workspace or focused fallback.
    sway("; ".join(f"{_criterion(cid)} kill" for cid in ids))
    time.sleep(0.2)  # one grace period in the worker, no idle polling or forced kill
    live = snapshot()
    if set(ids).intersection(v.con_id for w in live for v in w.windows):
        raise ActionError("Some windows stayed open. Check for a save prompt and try again.")
    return live


def close_window(workspace_id, cid):
    if not any(w.con_id == workspace_id and v.con_id == cid for w in snapshot() for v in w.windows):
        raise ActionError(CHANGED)
    return "Window closed", _close([cid])


def _relocate(removal, live, move):
    commands = []
    focused = next((w for w in live if w.focused), None)
    destinations = {r.output: r.number for r in removal.routes}
    for route in removal.routes:
        if route.visible_source is None:
            continue
        # Select the correct output before creating a new landing workspace.
        # Switching away also releases an already empty visible workspace.
        if not route.existing_id:
            commands.append(f"workspace --no-auto-back-and-forth number {route.visible_source}")
        commands.append(f"workspace --no-auto-back-and-forth number {route.number}")
    if any(not r.existing_id for r in removal.routes):
        # Personal workspace assignments can override where a new number
        # opens. Verify the actual output for empty removals and close
        # requests as well as before moving any clients.
        sway("; ".join(commands))
        commands.clear()
        current = snapshot()
        for route in removal.routes:
            if not any(
                w.num == route.number
                and w.output == route.output
                and (not route.existing_id or w.con_id == route.existing_id)
                for w in current
            ):
                raise ActionError("The destination opened on a different screen. Review the layout.")
        if move:
            for source in removal.sources:
                if source.windows and not any(
                    w.con_id == source.con_id
                    and w.output == source.output
                    and tuple(sorted(v.con_id for v in w.windows)) == source.windows
                    for w in current
                ):
                    raise ActionError(CHANGED)
    if move:
        for source in removal.sources:
            commands.extend(
                f"{_criterion(cid)} move --no-auto-back-and-forth container to workspace "
                f"number {destinations[source.output]}"
                for cid in source.windows
            )
    if focused and any(r.visible_source and r.output != focused.output for r in removal.routes):
        target = next(
            (r.number for r in removal.routes if r.visible_source == focused.num), focused.num
        )
        commands.append(f"workspace --no-auto-back-and-forth number {target}")
    if commands:
        sway("; ".join(commands))


def remove(removal, *, close=False):
    live = snapshot()
    if plan(live, desktops.load(), removal.desktop, removal.number) != removal:
        raise ActionError(CHANGED)
    if close and removal.windows:
        live = _close(removal.windows)
        # Hidden workspaces disappear as clients exit. Only leave visible
        # ones that are still empty and still belong to the reviewed group.
        remaining = {w.con_id: w for w in live}
        for source in removal.sources:
            ws = remaining.get(source.con_id)
            if ws and (ws.windows or ws.num != source.number or ws.output != source.output):
                raise ActionError(CHANGED)
        for r in removal.routes:
            if r.visible_source and not any(
                w.num == r.visible_source and w.output == r.output and w.visible for w in live
            ):
                raise ActionError(CHANGED)
            dest = next((w for w in live if w.num == r.number), None)
            if r.existing_id != (dest.con_id if dest else None) or (
                dest and dest.output != r.output
            ):
                raise ActionError(CHANGED)
    _relocate(removal, live, not close)
    after = snapshot()
    old = {source.con_id for source in removal.sources}
    if any(w.con_id in old for w in after):
        raise ActionError("A workspace is still in use. Review the updated layout.")
    if not close:
        # The compactor may already have renumbered the destination. Verify
        # by workspace ID (or output and band for a newly created slot).
        landed = {v.con_id: w for w in after for v in w.windows}
        routes = {r.output: r for r in removal.routes}
        for source in removal.sources:
            route = routes[source.output]
            for cid in source.windows:
                dest = landed.get(cid)
                if (
                    not dest
                    or dest.output != route.output
                    or desktop_of(dest.num) != desktop_of(route.number)
                    or (route.existing_id and dest.con_id != route.existing_id)
                ):
                    raise ActionError("Could not verify every move. Check the updated overview.")
    if removal.number is None:
        if any(desktop_of(w.num) == removal.desktop for w in after):
            raise ActionError(CHANGED)
        reserved = desktops.load()
        if removal.desktop in reserved:
            reserved.remove(removal.desktop)
            if not desktops.save(reserved):
                raise ActionError("Could not save the desktop list.")
    subject = "Desktop" if removal.number is None else "Workspace"
    message = f"{subject} removed"
    if removal.windows and not close:
        message += " · Windows moved" if len(removal.windows) > 1 else " · Window moved"
    return message, after
