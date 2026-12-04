# Milestone 3 report

- Name(s): Jiahao Chen Zhou, Seoyoon Jeong
- UNI(s): jc6980, sj3477

## 1. Implementation

All improvements are built into the agent (`mini-swe-agent/`) and described in the agent's prompt
(`agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml`). None of them puts specs in `/spec`. Each
improvement is switched on by one flag in the `agent:` section of that yaml (`api_coverage_tool`, `memory`,
`contract_ledger`, `submit_check`), and its prompt text sits inside a Jinja `{% if %}` block. With every flag off, the
rendered prompt is the original prompt, character for character, and the agent code behaves exactly as
before. Only the flags change between settings.

**Final setup: Improvements 2 and 4, memory + submit check** (`memory: true`, `submit_check: true`,
`api_coverage_tool: false`, `contract_ledger: false`). This is the setting the README calls "All
improvements": it is what the yaml in the repo runs and what staff replay. It is the best of the
combinations we ran (see Analysis). We did not run all four flags together: the largest stack we ran (tool +
memory + ledger, "All three" in the tables) scored below memory alone, so the final setup keeps only the two
improvements that help together. Improvement 1 (the tool as a command for the agent) and Improvement 3 (the contract ledger) did
not add anything on top of memory, so they are off in the final setup. The submit check runs Improvement 1's
probes, so that code is still used. All code and tests stay in the repo.

### Improvement 1 (built and tested, not in the final setup as a command): `api-coverage`, a contract-coverage tool

- **What it is:** a new command built into the agent,
  `mini-swe-agent/src/minisweagent/tools/api_coverage.py`. It is registered as a console script in
  `mini-swe-agent/pyproject.toml`, so it is on the agent's `PATH` inside the container. The agent code turns
  it on for the run (`DefaultAgent.__init__` sets `MSWEA_API_COVERAGE=1` when `api_coverage_tool` is true),
  and the prompt describes it. In under 30 seconds it drives the running cluster on `127.0.0.1`:
  - **Routes (81 probes):** one request per route of the `instruction.md` API contract, checking the status
    code and the top-level envelope key. It also checks health and `node_id` on all three nodes, Redis on
    `:6379`, `/app/start.sh`, WebSocket bad-token rejection, subscribe and cross-node `message.created`,
    IRC registration (`001`–`005`, `422`), `JOIN`, `421` and `464`, and the pinned `data-testid`, DOM ids
    and `data-button-role` attributes in the HTML served at `/`.
  - **Behaviour rules (35 probes):** one short sequence per key rule: role permissions (guest, member,
    admin, owner), validation `400`s, cursor pagination across nodes, edit/delete rules, idempotent
    reactions, mentions, read-state counts, search scoping, slash commands, the 10 MiB limit, file
    ownership, dense `event_id` across nodes, `resume` replay, and the IRC↔web bridge in both directions.
  - **`--resilience` (4 more rules):** SIGKILLs the process that owns `:8001`, then `redis-server` (found by
    port, never by name). It checks that the other nodes keep answering and that `/app/start.sh` respawns
    both.

  It prints one summary line (`routes: x/81 OK | behaviour rules: y/35 OK`), a per-area score, and one line
  per probe that is `DOWN`, `ERROR` (5xx), `MISSING` (route not served), `WRONG` or `SKIPPED`. The tool is
  written from `instruction.md` only. It is not the Milestone 2 check suite, and it contains no app code.
- **Why/how it is new:** with an empty `/spec`, the agent has only the contract in `instruction.md` and no
  way to see which parts of it are still unbuilt. Our Milestone 2 checks were per-component rule scripts
  written next to our specs and handed to the agent in `/spec`. This is a different mechanism: a tool that
  ships inside the agent, works with no spec, and maps coverage of the whole contract in one call. Milestones
  0 to 2 had no agent-side tool of any kind.

### Improvement 2: working memory, with a budget meter, context trimming and an early-submit hold

- **What it is:** agent-loop changes in `mini-swe-agent/src/minisweagent/agents/default.py`
  (`prompt_messages`, `memory_block`, `hold_early_submit`), plus one line in `interactive.py` so the hold
  also applies to the agent class that the harness uses. When `memory` is true:
  1. **Notes file.** The prompt asks the agent to keep `/app/NOTES.md` (plan, what is done and verified,
     what fails, facts it will need later). After every command, the agent code appends a `<memory>` block
     to the newest observation, with the step number, minutes used of 50, cost so far of $3, and the current
     content of `/app/NOTES.md` (capped at 3,000 characters).
  2. **Context trimming.** Every model call resends the whole history. The prompt sent to the model keeps
     the newest 8 steps in full and cuts older messages to their first and last 300 characters. The saved
     trajectory keeps everything. Trimming happens in blocks of 10 steps, so the start of the prompt stays
     the same between blocks.
  3. **Early-submit hold.** If the agent submits while it has used less than 60% of both the time and the
     budget, the submit is not executed, up to 3 times per run. The agent is told how much time and budget
     it has used, and asked to compare the contract with its notes and test what is still untested.
