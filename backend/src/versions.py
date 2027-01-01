"""Earlier versions of a saved agent, so a bad edit is never permanent.

Files, not a Postgres table: the agent itself is a file in backend/data/agents,
and its history should be written, backed up and deleted together with it, also
when the database is down. One JSON per version:

  agents/versions/<agent id>/<number>.json   {saved_at, note, config}

config.save_agent() calls keep() before and after it writes, so every way an
agent can change is covered, and an agent saved before this existed (or edited
by hand) has its old config kept too. No FastAPI, no DB.
"""

import copy
import datetime
import json
import logging
import pathlib
import re
import shutil

import catalog

logger = logging.getLogger("versions")

KEEP = 50
NOTE_MAX = 200

# Provider keys and connector credentials live elsewhere, so a config should
# hold none of these. A config is free-form JSON though, and an address can
# carry a password, so both are left out of a version on the way in.
_PRIVATE_KEY = re.compile(
    r"(api[_-]?key|(^|[_-])key|token|secret|password|credentials?|authorization|dsn)$",
    re.I)
_URL_LOGIN = re.compile(r"^(\w+://)[^/\s]*@(?=\S*$)")


def without_private(value):
    """A copy of a config (or part of one) with nothing secret in it."""
    if isinstance(value, dict):
        return {k: without_private(v) for k, v in value.items()
                if not _PRIVATE_KEY.search(k)}
    if isinstance(value, list):
        return [without_private(v) for v in value]
    if isinstance(value, str):
        return _URL_LOGIN.sub(r"\1", value)
    return value


def with_private(version, current):
    """The version's config with what without_private() left out taken from
    the agent as it is now, so going back never drops a login in use."""
    if isinstance(version, dict) and isinstance(current, dict):
        out = {k: with_private(v, current.get(k)) for k, v in version.items()}
        return out | {k: copy.deepcopy(v) for k, v in current.items()
                      if _PRIVATE_KEY.search(k)}
    if isinstance(current, str) and version == without_private(current):
        return current
    return version


# ─── the files ──────────────────────────────────────────────────────────────

def _folder(agent_path: pathlib.Path) -> pathlib.Path:
    return agent_path.parent / "versions" / agent_path.stem


def _numbers(folder: pathlib.Path) -> list[int]:
    if not folder.is_dir():
        return []
    return sorted(int(p.stem) for p in folder.glob("*.json")
                  if re.fullmatch(r"[0-9]+", p.stem))


