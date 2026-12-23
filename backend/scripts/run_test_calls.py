"""Play a set of scripted test calls against one agent: pass or fail for each.

Text only, with the agent's real instructions and model. No tool runs for
real and nothing is stored; see src/test_calls.py. The guide to writing a
set is docs/TEST-CALLS.md.

From the repo's top folder:

    python backend/scripts/run_test_calls.py --agent <id> --set <file>
    python backend/scripts/run_test_calls.py --agent <id> --set <file> --need 23

--agent is a saved agent's id, or a template's (appointments).

Exit code 0 when enough tests pass, 1 when not, 2 when the set could not run.
"""

import argparse
import asyncio
import json
import logging
import pathlib
import sys
import textwrap

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

# Before the worker's modules, which log every tool and lookup.
logging.basicConfig(level=logging.ERROR, format="%(levelname)s %(name)s: %(message)s")

import config  # noqa: E402
import test_calls  # noqa: E402


def load_agent(agent_id: str) -> tuple[dict | None, list[str]]:
    cfg = config.load_saved_agent(agent_id)
    if cfg is not None:
        return cfg, []
    cfg = config.load_template(agent_id)
    if cfg is None:
        return None, []
    business = cfg.setdefault("business", {})
    business["business_name"] = business.get("business_name") or "Example Company"
    return cfg, [f"This is the shipped template '{agent_id}', not a saved agent."]


def table(report: dict) -> str:
    """One line per call and per turn, with the answer and what failed."""
    agent = report["agent"]
    lines = [
        f"Test calls: {report['set'] or 'unnamed set'}",
        f"Agent: {agent['name']} ({agent['id']}), {agent['provider']} {agent['model']}",
        "", f"{'RESULT':<8}{'TIME':>7}  TEST",
    ]

    def row(result: str, seconds: float, text: str) -> None:
        lines.append(f"{result:<8}{seconds:>6.1f}s  {text}")

    def detail(text: str) -> None:
        lines.extend(textwrap.wrap(" ".join(text.split()), 100, initial_indent=" " * 21,
                                   subsequent_indent=" " * 23))

    for test in report["tests"]:
        row("pass" if test["passed"] else "FAIL", test["seconds"],
            f"{test['id']}: {test['title']}")
        for turn in test["turns"]:
            ran = ", ".join(t["tool"] for t in turn["tools_ran"]) or "none"
            row("  ok" if turn["passed"] else "  fail", turn["seconds"],
                f"  turn {turn['turn']}, tools: {ran}")
            for why in turn["failed"]:
                detail(f"failed: {why}")
            detail(f"answer: {turn['answer'] or '(none)'}")
            if turn["buttons"]:
                detail(f"buttons: {' / '.join(turn['buttons'])}")
            if turn["no_result_for"]:
                detail("note: no test result was given for "
                       + ", ".join(turn["no_result_for"]))
        if test["turns_not_played"]:
            detail(f"{test['turns_not_played']} more turn(s) not played")
    lines += ["", f"{report['total']} calls, {report['passed']} passed,"
              f" {report['failed']} failed. Needed: {report['need']}."
              f" Result: {'PASS' if report['ok'] else 'FAIL'}"]
    lines += [f"Note: {n}" for n in report["notes"]]
    return "\n".join(lines)


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Play scripted test calls against one agent, in text.")
    parser.add_argument("--agent", required=True, help="a saved agent's id, or a template's")
    parser.add_argument("--set", required=True, dest="path", help="the JSON file with the tests")
    parser.add_argument("--need", type=int, help="how many must pass (default: all)")
    parser.add_argument("--report", type=pathlib.Path,
                        help="where the JSON report goes"
                             " (default: backend/metrics/test-calls-<set>.json)")
    args = parser.parse_args(argv)

    try:
        data = test_calls.load_set(args.path)
        cfg, notes = load_agent(args.agent)
        if cfg is None:
            raise test_calls.SetError([f"There is no agent or template '{args.agent}'."])
        rows, about = await test_calls.saved_settings(cfg)
        report = await test_calls.run_set(cfg, config.load_keys(), data, rows=rows,
                                          need=args.need, notes=notes + about)
    except test_calls.SetError as e:
        print("The test calls did not run:", file=sys.stderr)
        for problem in e.problems:
            print(f"- {problem}", file=sys.stderr)
        return 2

    path = args.report or (config.BACKEND_DIR / "metrics"
                           / f"test-calls-{pathlib.Path(args.path).stem}.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(table(report))
    print(f"Report: {path}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