- **Why/how it is new:** in our baseline runs the agent stopped after about 2 minutes and $0.09, with most
  of its 50 minutes and $3 unused. It cannot see its time or cost, and it has no record of what it has
  verified, so "the cluster boots" looks like "done". The notes and meter give it that record and a sense of
  budget, trimming keeps the cost per step flat so a longer run stays within $3, and the hold turns an early
  "done" into a check against the notes. In Milestone 2 we only gave the agent static written advice in
  `/spec/README.md`. Nothing tracked its progress or managed its context during the run.

### Improvement 3 (built and tested, not in the final setup): contract ledger

- **What it is:** `mini-swe-agent/src/minisweagent/tools/contract_ledger.py` (console script
  `contract-ledger`, tests in `mini-swe-agent/tests/tools/`), plus agent-loop hooks in `default.py`. It holds
  108 one-line rules rewritten by hand from `instruction.md`. `contract-ledger` lists the open rules.
  `contract-ledger check ID -- '<command>'` runs the command itself and closes the rule only if the command
  (or the script it runs) names the rule's subject and the real output shows the expected token, for
  example a status code on a line that names the thing tested. `skip ID <reason>` closes at most 8 rules the
  agent chose not to build. A submit while rules are open is held back up to 2 times (only while less than
  85% of the time and budget is used), and at 40% and 60% of the time or budget the next prompt names the
  contract areas in which no rule has been checked yet.
- **Why/how it is new:** in our first 8 runs, whole parts of the contract (`@channel`, `@here`,
  `reaction.*`, `message.updated/deleted`, `user.updated`) appear in no command of any run, so they were
  never built. The tool (Improvement 1) samples the contract, and memory (Improvement 2) leaves the plan to
  the agent. The ledger is a full rule-by-rule checklist whose items can only be closed by evidence the
  harness itself checks. Nothing like it existed in Milestones 0 to 2.

### Improvement 4: submit check

- **What it is:** an agent-loop change in `mini-swe-agent/src/minisweagent/agents/default.py`
  (`_submit_check`, called from `hold_early_submit`). When `submit_check` is true and the agent submits, the
  agent code itself runs the probes of Improvement 1 with `--resilience` (routes, behaviour rules, and the
  kill of `:8001` and `redis-server`) against the running cluster. While the report lists `DOWN`, `ERROR`,
  `MISSING` or `WRONG` probes, the submit is not executed, and the agent gets the failing lines. This happens
  up to 4 times per run, and only while less than 90% of the time and budget is used. When memory holds an
  early submit, the same probe list is added to memory's hold message, and that does not use up one of the 4
  holds. The agent cannot run the probes itself in this setting (`api_coverage_tool` is false, so the
  `api-coverage` command is off), and the prompt tells it only that the check exists and what it covers.
- **Why/how it is new:** with the tool, checking was up to the agent. Tool-only runs submitted while their
  own last report still listed failing probes, and tool + memory runs spent many steps re-running the tool
  (43 and 24 times). The submit check moves the same probes from a command the agent may run into a gate the
  harness enforces: the agent pays no steps for it, and it cannot submit past a failing report while holds
  remain. Unlike the ledger's hold, which trusts evidence the agent produces, this one is measured by the
  harness on the live cluster. Milestones 0 to 2 had nothing that checked the app at submit time.

## 2. Experiments

**Settings.** Every run used GPT 5.6 Luna, the course's $3 cap and 50 minutes. The only difference between
settings is the flags, which each run's trajectory records under `info.config.agent`. The 8 runs of
Nov 22 (Baseline, Improvement 1 only, Improvement 2 only, Tool + memory) used the same frozen agent code.
The ledger runs of Nov 29 used the final code, which adds the ledger behind its flag. With the ledger off,
that code renders the same prompt and takes the same code paths as the Nov 22 code. The 2 memory + ledger
runs of Dec 3 used the same final code with `api_coverage_tool: false`, `memory: true`, `contract_ledger: true`.
The 4 submit-check runs of Dec 3 used the submitted code, which adds the submit check behind its flag. With
`submit_check` off, it renders the same prompt and takes the same code paths as before.

`/spec` was empty in the Nov 22 runs (their `spec-copies/` folders hold only `.gitkeep`). In the Nov 29
runs, `/spec` held only `milestone-3-specs/README.md`, a short note that `/spec` has no specs, that the
agent should follow `instruction.md` and the harness tools, and that it must not edit `/spec`
(`spec-copies/ledger-only-*`, `all-three-*`, `pilot-*`). The Dec 3 runs had the same README
(`spec-copies/memory-ledger-*`, `tool-memory-uiprobe-*`, `final-setup-*`, `submit-check-only-*`).

**Checks.** After each run, the agent's final `artifacts/app/` was copied into a fresh container built
from the course image, `/app/start.sh` was started, and we ran:
- the 4 Milestone 0 boot conditions
- Jiahao's Milestone 2 checks in `verbose` mode for components A to E (A 64, B 54, C 49, D 22 and E 51 rules)
- the Milestone 2 regression suite