def _write(path: pathlib.Path, version: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(version, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def read(agent_path: pathlib.Path, number: int) -> dict | None:
    try:
        version = json.loads((_folder(agent_path) / f"{number}.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None
    return {"number": number, **version}


def latest(agent_path: pathlib.Path) -> int:
    """The newest version's number, 0 when there is none."""
    return max(_numbers(_folder(agent_path)), default=0)


def list_all(agent_path: pathlib.Path) -> list[dict]:
    """Every readable version, newest first."""
    numbers = reversed(_numbers(_folder(agent_path)))
    return [v for n in numbers if (v := read(agent_path, n))]


def keep(agent_path: pathlib.Path) -> None:
    """Record what the agent's file holds now, unless the newest version
    already says the same. Never raises: a full disk must not turn a good
    save into an error."""
    try:
        if not agent_path.is_file():
            return
        cfg = without_private(json.loads(agent_path.read_text()))
        newest = latest(agent_path)
        if newest and (read(agent_path, newest) or {}).get("config") == cfg:
            return
        saved = datetime.datetime.fromtimestamp(
            agent_path.stat().st_mtime, datetime.timezone.utc)
        folder = _folder(agent_path)
        _write(folder / f"{newest + 1}.json",
               {"saved_at": saved.isoformat(), "note": "", "config": cfg})
        for old in _numbers(folder)[:-KEEP]:
            (folder / f"{old}.json").unlink(missing_ok=True)
    except (OSError, ValueError) as e:
        logger.warning(f"no version kept for agent '{agent_path.stem}': {e}")


def set_note(agent_path: pathlib.Path, number: int, note: str) -> dict | None:
    version = read(agent_path, number)
    if version is None:
        return None
    version["note"] = note.strip()[:NOTE_MAX]
    _write(_folder(agent_path) / f"{number}.json",
           {k: v for k, v in version.items() if k != "number"})
    return version


def delete_all(agent_path: pathlib.Path) -> None:
    folder = _folder(agent_path)
    shutil.rmtree(folder, ignore_errors=True)
    if folder.exists():
        logger.warning(f"versions of agent '{agent_path.stem}' were not all deleted")


# ─── what differs ───────────────────────────────────────────────────────────
# Setting -> its name on the Edit agent screen, in that screen's order. The
# longest matching path wins, so "rag" covers everything under it.

_EARS, _BRAIN, _VOICE = (
    "Ears (speech to text)", "Brain (language model)", "Voice (text to speech)")
LABELS = {
    "name": "Agent name",
    "business.business_name": "Business name",
    "greeting": "First message",
    "openers": "Quick replies",
    "provider": "Voice provider",
    "stt.model": _EARS,
    "groq.stt_model": _EARS,
    "local.stt_model": _EARS,
    "local.vllm.stt_url": _EARS,
    "local.vllm.stt_model": _EARS,
    "llm": _BRAIN,
    "llm.backup": "Backup language model",
    "groq.llm_model": _BRAIN,
    "gemini.llm_model": _BRAIN,
    "local.llm_model": _BRAIN,
    "local.ollama": _BRAIN,
    "local.vllm": _BRAIN,
    "tts": _VOICE,
    "groq.tts_model": _VOICE,
    "gemini.tts_model": _VOICE,
    "local.vllm.tts_url": _VOICE,
    "local.vllm.tts_model": _VOICE,
    "tts.provider": _VOICE,
    "tts.voice": "Speaking voice",
    "groq.voice": "Speaking voice",
    "gemini.voice": "Speaking voice",
    "local.voice": "Speaking voice",
    "gemini.expressive": "Expressive delivery",
    "local.backend": "Backend",
    "stt.language": "Caller's language",
    "session.inactivity_timeout_s": "End the call after silence",
    "stt.vocabulary": "Names and words to listen for",
    "turn_detection": "Turn detection",
    "rag": "Knowledge base",
    "business.website": "Website",
    "business.website_context": "Website",
    "tools.web_search": "Web search",
    "search": "Web search",
    "connectors": "Connectors",
    "memory": "Memory",
    "evals": "Evaluation",
    "call_results": "Call results sent to your own system",
    "instructions": "Instructions (the prompt)",
    "business": "Business details",
}
_ORDER = list(dict.fromkeys(LABELS.values()))


def _label(path: str) -> str:
    probe = path
    while probe:
        if probe in LABELS:
            return LABELS[probe]
        probe = probe.rpartition(".")[0]
    top, _, rest = path.partition(".")
    if top == "tools" and rest:
        entry = catalog.get("tool_catalog").get(rest) or {}
        return entry.get("label") or f"{rest.replace('_', ' ').capitalize()} tools"
    return top.replace("_", " ").capitalize()


def _blank_to_dict(value):
    return {} if value is None or value == "" else value


def _paths(a, b, path: str = ""):
    """Dotted paths whose values differ. A setting left out and one left
    blank mean the same thing to a call, so they do not count."""
    a, b = _blank_to_dict(a), _blank_to_dict(b)
    if isinstance(a, dict) and isinstance(b, dict):
        for k in dict.fromkeys([*a, *b]):
            yield from _paths(a.get(k), b.get(k), f"{path}.{k}" if path else k)
    elif a != b:
        yield path


def changes(old: dict, new: dict) -> list[str]:
    """Names of the settings that differ between two configs."""
    old, new = without_private(old), without_private(new)
    for cfg in (old, new):  # an empty list is no connectors, like none at all
        cfg["connectors"] = cfg.get("connectors") or None
    names = dict.fromkeys(_label(p) for p in _paths(old, new))
    return sorted(names, key=lambda n: _ORDER.index(n) if n in _ORDER else len(_ORDER))
