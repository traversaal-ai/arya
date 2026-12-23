"""Routes for an agent's earlier versions: list, read, note, go back.

api.py includes these in its `api` router, so they sit behind the same admin
lock as every other agent route. They are built from a function because the
save they share with PUT /agents/active lives in api.py.
"""

import pathlib
from collections.abc import Awaitable, Callable

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

import config
import versions


class NoteReq(BaseModel):
    note: str = Field(max_length=versions.NOTE_MAX)


def _path_or_404(agent_id: str) -> pathlib.Path:
    path = config.saved_agent_path(agent_id)
    if path is None:
        raise HTTPException(404, "unknown agent")
    return path


def _version_or_404(version: dict | None) -> dict:
    if version is None:
        raise HTTPException(404, "unknown version")
    return version


def _compared(version: dict, now: dict, newest: int) -> dict:
    """The version without its config, plus how it differs from the agent
    as it is saved now."""
    changes = versions.changes(config.normalize_tools(version["config"]), now)
    return {
        "number": version["number"],
        "saved_at": version["saved_at"],
        "note": version["note"],
        "changes": changes,
        "current": version["number"] == newest and not changes,
    }


def build(save: Callable[..., Awaitable[dict]]) -> APIRouter:
    router = APIRouter(prefix="/agents/{agent_id}/versions")

    @router.get("")
    async def list_versions(agent_id: str):
        """Newest first, each with the names of the settings that differ from
        the saved agent. The configs themselves are left out."""
        path = _path_or_404(agent_id)
        now = config.load_saved_agent(agent_id) or {}
        newest = versions.latest(path)
        return {"versions": [_compared(v, now, newest)
                             for v in versions.list_all(path)]}

    @router.get("/{number}")
    async def get_version(agent_id: str, number: int):
        path = _path_or_404(agent_id)
        version = _version_or_404(versions.read(path, number))
        now = config.load_saved_agent(agent_id) or {}
        return {**_compared(version, now, versions.latest(path)),
                "config": version["config"]}

    @router.patch("/{number}")
    async def note_version(agent_id: str, number: int, req: NoteReq):
        """Set the note. An empty one removes it."""
        path = _path_or_404(agent_id)
        version = _version_or_404(versions.set_note(path, number, req.note))
        return {"number": number, "note": version["note"]}

    @router.post("/{number}/restore")
    async def restore_version(agent_id: str, number: int):
        """Go back to a version. It is saved like any other edit, as a new
        version, so this can be undone the same way. The active agent stays
        the active agent: only if it is this one does the worker's copy
        change too. A call reads the saved agent when it starts, so the next
        call uses it and one in progress does not."""
        path = _path_or_404(agent_id)
        version = _version_or_404(versions.read(path, number))
        now = config.load_saved_agent(agent_id) or {}
        cfg = config.normalize_tools(versions.with_private(version["config"], now))
        cfg["id"] = agent_id
        before = versions.latest(path)
        is_active = (config.active_agent() or {}).get("id") == agent_id
        out = await save(cfg, make_active=is_active)
        newest = versions.latest(path)
        if newest != before:
            versions.set_note(path, newest, f"Went back to version {number}")
        return {**out, "version": newest}

    return router