Each group ran in its own container. "Check results" counts passed rules out of 244 (boot + A to E).
"Ran checks" counts the agent's own checks: `api-coverage` commands (`--resilience` in brackets) and
`contract-ledger check` commands. For the submit-check rows it counts the harness's check runs.

**Final-setup runs for grading:** `2026-12-03__21-48-20` and `2026-12-03__21-50-27` (the two Memory + submit
check rows, repeats 1 and 2; their `/spec` copies are `spec-copies/final-setup-1` and `final-setup-2`). They ran
the final setup (memory + submit check, tool and ledger off), our "All improvements" setting. All other runs,
including the "All three" rows, are comparison settings.

| Setting | Repeat | Job folder | Check results | Cost | Ran checks (times) | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1 | `2026-11-22__15-49-41` | boot 4/4, A 24/64, B 12/54, C 9/49, D 2/22, E 3/51: **54/244** | $0.09 | 0 | yes | submitted on its own after 20 steps (2.5 min); WebSocket rejects real tokens too, so every event check fails |
| Baseline | 2 | `2026-11-22__16-45-02` | boot 4/4, A 28/64, B 17/54, C 10/49, D 4/22, E 7/51: **70/244** | $0.08 | 0 | yes | submitted on its own after 16 steps (1.8 min); same WebSocket failure |
| Improvement 1 only (tool) | 1 | `2026-11-22__15-57-21` | boot 3/4, A 11/64, B 31/54, C 24/49, D 10/22, E 16/51: **95/244** | $0.43 | 9 (1) | yes (its last `api-coverage` showed 10 failing probes) | the whole app is one process, so killing `:8001` took all nodes down; `--resilience` hit the 30 s command limit; the agent restarted the app and submitted at 7.4 min |
| Improvement 1 only (tool) | 2 | `2026-11-22__16-30-41` | boot 3/4, A 16/64, B 2/54, C 1/49, D 1/22, E 5/51: **28/244** | $0.23 | 8 | yes (its last `api-coverage` showed login and `me` as `DOWN`) | the server hung under back-to-back requests; the agent could not reproduce it with single requests and submitted at 6.5 min; in the re-check most logins got no answer |
| Improvement 2 only (memory) | 1 | `2026-11-22__16-09-31` | boot 4/4, A 50/64, B 27/54, C 29/49, D 14/22, E 21/51: **145/244** | $1.56 | 0 | yes | held 3 times (steps 13, 127, 147); the fourth submit went through at 15 min |
| Improvement 2 only (memory) | 2 | `2026-11-22__16-07-36` | boot 4/4, A 55/64, B 32/54, C 24/49, D 20/22, E 21/51: **156/244** | $2.06 | 0 | yes | held once (step 51); later submits came after 60% of the budget was used, so they went through at 19 min |
| Tool + memory | 1 | `2026-11-22__16-28-38` | boot 4/4, A 48/64, B 31/54, C 23/49, D 18/22, E 22/51: **146/244** | $2.10 | 43 (9) | yes (its last `api-coverage` was clean, 116/116) | held twice (steps 87, 166); longest run, 30 min and 197 steps |
| Tool + memory | 2 | `2026-11-22__15-51-50` | boot 4/4, A 45/64, B 21/54, C 24/49, D 17/22, E 23/51: **134/244** | $1.06 | 24 (5) | yes (2 failing probes: cross-node WebSocket, IRC bridge) | held 3 times (steps 62, 108, 119); submitted at 12 min |
| Improvement 3 only (ledger) | 1 | `2026-11-29__13-49-11` | boot 4/4, A 50/64, B 32/54, C 31/49, D 13/22, E 12/51: **142/244** | $0.40 | 18 ledger | yes (60 of 108 rules open) | held twice by the ledger (2 and 3 min); the third submit went through at 6 min |
| Improvement 3 only (ledger) | 2 | `2026-11-29__14-27-03` | boot 4/4, A 39/64, B 18/54, C 25/49, D 16/22, E 14/51: **116/244** | $1.65 | 10 ledger | yes (86 of 108 rules open) | held twice by the ledger (12 and 14 min); submitted at 15 min |
| All three (tool + memory + ledger) | 1 | `2026-11-29__13-57-15` | boot 4/4, A 41/64, B 35/54, C 23/49, D 22/22, E 27/51: **152/244** | $1.76 | 35 (11) + 15 ledger | yes (its own checks were clean: `api-coverage` 116/116, ledger 108/108) | held 3 times by memory and once by the ledger; closed 108/108 rules; submitted at 27 min |
| All three (tool + memory + ledger) | 2 | `2026-11-29__14-43-42` | boot 4/4, A 43/64, B 14/54, C 14/49, D 6/22, E 18/51: **99/244** | $2.56 | 34 (6) + 32 ledger | yes (55 of 108 rules open; last `api-coverage` 1 failing rule) | held twice by memory and twice by the ledger; submitted at 29 min |
| Memory + ledger (no tool) | 1 | `2026-12-03__19-31-29` | boot 3/4, A 11/64, B 29/54, C 23/49, D 11/22, E 24/51: **101/244** | $2.85 | 31 ledger | yes (43 of 108 rules open) | held once by memory (step 91, 9 min); the ledger did not hold, because the submit came at 95% of the budget, past its 85% limit; submitted at 22 min; the app runs all three ports in one process, so killing `:8001` stopped the whole server (boot 3/4, and every A check after A 1.3 got no answer) |
| Memory + ledger (no tool) | 2 | `2026-12-03__19-33-29` | boot 3/4, A 11/64, B 31/54, C 20/49, D 14/22, E 12/51: **91/244** | $2.39 | 18 ledger | yes (41 of 108 rules open) | held 3 times by memory (2, 12 and 20 min) and twice by the ledger (20 and 25 min); submitted at 26 min; same one-process fault as run 1 |
| Improvement 4 only (submit check) | 1 | `2026-12-03__22-16-18` | boot 4/4, A 44/64, B 5/54, C 13/49, D 14/22, E 21/51: **101/244** | $0.32 | 4 submit checks | yes (13 failing probes at the last check) | held 4 times by the submit check (39, 28, 22 and 13 failing probes); all 4 holds were used by 7 min, and the fifth submit went through unchecked at 7.7 min |
| Improvement 4 only (submit check) | 2 | `2026-12-03__22-18-19` | boot 4/4, A 35/64, B 19/54, C 17/49, D 10/22, E 14/51: **99/244** | $0.80 | 4 submit checks | yes (30 failing probes at the last check) | held 4 times by the submit check (48, 41, 32 and 30 failing probes); the fifth submit went through unchecked at 13.9 min |
| Memory + submit check (final setup) | 1 | `2026-12-03__21-48-20` | boot 4/4, A 48/64, B 31/54, C 26/49, D 20/22, E 27/51: **156/244** | $1.06 | 7 submit checks | did not submit (15 failing probes at the last check) | held 3 times by memory (the check found 32, 20 and 14 failing probes) and 4 times by the submit check (17, 17, 15, 15) between 10 and 16 min; at step 122 (18.5 min) the agent ran `kill -9` on every process matching `/app/start.sh`, which also matched the agent's own process, so the run ended without a submit; the app as saved at that point was scored |
| Memory + submit check (final setup) | 2 | `2026-12-03__21-50-27` | boot 4/4, A 51/64, B 39/54, C 25/49, D 17/22, E 29/51: **165/244** | $1.66 | 4 submit checks | no failing probe (the final check was clean) | held 3 times by memory (the check found 32, 6 and 0 failing probes); the fourth submit passed the check and went through at 21.8 min |
| Pilot: ledger only (earlier ledger code) | – | `2026-11-29__03-30-42` | boot 4/4, A 30/64, B 14/54, C 1/49, D 1/22, E 3/51: **53/244** | $0.62 | 4 ledger | yes (75 of 108 rules open) | pilot before the failure-word filter and skip cap; 20 rules skipped; not used in the analysis |
| Pilot: memory + ledger (earlier ledger code) | – | `2026-11-29__04-03-33` | boot 4/4, A 47/64, B 25/54, C 2/49, D 2/22, E 3/51: **83/244** | $2.78 | 14 ledger | yes (63 of 108 rules open) | pilot before the gap notes; not used in the analysis |
| Tool + memory, tool with `node --check` probe | 1 | `2026-12-03__18-51-45` | not re-checked (scored only in Seoyoon's checks, see Analysis) | $1.91 | 44 (10) | no failing probe (last `api-coverage` 117/117) | held 3 times by memory; submitted after about 37 min; the new probe never reported an error |
| Tool + memory, tool with `node --check` probe | 2 | `2026-12-03__18-53-00` | not re-checked (scored only in Seoyoon's checks, see Analysis) | $1.63 | 46 (7) | no failing probe (last `api-coverage` 121/121) | held twice by memory; submitted after about 31 min; after step 97 the new probe reported a JavaScript syntax error and the agent fixed it in the next step |

Every run except one ended with the agent's own `COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` (exit status
`Submitted`). The exception is Memory + submit check 1, where the agent killed its own process (see its row).
None was stopped by the cost or time limit. In every run, E.5 (UI flows) scored at most 1/8 and E.6 at most 1/9.
This is not only "sign-up never works": in 5 of the first 14 saved apps the page script has a JavaScript syntax
error, so the whole UI is dead, while in at least 5 others sign-up through `auth-form` did store a token.
Seoyoon's UI checks also use some selectors that `instruction.md` does not pin, so part of her UI failures
come from the checks. Total cost: $7.62 for the 8 Nov 22 runs, $6.37 for the 4 ledger runs, $3.40 for the
2 pilots, and $5.24 (memory + ledger), $3.54 (`uiprobe`), $2.72 (memory + submit check) and $1.12 (submit
check only) for the 8 Dec 3 runs.

**Runs of Dec 3.** The two `uiprobe` rows are tool + memory with one change to `api-coverage`:
it also checks that the page's scripts parse (`node --check`). All other runs used the tool without this
probe. We reverted it after these runs, so the submitted code does not have it.

## 3. Analysis

Per setting (rules passed out of 244, mean of the 2 repeats):

| Setting | Repeat 1 | Repeat 2 | Mean | Mean cost | Mean minutes |
| --- | --- | --- | --- | --- | --- |
| Baseline | 54 | 70 | 62 | $0.09 | 2.2 |
| Improvement 1 only (tool) | 95 | 28 | 61.5 | $0.33 | 7.0 |
| Improvement 2 only (memory) | 145 | 156 | 150.5 | $1.81 | 17.2 |
| Tool + memory | 146 | 134 | 140 | $1.58 | 21.2 |
| Improvement 3 only (ledger) | 142 | 116 | 129 | $1.03 | 10.4 |
| All three | 152 | 99 | 125.5 | $2.16 | 27.7 |
| Memory + ledger (no tool, Dec 3) | 101 | 91 | 96 | $2.62 | 23.9 |
| Improvement 4 only (submit check, Dec 3) | 101 | 99 | 100 | $0.56 | 10.8 |
| **Memory + submit check (final setup, Dec 3)** | 156 | 165 | **160.5** | $1.36 | 20.2 |

As a cross-check, Seoyoon's Milestone 2 checks for components A to E (a separate suite with a different
number of rules) re-checked the same final apps the same way. They give
the same main conclusions for the settings she scored: memory alone is above tool + memory, the tool alone
is about at the baseline, and tool + memory is above the baseline and the tool. In her suite, memory + submit check
ties memory only (mean 193 each) and is above the other combinations; the check alone (mean 125.5) is above
the baseline and the tool alone, and below the ledger alone and memory alone.

