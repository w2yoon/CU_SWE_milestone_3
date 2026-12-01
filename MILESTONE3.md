# Milestone 3: agent improvements

This PR adds three improvements to mini-swe-agent for the Slack-clone task: an `api-coverage` tool, working
memory and a contract ledger. All live in the agent, so `/spec` stays empty. The final configuration has the
tool and memory on and the ledger **off** (see "Ledger evaluation"). This file documents what changed, how to
switch each improvement on or off, and what we saw in the runs. It is not the final report.

## Switches

The improvements are controlled by three flags in the `agent:` section of
`tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml`:

| Flag | Turns on |
| --- | --- |
| `api_coverage_tool` | the `api-coverage` command and its prompt section |
| `memory` | notes file, budget meter, context trimming, early-submit hold |
| `contract_ledger` | the `contract-ledger` command, its prompt section, submit hold, gap notes |

`api_coverage_tool` and `memory` are `true` and `contract_ledger` is `false` in this PR. With all three
`false`, the prompt is the original prompt, character for character, and the agent behaves exactly as before.
The code is the same in every setting. With the current flags the rendered prompt is identical to the one on
`main`.

## Improvement 1: `api-coverage` tool

A command the agent can run inside its container
(`mini-swe-agent/src/minisweagent/tools/api_coverage.py`). It is installed as a console script through
`mini-swe-agent/pyproject.toml`, and `DefaultAgent` enables it when the flag is on.

In under 30 seconds it probes the running cluster on `127.0.0.1`:

- **Routes (81 probes):** one request per route in the `instruction.md` contract. It also checks health on
  all three nodes, Redis, `/app/start.sh`, the WebSocket (bad-token rejection, subscribe, cross-node
  `message.created`), IRC registration and the pinned `data-testid` hooks in the HTML at `/`.
- **Behaviour rules (35 probes):** permissions, validation, pagination cursors, edits and deletes,
  reactions, mentions, read state, search, slash commands, file limits, dense `event_id` and resume, and the
  IRC bridge.
- **`--resilience`:** kills the process on `:8001` and `redis-server`, then checks that the other nodes keep
  serving and that `/app/start.sh` restarts both.

It prints one summary line, a score per area, and one line for each probe that is `DOWN`, `ERROR`,
`MISSING`, `WRONG` or `SKIPPED`. It is written from `instruction.md` only, not from the Milestone 2 checks.

**Problem it targets:** with an empty `/spec`, the agent has no way to see which parts of the contract it
has not built yet.

## Improvement 2: working memory

Changes to the agent loop in `mini-swe-agent/src/minisweagent/agents/default.py`, plus one line in
`interactive.py` so the hold also applies to the agent class the harness uses.

1. **Notes and meter.** The prompt asks the agent to keep `/app/NOTES.md`. After every command, the agent
   sees a `<memory>` block with the step number, minutes used of 50, cost so far of $3, and the current
   notes (up to 3,000 characters).
2. **Context trimming.** The newest 8 steps are kept in full. Older messages are cut to their first and last
   300 characters before they are sent to the model. The saved trajectory keeps everything.
3. **Early-submit hold.** A submit sent while less than 60% of both the time and the budget is used is held
   back, up to 3 times per run. The agent is asked to check its notes against the task first.

**Problem it targets:** in baseline runs the agent stopped after about 2 minutes and $0.09, with most of
its time and budget unused.

## Improvement 3: contract ledger (implemented and evaluated, off in the final configuration)

A checklist of the `instruction.md` contract that the harness keeps and checks
(`mini-swe-agent/src/minisweagent/tools/contract_ledger.py`, flag `contract_ledger`, default `false`).
108 rules, one line each, rewritten by hand from `instruction.md` only (no app code).

- `contract-ledger` lists the open rules. `contract-ledger check ID -- '<command>'` runs the command itself
  and closes the rule only if the command (or the script file it runs) names the rule's subject and the real
  output contains the expected token. Status codes (`403`, `409`, ...) must be on an output line that also
  names the subject, so an unrelated `403` elsewhere in the output does not count. `skip ID <reason>` closes
  a rule the agent chose not to build.
