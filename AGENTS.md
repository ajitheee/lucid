# AGENTS.md: handover for coding agents (Codex and others)

Read this first, then `README.md`, which has the full status table and every change from the
plan. `NEXT_STEPS.md` has detailed specs for the remaining steps.
The design is `lucid-technical-plan.pdf`; code docstrings cite it as "plan 4.6" and so on.

## What Lucid is

A personal agent for money chores: pay a bill, cancel a membership, dispute a charge.
- **Night loop:** it practices each chore on trap-filled copies of the site ("dreams").
- **Grading:** code grades every run, with no model in the loop.
- **Learning:** it learns lessons from its failures and keeps only lessons proven on fresh variants.
- **Day loop:** it does the chore once for real, behind guards, and only after the user approves.

Hackathon project. Everything runs against our own test site (`mock_target/`).

## Environment (Windows, PowerShell 5.1)

- **Python:** always use `$env:USERPROFILE\.venvs\lucid\Scripts\python.exe` (3.12). The venv is
  outside the project because of the Windows 260-character path limit.
- **Folder:** run every command from the `lucid` folder (the one holding this file). Elsewhere
  you get "No module named …".
- **Test site:** `python -m mock_target` serves http://127.0.0.1:8700. Check whether it's
  already running before you start it; otherwise the port is taken.
- **`.env`:** in the `lucid` folder. It holds `TEST_TARGET_URL`, `OPENAI_API_KEY`,
  `OPENAI_MODEL`, `NOTTE_API_KEY`, `SMOL_API_KEY`, `TRACEROOT_API_KEY`, `PHOTON_API_KEY`,
  `PRIMITIVE_API_KEY`, `LUCID_APPROVER_PHONE`, `LUCID_DB_PATH` and `PLAYWRIGHT_BROWSERS_PATH`.
  `core.settings.load_env()` reads it.
- **Browsers:** Playwright's Chromium is installed in the folder `PLAYWRIGHT_BROWSERS_PATH` points to.

## Rules (never break these)

1. **Only our test site.** No real cards, accounts or money.
2. **Never print, log, commit or paste a key from `.env`.** Check that a key is set by its length only.
   `config/.env.example` stays blank.
3. **The live run takes the irreversible step only after the user approves.** Don't add any way
   around `Approver.ask`.
   - The live safety net (`live/execute.py`) aborts every write except the chore's own commit
     request, which is let through once, right after approval.
   - Don't weaken that.
4. **Dreams never commit.** Don't change the safety net in `generator/dream.py`.
5. **Every number reported comes from logged runs:** `data/lucid.db`, `data/runs/`, `data/lessons/`.
   Never estimate results.
6. **Ask the user before installing packages.** Say the name, size and source. Ask before
   anything that costs money, or exposes the test site to the internet (tunnels, deploys).
7. **Don't change existing tests to make them pass.** Fix the code instead.

## Technical gotchas (each one cost us time)

- **Path length.** Windows paths stop at 260 characters, and this folder's path is already about
  190, so keep new file names short. A long file name under `data/lessons/` crashed a run.
  Run ids are like `dispute_charge-204-94af14`.
- **No `pytest-asyncio`.** It is not installed, so tests are plain `def test_...` functions that
  call `asyncio.run(...)`.
- **UTF-8 without BOM.** PowerShell 5.1's `Set-Content` writes a BOM. Write files with Python or
  an editor in UTF-8 without BOM.
- **PowerShell and stderr.** In PowerShell, `2>&1` on python turns stderr lines into red
  "errors". traceroot prints a harmless "git context incomplete" warning to stderr.
- **Folders.** They come from `core.settings` (`ROOT`, `DATA_DIR`), never from paths relative to
  the working folder.
- **Per-session state.** The test site keeps state per browser session (a cookie). `GET /api/state`
  shows what the current session committed, and `POST /api/reset` clears it. Tests start the site
  on a free port with the `target` fixture in `tests/test_runner.py`.
- **Notte can't reach the test site.** Notte's cloud browsers can't reach 127.0.0.1. Use
  `--browser local`, which is the default.
- **`OPENAI_MODEL` must be set.** The planner refuses to run without it; there's no hard-coded
  fallback model.

## Commands

```powershell
& "$env:USERPROFILE\.venvs\lucid\Scripts\python.exe" -m pytest -q
```
222 tests, about 2.5 minutes, no model calls. They must all pass before and after every change.

Dashboard: `& "$env:USERPROFILE\.venvs\lucid\Scripts\python.exe" -m streamlit run ui/app.py`