| Setting | Jiahao's checks (244): repeat 1 / 2 (mean) | Seoyoon's checks: repeat 1 / 2 (mean) |
| --- | --- | --- |
| Baseline | 54 / 70 (62) | 91 / 108 (99.5) |
| Improvement 1 only (tool) | 95 / 28 (61.5) | 171 / 40 (105.5) |
| Improvement 2 only (memory) | 145 / 156 (150.5) | 175 / 211 (193) |
| Tool + memory | 146 / 134 (140) | 188 / 170 (179) |
| Improvement 3 only (ledger) | 142 / 116 (129) | 173 / 159 (166) |
| All three | 152 / 99 (125.5) | 192 / 144 (168) |
| Memory + ledger (no tool, Dec 3) | 101 / 91 (96) | 168 / 177 (172.5) |
| Improvement 4 only (submit check, Dec 3) | 101 / 99 (100) | 99 / 152 (125.5) |
| Memory + submit check (final setup, Dec 3) | 156 / 165 (160.5) | 178 / 208 (193) |
| Tool + memory + `node --check` probe (Dec 3) | not re-checked | 171 / 169 (170) |

The `node --check` row compares with the tool + memory row (188 / 170, mean 179): in Seoyoon's checks the two new runs did
not pass more. Re-scoring the two earlier tool + memory apps on Dec 3 gave 187 and 171, so the re-check itself
repeats to within 1. With two runs per side, and run-to-run spread as large as the difference, this shows neither
a gain nor a loss from the probe.