- A submit while rules are open is held back, at most 2 times, only while less than 85% of the time and
  budget is used. The hold shows the open count per area, one example rule per area, and the time and cost used.
- When 40% and again when 60% of the time or budget is used (the larger of the two), the next prompt gets
  one `<ledger>` note that names the areas in which no rule has been checked or skipped yet, with one rule
  from each: "build it if it is missing, test it if it works". The note is stored in the trajectory
  (`extra.ledger_gap_note`). Replayed on one earlier run (memory + ledger), it would have named slash
  commands, mentions, WebSocket, IRC, the UI hooks and four small areas at 14 minutes / $1.21 (of $3). That
  replay shows what the note would have said and when, not whether the agent would act on it.
- `check` skips a line with a failure word (`absent`, `missing`, `fail`, `wrong`) and, for a rule that
  does not expect an error status, a line that shows a 4xx/5xx status. At most 8 skips.
- With the flag on, the `<memory>` meter also shows `ledger N/108 verified`.

**Problem it targets:** 48 checks failed in all of 7 of the 8 first runs (46 if all 8 are counted).
We left out `2026-11-22__16-30-41` (tool only, run 2, score 40) from the 7: it was submitted normally, but in
our re-check 76 of its requests got no HTTP status (`000`, against 1 to 11 in every other run), so we could not
tell app failures from re-check failures. For several of them the agent never built the
feature: `@channel`, `@here`, `reaction.*`, `message.updated/deleted` and `user.updated` appear
in no command of any run, so those parts of the contract were never built. Permission errors (403) were
rarely tested. Nothing in the loop walked the contract rule by rule.

**What it does not do:** a closed rule means "exercised, and the expected token was printed". It does not
prove the behaviour is right (ordering, pagination and mention contents are not checked). A replay of the 7
old runs through the matcher still closed 47 rules that our M2 checks fail (pins ordering and paging,
mention contents, dense `event_id`), so treat closure as weak evidence. The permission rules that used to
close by coincidence (private pins 403, member listing invitations 403) now stay open.

The ledger is evaluated in "Ledger evaluation" below. Result: no measurable gain on top of tool + memory, so
it is switched off in the final configuration. The code and tests stay in the repo.

## First results

8 runs on GPT 5.6 Luna, 2 per setting. Each final app was re-checked in a fresh container against 244
rules (the Milestone 0 boot checks plus our Milestone 2 checks for components A to E). The job folders are
in `tasks/slack-clone-course/jobs/2026-11-22__*`.

| Setting | Run 1 | Run 2 | Mean | Mean cost |
| --- | --- | --- | --- | --- |
| Baseline | 54 | 70 | 62 | $0.09 |
| Tool only | 95 | 28 | 61.5 | $0.33 |
| Memory only | 145 | 156 | 150.5 | $1.81 |
| Both | 146 | 134 | 140 | $1.58 |

- Memory more than doubles the baseline in both runs. The hold stops the early "done", and trimming
  roughly halves the input tokens, which keeps the longer runs under $3.
- The tool alone is inconsistent. It finds the failures, but without memory the agent still submits early.
- Both together score close to memory alone.
- The browser UI flows fail in every setting.

Total cost of the 8 runs: $7.62.

## Ledger evaluation

Same task, model (GPT 5.6 Luna), OpenAI platform, 50 min, $3 cap. Score = number of `PASS` lines when the final
app is re-checked with our Milestone 2 checks (not the hidden Milestone 3 grader). Two runs per setting.

| Setting | Run 1 | Run 2 | Mean | Cost |
| --- | --- | --- | --- | --- |
| Baseline | 91 | 108 | 99.5 | $0.09, $0.08 |
| Tool only | 171 | 40 | 105.5 | $0.43, $0.23 |
| Memory only | 211 | 175 | 193 | $2.06, $1.56 |
| Tool + memory | 170 | 188 | 179 | $1.06, $2.10 |
| Ledger only | 173 | 159 | 166 | $0.40, $1.65 |
| All three | 192 | 144 | 168 | $1.76, $2.56 |

