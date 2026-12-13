# CourseCompass

An AI academic planner for Cornell CS students (Engineering and Arts & Sciences). Students see their degree as a prerequisite graph, edit it directly or ask an AI advisor for changes, and get course recommendations that fit their goals. A deterministic planner decides what's valid; the advisor (an OpenAI or Claude model) can only read the plan and propose changes for the student to approve.

CS 4701 project by Ajay Parthibha, Aryan Kumar and Mohit Soni.

## Moving parts

- **`web/`**: React frontend (graph, advisor chat, onboarding, explore, profile)
- **`backend/app/`**: FastAPI app
  - `planner/`: plan validation and requirement checks (the source of truth for what's allowed)
    - `solver/`: the CP-SAT model behind the exact audit and minimal-change plan repair (global, or local-first: only the neighbourhood of a change, widening when needed)
    - `recommend.py`: ranks a slot's eligible courses (and the external specialization's areas) by the student's profile and plan, with a reason for each point
    - `elicit.py`: decides whether a question is worth asking before recommending, by checking how much each likely answer would change the top picks
  - `advisor/`: LLM tool-use loop and the tools it can call (also served over MCP); `providers.py` runs it on OpenAI, Claude, or a scripted stand-in for tests
  - `catalog/`, `requirements/`: course data and degree rules
  - `onboarding.py`, `transcript.py`: reading pasted history and the unofficial transcript; `onboarding_model.py` asks the model about lines the regex can't read, choosing only among roster courses with that number, for the student to confirm
- **`data/`**: course snapshot from the Class Roster API and degree rules as YAML, by college and catalog year (Engineering and Arts & Sciences, 2023-24 and 2024-25). Each file names its sources and lists what it doesn't model in `notes`.
- **`eval/`**: evaluation scenarios, the runners, and `verifier/`, a second plan checker written apart from the planner

## Evaluation

Scenarios are in `eval/scenarios.yaml` (solver and question-asking, both colleges), `eval/advisor_scenarios.yaml` (the real advisor) and `eval/memory_scenarios.yaml`. Each one says what a student has taken, what they ask, and the expected outcome, with the reason in its notes. 20 are held out (`split: heldout`) and frozen: `eval/heldout.lock` fails the tests if one changes.

The whole evaluation, one version of the code, on the held-out set:

```bash
cd eval
uv run python -m harness.report                  # solver experiments, no model needed
uv run python -m harness.report --with-llm --provider anthropic --repeats 5
```

It writes `eval/results/<stamp>-report/` with a CSV per experiment and `report.md`. The pieces run on their own too:

```bash
uv run python -m harness.run --mode repair_compare   # local-first vs global repair vs rebuild
uv run python -m harness.run --mode validate         # baseline: apply the edit as asked, then check it
uv run python -m harness.run --mode elicit           # ask only when it matters (also elicit_fixed, elicit_never)
uv run python -m harness.advisor --repeats 5         # planner-backed advisor vs the LLM alone
uv run python -m harness.memory --repeats 3          # memory on vs off, with the grounding judge
uv run python -m harness.grounding sample results/<stamp>-memory.jsonl   # replies to check by hand
```

`harness.run` and `harness.advisor` take `--split heldout` or `--split dev` (the report takes `--split all` too). Every row records the commit; LLM rows also record the provider, model, tokens and tool calls, and the summaries price them.

Browser tests (`web/`): `npm run test:smoke` checks each screen against the sample data; `npm run test:e2e` runs the whole student flow for both colleges against the real API, with the scripted advisor.

## Getting started

```bash
cp .env.example .env    # pick the advisor's provider and add its key
docker compose up --build
```

Open http://localhost:5173 and sign in with any code (e.g. `TEST-1`). Code changes reload automatically.

To work on the UI with sample data and a scripted advisor: `VITE_MOCK=1 docker compose up`.