### Improvement 1: `api-coverage`

1. **Does it help?** Not reliably. Runs compared: Baseline 1–2 against Tool 1–2. The mean is the same as
   the baseline (61.5 against 62), but the repeats split. Tool 1 passed 95 rules and beat both baselines in
   B, C, D and E. Tool 2 passed only 28, below both baselines.

   | Component | Baseline 1 / 2 | Tool 1 / 2 |
   | --- | --- | --- |
   | A | 24 / 28 | 11 / 16 |
   | B | 12 / 17 | 31 / 2 |
   | C | 9 / 10 | 24 / 1 |
   | D | 2 / 4 | 10 / 1 |
   | E | 3 / 7 | 16 / 5 |

2. **Did the agent use it?** Yes, as soon as the cluster was up. Tool 1 ran it 9 times in 50 steps and Tool
   2 ran it 8 times in 40. Both runs then changed the routes it listed. In Tool 1, for example, the agent
   wrote "The implementation has no DOWN, ERROR, or MISSING probes; the remaining failures are limited to
   IRC and a few advanced behavioral rules" before it ran `--resilience`.
3. **Why or why not?** The tool shows what is missing, but it does not make the agent keep working. Both
   tool-only runs submitted at 7 minutes or less, with $2.57 or more left, while their own last report
   still listed failing probes. In Tool 2 the probes for login and `me` were `DOWN`. The agent re-tested
   them one request at a time, saw them pass, wrote "the server behavior is sound", and submitted. The tool
   was right: the server hung under back-to-back requests, and the re-check failed on exactly that. So the
   repeats differ because of the app each run happened to write. Tool 1 also exposed a limit of the tool:
   its app ran all ports in one process, so `--resilience` killed the whole cluster and went over the
   30-second command limit. A timeout was the agent's only signal, and the re-check then failed boot
   condition 4 on the same issue.

