# Scripted test calls

Before a release, play a fixed set of calls against an agent and get a pass
or a fail for each. A test is a short script: what the caller says, which
tools must or must not run, and which words must or must not be in the
answer. Aim for 25 calls per customer, with at least 23 passing.

**What it tests:** the words the agent says and the tools it uses. The calls
run in text, with the agent's real instructions, model and tool definitions.

**What it does not test:** hearing (accents, noise, a bad line), the voice,
speed on a phone line, or the phone menu. Make a few real calls for those.

**A test is safe to run.** No tool runs for real: no booking, no email, no
database write, no call to a connected system. Each tool gives back the
made-up result you wrote. Nothing is saved to History or the Dashboard. The
only outside service used is the agent's own language model, which costs the
same as a typed chat of that length.

## Run a set

On your own machine, from the top folder of the repo:

```bash
cd backend && uv sync && cd ..
backend/.venv/bin/python backend/scripts/run_test_calls.py --agent appointments --set backend/agents/test-calls/appointments.json
```

With Docker, put your set in `backend/data/test-calls/`, which the container
can see and git ignores:

```bash
docker compose exec agent-worker uv run python scripts/run_test_calls.py \
  --agent agent-1a2b3c4d --set data/test-calls/clinic.json --need 23 \
  --report data/test-calls/clinic-report.json
```

| Option | Meaning |
|---|---|
| `--agent` | The agent's id: the name of its file in `backend/data/agents/`, without `.json`. A template's id works too |
| `--set` | Your JSON file |
| `--need` | How many tests must pass. Left out, all of them |
| `--report` | Where the JSON report goes. Left out: `backend/metrics/test-calls-<set>.json`, replaced on each run |

The exit code is 0 when enough tests passed, 1 when not, and 2 when the set
could not run (a mistake in the file, no such agent, no model key).

## Write a set

Copy [`backend/agents/test-calls/appointments.json`](../backend/agents/test-calls/appointments.json),
five calls for the Patient Scheduling template, and change it. One test looks
like this:

```json
{
  "name": "Front desk",
  "tool_results": {
    "check_openings": "On that day there is 10 AM or 2 PM open.",
    "book_appointment": "Booked. The reference is AP-4-8-2-1."
  },
  "tests": [
    {
      "id": "books-only-after-yes",
      "title": "Reads the details back and books only after a yes",
      "turns": [
        {
          "caller": "Book a consultation on Tuesday at 2 PM. I am Sara Malik.",
          "tools_must_not_run": ["book_appointment"],
          "answer_has_all": ["2 PM"]
        },
        {
          "caller": "Yes, please book it.",
          "tools_must_run": ["book_appointment"]
        }
      ]
    }
  ]
}
```

Each test is a new call. The greeting has already been said when the first
turn starts. A turn needs `caller`; the checks are optional, but a test needs
at least one.

| Check | Passes when |
|---|---|
| `tools_must_run` | Every tool in the list ran in this turn |
| `tools_must_not_run` | None of them ran in this turn |
| `answer_has_all` | The answer has every phrase |
| `answer_has_any` | The answer has at least one of the phrases |
| `answer_has_none` | The answer has none of them |

**Phrases.** Capital letters do not matter, and `10 AM`, `ten AM` and
`10 a.m.` count as the same. Whole words only: `book` does not match
`booked`, so list both under `answer_has_any`. The model words its answers
differently each time, so check short facts (a time, a price, a name), not
sentences. Choice buttons shown on screen count as part of the answer.

**Tool results.** Results at the top are for every test. A test can have its
own `tool_results`, which win. Write what the real tool would say; a block in
`{ }` works too. A tool you gave no result tells the agent "No test result
was given", and the report names it. Two tools work without one:
`ask_choice` (buttons) and `get_current_date` (today).

**Tool names.** If you name a tool the agent does not have, the run stops and
lists the ones it has.

**Tools that ask first.** A connected system's booking, sending or changing
tool waits for the caller's yes, in a test as on a call. It counts as run
only after that, so put `tools_must_run` on the turn with the yes.

## Read the result

The table shows, for every turn, the time it took, the tools that ran, the
answer, and each check that failed. The JSON report has the same, plus the
details the agent passed to each tool. The time is the model's time in text,
not what a caller on the phone would wait.

The model can answer the same words differently on another run. If a test
passes only sometimes, read its answers before you loosen the check.

## Limits

- **Documents are not searched.** An agent with a knowledge base is told that
  nothing was found. Do not test answers that come from documents this way.
- **Memory** of earlier calls is not read or written.
- **Connected systems are not contacted.** For Cal.com, Duffel and Postgres
  the agent sees the exact tool definitions. For any other server it sees
  only the tool names and short descriptions saved when you pressed Test, so
  wrong details passed to those tools are not noticed.
- **All ticked tools are on**, as in your own Test call. A visitor on your
  website gets only the ones you marked public.
- The agent's spoken wording is tested, not its WhatsApp wording.