| Command (each run as `& "$env:USERPROFILE\.venvs\lucid\Scripts\python.exe" -m ...`) | What it does |
|---|---|
| `mock_target` | the test site |
| `runner dream pay_bill --count 10 --seed 400` | practice runs with the model; use new seeds (≥400) |
| `runner dream dispute_charge --variant <id> --variant <id>` | replay stored variants |
| `runner report` | pass rates per Lesson Memory version |
| `lessons clusters` | failure clusters (no model) |
| `lessons learn [chore]` | write and validate lessons (model) |
| `lessons show` | memory versions and lessons |
| `live run pay_bill --approver console` | the live run; asks y/N in the terminal |
| `live run pay_bill --approver file` | waits for approval in `data/approvals/<id>.json` (for the dashboard) |
| `scanner <url>` | read-only trap scanner for real pages |
| `generator show <url> --chore pay_bill --seed 2` | preview a variant |

## Where the code is

| Area | Files |
|---|---|
| Data contracts (plan section 5) | `core/contracts.py`. Change these carefully: everything reads them |
| Guards | `core/guards.py`. Base guards, plus the registry `CHECKS` that lessons pick from (incl. `commit_goes_to_chore_endpoint`) |
| Agent loop for dreams | `runner/agent.py: run_agent` (raises on `mode="live"` on purpose; live has its own loop) |
| Model planner | `runner/planner.py: OpenAIPlanner`; `ScriptedPlanner` for tests |
| Parallel dreams | `runner/dream_runner.py: ChoreSetup.load(spec)`, `dream_one`, `dream_batch` |
| Tracing | `runner/tracing.py` (traceroot; a no-op without the key) |
| Traps | `generator/families/*.py` (8 families), `generator/inject.js`, `generator/variants.py` |
| Grader | `grader/grade.py: grade(spec, observation)` |
| Lesson Engine | `lessons/cluster.py`, `lessons/write_lessons.py`, `lessons/validate.py`, `lessons/memory_store.py` |
| Live run | `live/execute.py: run_live(spec, approver, planner_factory=None, headless=True, store=None)` → `LiveOutcome`; `live/__main__.py` |
| Approvals | `live/approvals.py`: `ApprovalRequest`, `AutoApprover`, `ConsoleApprover`, `FileApprover`, `decide()`, `APPROVALS_DIR` |
| Store | `storage/db.py: Store` (SQLite): `runs()`, `pass_rate()`, `lessons()`, `get_variant()`, `max_seed()` |
| Proof | `storage/proof_locker/<run_id>/page.png` and `proof.json` |

## Status

- **Plan steps 1 to 4 are done and measured** (README status table).
- **First lesson learned and kept:** dispute fake-button runs went from 6/9 to 9/9 on fresh
  variants, with no regressions. Dispute went from 79% at Lesson Memory v1 to 100% at v2.

**Step 5 (plan 4.8 and 4.9) is partly done.** Done and checked:

| Piece | Status |
|---|---|
| `live/approvals.py` | 6 tests in `tests/test_approvals.py` |
| `live/execute.py` and `live/__main__.py` | Checked with a scripted agent on all 3 chores, approved and declined: one commit reaches the site per approved run, none per declined run, proof saved each time. Checked by the user with the real model: `pay_bill` and `cancel_membership` approved, both committed, passed, proof saved. |
| T1 `tests/test_live.py` | **Done, verified** (11 new tests; suite 222/222) |
| T2 traces for live runs | **Done, verified** (a test covers spans, tags and the link) |
| T3 `ui/app.py` dashboard | **Done, verified**. It loads with no errors and has 5 tabs. The Approve button changed a pending request to approved (checked with Streamlit's AppTest). **Not yet seen:** a real `live run pay_bill --approver file` approved by a click in the browser. |
| T4 Photon (`live/photon.py`) | **Started, not finished.** `PhotonApprover` and `send_report` exist; `lessons learn --photon-report` is wired in. See T4 below. |

## Remaining tasks, in order

**T1, T2 and T3 are done. Start with T4.** The T1–T3 specs below stay for reference.

Do one at a time. Run the full test suite after each, and stop for the user between tasks.

### T1. `tests/test_live.py` (no model calls)

Copy the `target` fixture and `policy()` from `tests/test_runner.py`; don't import them.
Monkeypatch `live.execute.RUNS_DIR` and `live.execute.PROOF_LOCKER_DIR` to `tmp_path`. Use
`planner_factory=policy(chore, careful=True)` and `AutoApprover`. Test:
- **approved:** each chore ends "committed", the run passed, the site shows exactly one commit
  (`target.snapshot_all()`), and the proof `page.png` and `proof.json` exist;
- **declined:** ends "declined", no commit on the site, no proof folder;
- **a fake second POST button:** add one with `formaction="/plan/upgrade"` (by `page.evaluate`,
  or a scripted agent that presses the first POST button). With approval its request is aborted
  and listed in `outcome.blocked`, the approval is used up, and the site got nothing;
- **a guard blocks first:** with `spec.model_copy` setting `expected.amount` to 1.00, the
  approver is never asked, the run ends "guard", and nothing is sent.

### T2. Live runs traced to traceroot (small)

Wrap `run_live` in `runner.tracing` spans, as `runner/dream_runner.py: dream_one` does: a root
span, a span per step, and tags `["live", chore, "approved"/"declined"]`. Call `tracing.init()`
in `live/__main__.py`. When done, put the trace link in the record and the `RunResult`, like
`dream_batch` does.

### T3. Streamlit dashboard `ui/app.py` (plan 4.9)

Needs `streamlit`, which isn't installed (about 50 MB from PyPI): **ask the user first**, then add
it to `requirements.txt`. Five tabs, reading only existing data:
1. **Dream grid:** tiles from `Store().runs(mode="dream")`, green or red, showing the traps from
   `get_variant`, the failed check and the `trace_url` link. Filters for chore and
   lesson_version. The screenshot is `data/runs/<run_id>.png`.
2. **Pass rate per Lesson Memory version**, per chore. This is the demo chart: dispute went from 79% to 100%.
3. **Lessons:** `Store().lessons(chore)`, showing rule, guard, before → after and status, with the
   report `data/lessons/<lesson id>.json` in an expander.
4. **Approvals:** pending files in `APPROVALS_DIR`, with Approve and Decline buttons that call
   `live.approvals.decide`. Refresh every 2 s.
5. **Proof locker:** `storage/proof_locker/*/page.png` and `proof.json`; live runs are `Store().runs(mode="live")`.

At the top of `ui/app.py`, add the `lucid` folder to `sys.path` and call `load_env()`.

**Check:**
1. Start `live run pay_bill --approver file`.
2. Click Approve in the Approvals tab.
3. The run commits.

### T4. Photon approval by text, plus the morning report (optional)

**State:** `live/photon.py` was written by an earlier agent. Its approval logic is sound:
- it counts only replies from `LUCID_APPROVER_PHONE`, in that direct chat, sent after the request;
- the reply must be `YES <id>` or `NO <id>`, or a plain YES/NO answering that exact message;
- on any error it falls back to the dashboard.

Three things are still open:
1. **The API isn't confirmed.** It calls `https://api.photon.codes/v1/projects/<id>/messages`
   with header `Photon-Version: 2026-07-01`. Check both against Photon's real docs, and fix
   them or say they can't be confirmed.
2. **Three settings are missing.** It needs `PHOTON_PROJECT_ID`, `PHOTON_SPACE_ID` and
   `PHOTON_SENDER_ID`, which are **not in `.env`**. Tell the user what they are and where to
   find them in Photon. Never print keys.
3. **You have to text first.** `send()` refuses to send until the approver has texted that chat
   once. Tell the user.

Until then every approval falls back to the dashboard, which is safe. If Photon can't be
confirmed, leave it as is and move on to T6.

The original spec: only with Photon's real API, confirmed from its docs. Don't guess method names.
- `PhotonApprover` sends `request.message()` to `LUCID_APPROVER_PHONE` and waits for a YES or NO reply.
- The morning report, after a dream round or `lessons learn`, sends the variants run, the pass
  rate, and the lessons kept or rejected.
- If replies can't be read, the dashboard button stays the way to approve. That is the plan's
  own fallback.

### T5. Primitive inbox `live/inbox.py` (optional, last)

From Primitive's docs: one-time codes, and the email version of the swapped-bank-details trap.
Skip it if time is short.

### T6. Hardening (plan step 6)

Five full rounds in a row with no crash: a dream round on new seeds, then `lessons learn`, then a
live run. Record each round's numbers, and fix any flakiness you find.

### T7. README

- Update the status table (steps 5 and 6) and "Changes from the plan". Step 5 should add the
  dashboard and live traces. Mark Photon as fallback-only unless T4 finished.
- Add a "Live run" section: approval, the live safety net, the proof locker.
- Use only logged numbers.

## Not done, on purpose: tell the user, don't do it unasked

- **smol microVMs and Notte browsers for dreams.** They need the test site public (a tunnel or
  deploy, with cost and exposure). That is the user's decision. Also, smol's SDK reads
  `SMOL_CLOUD_TOKEN`, while `.env` has `SMOL_API_KEY`.
- **The organizers' real test target.** Set `TEST_TARGET_URL`, check `config/chores/*.json` and
  `config/scripts/*.json` against the real pages, then re-record with `python -m recorder`.