### Improvement 2: working memory

1. **Does it help?** Yes, clearly and consistently. Runs compared: Baseline 1–2 against Memory 1–2. Both
   memory runs (145 and 156) passed more than twice as many rules as the better baseline (70). They gained
   in every component, and the two repeats are within 11 rules of each other. The regression suite went
   from 87 and 73 broken (baseline) to 41 and 31.

   | Component | Baseline 1 / 2 | Memory 1 / 2 |
   | --- | --- | --- |
   | A | 24 / 28 | 50 / 55 |
   | B | 12 / 17 | 27 / 32 |
   | C | 9 / 10 | 29 / 24 |
   | D | 2 / 4 | 14 / 20 |
   | E | 3 / 7 | 21 / 21 |
   | regression (broken) | 87 / 73 | 41 / 31 |

2. **Did the agent use it?** Yes, all three parts.
   - **Notes:** both runs created `/app/NOTES.md` at step 2 and rewrote it 10 and 16 times. The final notes
     are in each run's `artifacts/app/NOTES.md`. Memory 2's notes list the file layout, how `start.sh`
     supervises the workers, and 10 "Verified …" lines, one per contract area.
   - **Meter:** a `<memory>` block was shown after every command (152 and 189 times), and its line is in the
     transcript as `[memory] step N | m of 50 min used | cost $x of $3.00`.
   - **Hold:** it fired 3 times in Memory 1 (at 1, 10 and 14 minutes) and once in Memory 2 (at 4 minutes).
     After the first hold, Memory 1 ran 140 more steps and Memory 2 ran 139.
   - **Trimming:** the prompt stopped growing at about 45,000 tokens, which roughly halved the input sent
     over each run (6.6M and 8.8M tokens against an estimated 13.4M and 18.4M untrimmed).
3. **Why?** The baseline's problem is stopping, not ability. Both baselines declared success after 16 to
   20 steps, once health and a few routes answered. The hold fired at 1 and 4 minutes, at exactly that
   point, and the notes then gave the agent a list to work through. Trimming kept the longer runs under the $3
   cap. The limit of this improvement is quality. The agent verified its own work with
   `curl`, so behaviour it never tested, like the browser UI flows (E.5 0/8), stayed broken.

### Improvement 3: contract ledger

1. **Does it help?** On its own, yes. Runs compared: Baseline 1–2 against Ledger 1–2. Both ledger-only runs (142 and
   116) passed far more rules than both baselines (54 and 70), in every component, and the regression suite
   went from 87 and 73 broken to 36 and 61. They are also far above tool only (95 and 28), although the
   ledger-only runs were about as short (6 and 15 minutes against 7 and 6.5). The repeats are 26 rules apart.

   | Component | Baseline 1 / 2 | Tool 1 / 2 | Ledger 1 / 2 |
   | --- | --- | --- | --- |
   | A | 24 / 28 | 11 / 16 | 50 / 39 |
   | B | 12 / 17 | 31 / 2 | 32 / 18 |
   | C | 9 / 10 | 24 / 1 | 31 / 25 |
   | D | 2 / 4 | 10 / 1 | 13 / 16 |
   | E | 3 / 7 | 16 / 5 | 12 / 14 |
   | Total | 54 / 70 | 95 / 28 | 142 / 116 |
2. **Did the agent use it?** Yes. The ledger-only runs ran `contract-ledger check` 18 and 10 times and
   closed 48 and 22 rules; the All-three runs ran it 15 and 32 times and closed 108 and 53 rules. The ledger
   held a submit in every run (2, 2, 1 and 2 times), and the gap note (areas with no rule checked yet) fired
   in 3 of the 4 runs. The memory + ledger runs of Dec 3 ran `check` 31 and 18 times and closed 65 and 67 rules.
3. **Why or why not?** The ledger does two things the tool does not: it names every rule of the contract, and
   it refuses the first submits while rules are open. Ledger 1 shows both. The baseline-style "done" came at
   2 minutes, was held, came again at 3 minutes, was held again, and the agent then worked through open
   rules (18 `check` calls) before it submitted at 6 minutes with $0.40 spent and 142 rules passing, close to
   memory only at a quarter of the cost. Because the hold and the checklist always come together, our runs
   cannot say how much of the gain each part gives. A closed rule is weak evidence: it means the rule was
   exercised and the expected token was printed, not that the behaviour is right. All three 1 closed all
   108 rules and still passed only 152/244 in our re-check. Like the tool, it also did not fix the browser
   UI (E.5 at most 1/8 in every run).

### Improvement 4: submit check

1. **Does it help?** On its own, somewhat. Runs compared: Baseline 1–2 against Submit check 1–2. Both runs
   (101 and 99) passed more rules than both baselines (54 and 70), and the two repeats are 2 rules apart.
   They are above the tool-only mean (61.5) and below ledger only (129) and memory only (150.5).

   | Component | Baseline 1 / 2 | Tool 1 / 2 | Submit check 1 / 2 |
   | --- | --- | --- | --- |
   | A | 24 / 28 | 11 / 16 | 44 / 35 |
   | B | 12 / 17 | 31 / 2 | 5 / 19 |
   | C | 9 / 10 | 24 / 1 | 13 / 17 |
   | D | 2 / 4 | 10 / 1 | 14 / 10 |
   | E | 3 / 7 | 16 / 5 | 21 / 14 |
   | Total | 54 / 70 | 95 / 28 | 101 / 99 |

