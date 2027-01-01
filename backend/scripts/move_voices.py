"""Give every OpenAI agent that still speaks with an OpenAI voice a Gemini one.

OpenAI ends its three voice models on 6 January 2027. From that day an agent
that names one cannot take a voice call. This changes the voice only: OpenAI
still listens and thinks. Google then receives the text of each reply, so run
it with --apply only when that is allowed for the agents it lists.

From the repo's top folder:

    docker compose exec api uv run python scripts/move_voices.py
    docker compose exec api uv run python scripts/move_voices.py --apply

Without --apply it lists the agents and changes nothing. Each change is kept
as an earlier version, so Edit agent can go back to it.

    --agent <id>     only this agent (repeat for more)
    --voice Charon   the same voice for all of them, instead of the closest one

Exit code 0 when no OpenAI voice is left, 1 when there is, 2 when it could not run.
"""

import argparse
import asyncio
import copy
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

import catalog  # noqa: E402
import config  # noqa: E402


def moved(cfg: dict, voice: str = "") -> dict | None:
    """The agent with a Gemini voice, or None when it has no OpenAI voice."""
    if cfg.get("provider", "openai") != "openai":
        return None
    now = config.openai_agent_voice(cfg)
    if now["provider"] != "openai":
        return None
    out = copy.deepcopy(cfg)
    out["tts"] = {
        **(cfg.get("tts") or {}),
        "provider": "gemini",
        "model": catalog.get("gemini_defaults")["tts_model"],
        "voice": voice or catalog.gemini_voice_for(now["voice"]),
    }
    return out


def agents(only: list[str]) -> list[dict]:
    """Saved agents, and the active one when it was never saved by itself."""
    found = {}
    for row in config.list_saved_agents():
        cfg = config.load_saved_agent(row["id"])
        if cfg:
            found[row["id"]] = cfg
    active = config.active_agent()
    if active:
        found.setdefault(active.get("id") or "", active)
    return [c for i, c in found.items() if not only or i in only]


def run(only: list[str], voice: str, apply: bool) -> int:
    allowed = catalog.get("gemini_models").get("voices") or []
    if voice and voice not in allowed:
        print(f"'{voice}' is not one of Arya's Gemini voices: {', '.join(allowed)}.")
        return 2
    todo = [(c, m) for c in agents(only) if (m := moved(c, voice))]
    if not todo:
        print("No agent here speaks with an OpenAI voice.")
        return 0
    if apply and not config.load_keys().get("gemini"):
        print("The Google API key is missing. Save it in Edit agent, then run this"
              " again. Nothing was changed.")
        return 2
    active = config.active_agent() or {}
    for cfg, new in todo:
        was, now = config.openai_agent_voice(cfg), config.openai_agent_voice(new)
        print(f"{cfg.get('name') or cfg.get('id')} ({cfg.get('id')}):"
              f" {was['voice']} ({was['model']}) -> {now['voice']} ({now['model']})")
        if not apply:
            continue
        # The active agent has a file of its own, which the next test call
        # reads. It can hold unsaved-elsewhere edits, so only its voice moves.
        if active.get("id") == cfg.get("id") and (act := moved(active, voice)):
            config.save_active(act)
        if config.load_saved_agent(cfg.get("id") or ""):
            config.save_agent(new)
    if apply:
        print(f"\nChanged {len(todo)}. Make a test call to each one and listen.")
        return 0
    print(f"\n{len(todo)} to change. Nothing was changed. Run again with --apply.")
    return 1


async def _stored_catalogs() -> None:
    """The model list this install really uses; the built-in one without it."""
    import db

    try:
        pool = await asyncio.wait_for(db.get_pool(config.database_url()), 10)
        await catalog.refresh(pool, force=True)
    except Exception as e:
        print(f"(database not reached, using the built-in model list: {e})")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--agent", action="append", default=[])
    p.add_argument("--voice", default="")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    asyncio.run(_stored_catalogs())
    sys.exit(run(a.agent, a.voice, a.apply))