Job folders and their `/spec` copies. The jobs are in `tasks/slack-clone-course/jobs/`. For these six runs `/spec`
held `milestone-3-specs/README.md` (the "no specs" note, unchanged since the first PR), and each folder in
`spec-copies/` has a copy of it. The 8 first runs (`2026-11-22__*`, folders `A-*`, `B-*`, `M-*`, `T-*`) had an
empty `/spec`, so their `spec-copies/` folders hold only `.gitkeep`.

| Run | Job folder | `spec-copies/` folder |
| --- | --- | --- |
| Ledger only, run 1 | `2026-11-29__13-49-11` | `ledger-only-1` |
| Ledger only, run 2 | `2026-11-29__14-27-03` | `ledger-only-2` |
| All three, run 1 | `2026-11-29__13-57-15` | `all-three-1` |
| All three, run 2 | `2026-11-29__14-43-42` | `all-three-2` |
| Pilot: ledger only (36 at $0.62) | `2026-11-29__03-30-42` | `pilot-ledger-only` |
| Pilot: memory + ledger (197 at $2.78) | `2026-11-29__04-03-33` | `pilot-memory-ledger` |

The pilots ran on earlier versions of the ledger code (before the failure-word filter and skip cap for the first,
before the gap notes for the second) and are not part of the results table. Scores in this table are
not comparable with the "First results" table, which used a different re-check (244 rules).

What this does and does not show:

- Ledger only scores above Baseline, but those runs also ran longer, and the ledger's submit hold alone can
  explain that. The runs cannot separate the effect of the checklist from the effect of the hold.
- On top of tool + memory the ledger did not help: All three averages 168 against 179, and costs about 37%
  more ($2.16 against $1.58 on average). The difference is smaller than the spread inside one setting
  (tool only: 171 and 40), so it is not a measured loss either. With n=2 nothing here is significant.
- A closed rule means "exercised, expected token printed", not "correct". The All runs closed 108/108 and 53/108
  rules and scored 192 and 144, which is consistent with the ledger helping, but longer runs also close more
  rules, so this is not evidence.
- Every run used OpenAI; none hit a credit failure.

Decision: leave `contract_ledger: false` in the final configuration, because there is no demonstrated gain
over tool + memory and it adds cost and complexity. Turn it on by setting the flag to `true` in the yaml.

## Files changed

- `mini-swe-agent/src/minisweagent/tools/__init__.py`, `tools/api_coverage.py` (new): the tool
- `mini-swe-agent/pyproject.toml`: `api-coverage` and `contract-ledger` console scripts
- `mini-swe-agent/src/minisweagent/tools/contract_ledger.py`, `mini-swe-agent/tests/tools/` (new): the ledger and its tests
- `mini-swe-agent/src/minisweagent/agents/default.py`: memory, and the switch for the tool
- `mini-swe-agent/src/minisweagent/agents/interactive.py`: applies the hold in the harness's agent class
- the luna yaml above: prompt sections and the three flags (`contract_ledger` is `false`)
- `milestone-3-specs/README.md` (new): says `/spec` holds no specs
- `spec-copies/` and `tasks/slack-clone-course/jobs/2026-11-22__*` and `2026-11-29__*`: all runs (8 first runs, 4 ledger runs, 2 pilots) and the `/spec` copy of each

## How to run

From the repo root, with the course setup done (Docker, `uv`, OpenAI key in `dev.env`):

```bash
uv sync
cd tasks/slack-clone-course/student-files
ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-3-specs spec
./run_student_openai.sh 3
```

If `No module named 'mini_swe_agent_local'` appears, run `uv sync --reinstall-package long-horizon` from the
repo root first. To try one improvement on its own, set the other flag to `false` in the yaml.