2. **Did the agent use it?** The agent does not call it: the harness runs it on every submit. It ran 4
   times in each run and held the submit each time. After each hold the agent fixed some of the listed
   probes: the failing count fell from 39 to 13 in run 1 and from 48 to 30 in run 2. Neither agent tried to
   run `api-coverage` itself.
3. **Why or why not?** The check gives the agent a concrete list, and both apps kept their nodes in separate
   processes (boot 4/4), which the tool-only runs did not manage. But the holds are limited by count, not by
   time. Without memory the agent submits within minutes and resubmits after a few fixes, so all 4 holds
   were used by minute 7 and minute 13, and the fifth submit went through with 13 and 30 probes still
   failing and more than 35 minutes left. On its own, the check delays the early stop but does not prevent
   it.

### Do the improvements work well together?

**Memory + submit check (our final setup).** Yes, this is the best combination we ran. Runs compared: Memory
+ submit check 1–2 against Memory 1–2, Submit check 1–2 and Tool + memory 1–2. It scored 156 and 165 (mean
160.5), against 145 and 156 for memory only (150.5), 101 and 99 for the check only, and 146 and 134 for tool
+ memory (140). It also cost less than memory only ($1.36 against $1.81 on average).

| Component | Memory 1 / 2 | Submit check 1 / 2 | Memory + submit check 1 / 2 | Tool + memory 1 / 2 |
| --- | --- | --- | --- | --- |
| A | 50 / 55 | 44 / 35 | 48 / 51 | 48 / 45 |
| B | 27 / 32 | 5 / 19 | 31 / 39 | 31 / 21 |
| C | 29 / 24 | 13 / 17 | 26 / 25 | 23 / 24 |
| D | 14 / 20 | 14 / 10 | 20 / 17 | 18 / 17 |
| E | 21 / 21 | 21 / 14 | 27 / 29 | 22 / 23 |
| Total | 145 / 156 | 101 / 99 | 156 / 165 | 146 / 134 |

The two cover each other's weak point. Memory's hold stops the early submits, so the check's 4 holds are not
spent in the first minutes, and with the check on, each memory hold carries the list of failing probes
instead of only a request to re-read the notes. In run 2 that list went from 32 failing probes to 6 to 0
over memory's three holds, and the fourth submit passed the check clean at 22 minutes. Compared with tool +
memory, the agent spends no steps running probes (43 and 24 `api-coverage` calls there, none here).

The gain over memory only is small next to the spread: 10 rules on the mean, with repeats 9 and 11 rules
apart, and Memory + submit check 1 only ties Memory 2 (156). So two repeats show that it is at least as good
as memory only, not that it is clearly better. There are two limits. A clean check is not a correct app: run
2 passed with 0 failing probes and still failed 79 of 244 rules in the re-check, because the probes sample
the contract. And run 1 shows a failure mode: it used all 4 check holds in 6 minutes with 15 to 17 probes
still failing (mostly `DOWN` timeouts on `:8000` while the probes ran), and then ended without a submit when
its own cleanup command killed the agent process. Both runs also stopped at about 20 of 50 minutes.


**Tool + memory.** Not better than memory alone. Runs compared: Tool + memory 1–2 against Memory
1–2 and Tool 1–2. Tool + memory (146 and 134, mean 140) is far above the baseline and tool only, but
slightly below memory only (mean 150.5). The repeats overlap (Tool + memory 1 at 146 beats Memory 1 at 145), so two
repeats cannot separate the two settings.

| Component | Memory 1 / 2 | Tool + memory 1 / 2 | Tool 1 / 2 |
| --- | --- | --- | --- |
| A | 50 / 55 | 48 / 45 | 11 / 16 |
| B | 27 / 32 | 31 / 21 | 31 / 2 |
| C | 29 / 24 | 23 / 24 | 24 / 1 |
| D | 14 / 20 | 18 / 17 | 10 / 1 |
| E | 21 / 21 | 22 / 23 | 16 / 5 |
| Total | 145 / 156 | 146 / 134 | 95 / 28 |

The two combine as expected on behaviour. Memory keeps the agent working (Tool + memory 1 ran 30 minutes and 197
steps), and the agent then uses the tool far more: 43 and 24 runs, against 9 and 8 alone. Tool + memory 1 ended with
a clean report (116/116). But the tool's probes are a subset of what our re-check tests, so "116/116" still
meant only 146/244 in the re-check: more tool calls did not turn into more passed rules. Memory carries the
gain, and the tool's value depends on the agent not treating a clean report as done.

**Adding the ledger.** No. Runs compared: All three 1–2 against Tool + memory 1–2. All three
scored 152 and 99 (mean 125.5) against 146 and 134 (mean 140), and cost about 37% more ($2.16 against $1.58
on average). All three 1 is one of our best runs (152, the only run with D 22/22), but All three 2 is much
weaker (99, B 14/54 and D 6/22; its server stopped answering part-way through the re-check), so the spread
inside the setting (53 rules) is larger
than the difference between the settings. In All three 2 the agent spent 66 of its 209 steps on its own
checks (34 `api-coverage`, 32 `contract-ledger check`), and the ledger held its submit twice more on top of
memory's two holds. With two repeats we see no gain from adding the ledger, and a clear rise in cost, so it
is off in our final setup.

| Component | Tool + memory 1 / 2 | All three 1 / 2 | Ledger only 1 / 2 |
| --- | --- | --- | --- |
| A | 48 / 45 | 41 / 43 | 50 / 39 |
| B | 31 / 21 | 35 / 14 | 32 / 18 |
| C | 23 / 24 | 23 / 14 | 31 / 25 |
| D | 18 / 17 | 22 / 6 | 13 / 16 |
| E | 22 / 23 | 27 / 18 | 12 / 14 |
| Total | 146 / 134 | 152 / 99 | 142 / 116 |
| regression (broken) | 39 / 52 | 42 / 61 | 36 / 61 |

**Memory + ledger (without the tool).** Not better either. Runs compared: Memory + ledger 1–2 against Tool +
memory 1–2 and Memory 1–2. It scored 101 and 91 (mean 96), below both, at a higher cost ($2.62 on
average against $1.58 and $1.81). Most of the gap is in A: both apps ran all three ports in one process, so
the re-check's kill of `:8001` stopped the whole server and every later A check got no answer (A 11/64 in
both, the same fault as Tool 1). Without A it is still not better: B to E add up to 87 and 77, against 94 and
85 for tool + memory and 91 and 97 for memory only. The agent did use the ledger (31 and 18 checks, 65 and 67
rules closed), but run 1 spent 95% of the budget, and in run 2 the ledger held the submit twice on top of
memory's three holds. In Seoyoon's checks it scored 168 and 177 (mean 172.5), also below tool + memory (179)
and memory only (193). So the ledger is not a better partner for memory than the tool.

| Component | Tool + memory 1 / 2 | Memory 1 / 2 | Memory + ledger 1 / 2 |
| --- | --- | --- | --- |
| A | 48 / 45 | 50 / 55 | 11 / 11 |
| B | 31 / 21 | 27 / 32 | 29 / 31 |
| C | 23 / 24 | 29 / 24 | 23 / 20 |
| D | 18 / 17 | 14 / 20 | 11 / 14 |
| E | 22 / 23 | 21 / 21 | 24 / 12 |
| Total | 146 / 134 | 145 / 156 | 101 / 91 |

## 4. Replay instructions

**Final-setup runs for grading:** `2026-12-03__21-48-20` and `2026-12-03__21-50-27` (the two Memory + submit
check rows, repeats 1 and 2; their `/spec` copies are `spec-copies/final-setup-1` and `final-setup-2`). They ran
the final setup (memory + submit check, tool and ledger off), our "All improvements" setting. All other runs,
including the "All three" rows, are comparison settings.

- **Files changed or added** (everything is inside the repo):
  - `mini-swe-agent/src/minisweagent/tools/__init__.py` (new)
  - `mini-swe-agent/src/minisweagent/tools/api_coverage.py` (new: Improvement 1; its probes are also what
    the submit check runs)
  - `mini-swe-agent/src/minisweagent/tools/contract_ledger.py` and `mini-swe-agent/tests/tools/` (new:
    Improvement 3, off in the final setup)
  - `mini-swe-agent/pyproject.toml` (adds the `api-coverage` and `contract-ledger` console scripts)
  - `mini-swe-agent/src/minisweagent/agents/default.py` (Improvements 2 and 4, the switches for Improvements
    1 and 3, and the ledger hooks)
  - `mini-swe-agent/src/minisweagent/agents/interactive.py` (applies the submit holds in the agent class
    the harness uses)
  - `tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml`
    (prompt text for the improvements, and the flags of the final setup: `api_coverage_tool: false`,
    `memory: true`, `contract_ledger: false`, `submit_check: true`)
  - `tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-3-specs/README.md`
    (new): a short note that `/spec` holds no specs and must not be edited. The improvements live in the
    agent.
- **Setup steps:** none beyond the course's setup (Docker, `uv`, the OpenAI key in `dev.env`). The run
  installs `mini-swe-agent/` into the agent's container from the repo, so the memory and submit-check code come
  with it. The yaml in the repo is already the final setup.
- **Commands** (from the repo root, starting from an empty `/app`):

  ```bash
  uv sync
  cd tasks/slack-clone-course/student-files
  ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-3-specs spec
  ./run_student_openai.sh 3
  ```

  If `No module named 'mini_swe_agent_local'` appears, run `uv sync --reinstall-package long-horizon` from
  the repo root first. To replay another setting, change the four flags in the yaml above (all `false` is
  the baseline).
