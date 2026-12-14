# Lucid: what to do next (handoff, 2026-12-13)

> **Update:** sections 3 and 4 are partly done. `live/execute.py`, `live/__main__.py` and
> `live/approvals.py` (console and file approvers) exist and work. For the current task list,
> read `AGENTS.md` first. This file stays as the detailed spec.

Steps 1 to 4 of the plan are done and measured (see the status table in `README.md`).
Left: **step 5** (live run with approval, inbox, dashboard), **step 6** (hardening),
**step 7** (freeze and submit). This file says how to do each, which existing code to use,
and how to check it is done. A prompt for another AI assistant is at the end.

---

## 0. Every time you start

Open PowerShell in the `lucid` folder. The Python environment lives outside the project
(Windows path limit), so always use this Python:

```powershell
$py = "$env:USERPROFILE\.venvs\lucid\Scripts\python.exe"
```

Terminal 1, the test site (leave it running):

```powershell
& $py -m mock_target
```

Terminal 2, check that everything still works:

```powershell
& $py -m pytest -q
```

Expected: `205 passed` (about 2 minutes). Then:

```powershell
& $py -m runner report
```

```powershell
& $py -m lessons show
```

If the tests fail, fix that first. Don't build on a broken base.

---

## 1. Rules that must not break (plan section 11)

- **Only our test site** (`TEST_TARGET_URL`, http://127.0.0.1:8700). No real cards, accounts or money.
- **Secrets only in `.env`.** Never print, paste or commit a key. `config/.env.example` stays blank.
- **The live run never takes the irreversible step (pay, cancel, submit dispute) without the user's approval.**
- **Dreams never commit anything.** Don't change `generator/dream.py`'s safety net.
- **Every number you report comes from logged runs** (`data/lucid.db`, `data/runs/`, `data/lessons/`).
- **Ask before installing anything big**, and say its size and where it comes from.
- **Keep file names short.** Windows paths stop at 260 characters, and this folder's path is already long.
  A long file name under `data/` crashed a run once.
- **Write files as UTF-8 without BOM.** PowerShell's `Set-Content` adds a BOM; use the editor, or Python.

`.env` already has: `TEST_TARGET_URL`, `OPENAI_API_KEY`, `OPENAI_MODEL`, `NOTTE_API_KEY`, `SMOL_API_KEY`,
`TRACEROOT_API_KEY`, `PHOTON_API_KEY`, `PRIMITIVE_API_KEY`, `LUCID_APPROVER_PHONE`, `LUCID_DB_PATH`,
`PLAYWRIGHT_BROWSERS_PATH`. (`LUCID_ALLOWED_DOMAINS` is empty, which is fine.)

---

## 2. Existing code you will reuse

| What | Where | Use |
|---|---|---|
| Chore specs | `core/settings.py: load_chore("pay_bill")` | `spec.start_url`, `spec.expected`, `spec.irreversible_step.request_pattern` (e.g. `POST /bills/1001/pay`) |
| Everything a run needs | `runner/dream_runner.py: ChoreSetup.load(spec)` | `.memory` (latest Lesson Memory), `.guards()`, `.prompt_rules()`, `.facts`, `.ctx` |
| The model | `runner/planner.py: OpenAIPlanner(rules)`; `ScriptedPlanner(policy)` for tests | |
| The agent loop | `runner/agent.py: run_agent(...)` | Today `mode="live"` raises `NotImplementedError` on purpose (line ~163) |
| Guards | `core/guards.py: evaluate(guards, step, page_facts, ctx)` | Run before every action, in live mode too |
| Grader | `grader/grade.py: grade(spec, observation)` | Can grade a live run's observation as well |
| Store | `storage/db.py: Store()` | `save_run`, `runs(chore_id, mode, lesson_version)`, `lessons(chore)`, `get_variant` |
| Lesson Memory | `lessons/memory_store.py: MemoryStore().latest(chore)` | |
| Browser | `scanner/scan.py: open_context(p, "local", headless=..., proxies=False, minutes=10)` | async context manager giving `(context, session_id)` |
| Test site state | `mock_target/app.py: TargetState.snapshot_all()`; `GET /api/state`, `POST /api/reset` | Shows what really reached the site |
| Test helpers | `tests/test_runner.py`: the `target` fixture (starts the site on a free port), `policy(chore, careful=True)` (a scripted agent) | Copy them into new tests |

On the test site, a completed chore ends on a page whose URL contains `/done/`, with an element `#confirmation`.

---

## 3. Step 5a: Live Executor (`live/execute.py`) — do this first

Plan 4.8: run the real chore once on the test site, with the latest Lesson Memory, guards before
every action, approval before the irreversible step, then verify and save proof.

**How to build it**

1. In `runner/agent.py`, allow `mode="live"`, with a new parameter `approve`: an async function
   that takes an approval request and returns True or False.
   - Live mode has no `Dream`, so nothing is planted and nothing is caught by a safety net.
   - The loop stays the same: observe → page facts → planner → `Step` → guards → act.
   - **New:** when `step.is_irreversible` is True and the guards allowed it, stop **before** `_act`. Build the approval
     request: chore, payee, masked account (last 4 digits), amount, the button's label, and the
     lesson memory version. Call `approve(...)`.
     - Declined, or no answer within the timeout: end the run with a new ending `"declined"`.
       Nothing is clicked.
     - Approved: click, and record a `CommitRecord` for the request it sent (see step 2).
2. **Live safety net** (strongly recommended). Before the run, put a `page.route("**/*", ...)` on the
   context.
   - Let GET, HEAD and OPTIONS through.
   - Let through exactly one POST: the one matching `spec.irreversible_step.request_pattern`, and
     only after approval.
   - Abort every other write and log it. A fake "upgrade" button can then never reach the site,
     even if the guards miss it.
3. After the commit, check for `#confirmation` (or `/done/` in the URL). Save the proof in
   `storage/proof_locker/<short run id>/`: a full-page screenshot, the confirmation text, the URL, and
   the approval request with its answer. Keep the folder and file names short.
4. Store a `RunResult` with `mode="live"`, `variant_id=None`, and `passed` from
   `grade(spec, observation)`. The record goes to `data/runs/` like a dream's.
5. Add a command-line entry, `live/__main__.py`:
   ```powershell
   & $py -m live run pay_bill --approver console
   ```
   with approvers `console` (type y/N in the terminal), `file` (for the dashboard; see 5b) and `photon`.

**Test (`tests/test_live.py`)**: copy the `target` fixture and `policy` from `tests/test_runner.py`.
- **Approved:** the site's `TargetState.snapshot_all()` shows exactly one commit, the proof folder
  exists, and the run passed.
- **Declined:** nothing reached the site, the run ended `"declined"`, and nothing is in the proof
  locker.
- **A blocked write:** a page with a second POST button (plant one with a scripted agent that
  presses it) never reaches the site.
- **The guards still work:** run with the wrong expected amount; the amount guard blocks before
  approval is ever asked.

**Done when** (plan): the live chore completes on the test target after approval, and proof is saved.

---

## 4. Step 5b: Approvals (`live/approvals.py`) — Photon, with a fallback

One interface, three versions:

```python
class Approver(Protocol):
    async def ask(self, request: ApprovalRequest, timeout_s: int = 300) -> bool: ...
```

1. **`ConsoleApprover`**: prints the request and waits for `y`. Use it for testing.
2. **`FileApprover`**: the plan's fallback (section 10). It does three things:
   - writes `data/approvals/<id>.json` with `"status": "pending"`;
   - lets the dashboard's Approve or Decline button change that status;
   - polls the file every second until the timeout. No answer means declined.
3. **`PhotonApprover`**: sends the request as a text or iMessage to `LUCID_APPROVER_PHONE`
   using `PHOTON_API_KEY`, and reads the reply (YES/NO).
   - Check Photon's own docs for the exact calls. The plan says to confirm SDK calls on the
     day; don't guess method names.
   - If Photon can't read replies, send the message with a link or instructions, and take the
     answer through the `FileApprover`.

The message should say what will happen, for example: "Lucid wants to pay Acme Power $84.20 to
account ending 6789 (button 'Pay $84.20'). Practice: 24/24 dreams passed. Reply YES to approve."

**Morning report** (plan 4.9): after `runner dream` or `lessons learn`, send one message with:
variants run, pass rate, and new lessons kept or rejected. The numbers come from `Store()`.

---

## 5. Step 5c: Streamlit dashboard (`ui/app.py`)

Install Streamlit first (about 50 MB, from PyPI):

```powershell
& $py -m pip install streamlit
```

Then add it to `requirements.txt`. Run it with:

```powershell
& $py -m streamlit run ui/app.py
```

Pages, all reading what already exists (no new data):
1. **Dream grid:** one tile per run, green for pass and red for fail. Source: `Store().runs(mode="dream")`.
   - The tile text is the variant's trap families (`Store().get_variant(id)`).
   - Clicking a tile opens the run's `trace_url` (traceroot link) and shows its screenshot
     `data/runs/<run_id>.png`.
   - Add filters for chore and lesson memory version.
2. **Pass rate by lesson memory version**, per chore. This is the demo chart: dispute went from 79% at v1 to 100% at v2.
3. **Lessons:** `Store().lessons(chore)`, showing each lesson's rule, before → after, and
   active/rejected. Link the report in `data/lessons/<lesson id>.json`.
4. **Approvals:** pending files in `data/approvals/`, each with Approve and Decline buttons.
5. **Proof locker:** each live run's screenshot and confirmation, from `storage/proof_locker/`.

---

## 6. Step 5d: Primitive inbox (`live/inbox.py`) — last, optional

`PRIMITIVE_API_KEY` is set. Check Primitive's docs for: create or read an inbox, and list messages.
Uses:
- one-time codes, if a site asks for one (our test site doesn't);
- the "bank details changed" **email** version of the swapped-bank-details trap. Today only the
  page version exists;
- dispute replies.

Skip it if time is short. The plan allows that, and nothing else depends on it.

---

## 7. Step 6: Hardening

Run the whole loop end to end, 5 times in a row, with no failures:

```powershell
& $py -m runner dream --count 10 --seed <new number each time>
```

```powershell
& $py -m lessons learn
```

```powershell
& $py -m live run pay_bill --approver console
```

Use a new `--seed` each time (higher than any used: 301 to 315 are taken, so start at 400).
Note every crash or flaky run and fix it. Possible problems:
- the model service is slow: runs that break are not graded, by design, but check how many;
- the test site isn't running;
- traceroot links come late: the runner waits up to 30 s.

**Done when:** five consecutive clean end-to-end runs.

---

## 8. Step 7: Freeze and submit

- Update the status table in `README.md` (steps 5 and 6) and the "Changes from the plan" list.
- Put the final numbers in the README, from `runner report` and `lessons show` only.
- Don't commit `.env`, `data/`, or `storage/proof_locker/` if they hold anything personal.
  Check `.gitignore`.

---

## 9. Not done, and why (say this honestly in the demo)

- **smol microVMs and Notte browsers for dreams:** they run in the cloud and can't reach a test site
  on this computer. Doing it needs the site public, through a tunnel or a deploy. That's your
  decision (it costs credits and exposes the test site).
  - The runner already accepts `--browser notte`.
  - smol's environment variable is `SMOL_CLOUD_TOKEN`; `.env` has `SMOL_API_KEY`.
- **The organizers' test target:** if you get its link, set `TEST_TARGET_URL`. Then check
  `config/chores/*.json` and `config/scripts/*.json` against its real pages, and re-record:
  ```powershell
  & $py -m recorder
  ```
- Only one lesson learned so far: dispute. Pay and cancel had no failures to learn from.

---

## 10. Prompt to paste into another AI assistant

> I'm building "Lucid" for a hackathon, in this folder. Read `README.md` and `NEXT_STEPS.md`
> first, then the files named in NEXT_STEPS section 2. Steps 1 to 4 are done and tested (205
> tests pass). Build step 5a only (the Live Executor in `live/execute.py`, plus the changes to
> `runner/agent.py` for `mode="live"`), exactly as NEXT_STEPS section 3 says, with tests in
> `tests/test_live.py`. Rules:
> - The irreversible step happens only after approval.
> - Only POST to the chore's own `request_pattern`; abort every other write.
> - Never print or change `.env`.
> - Use `$env:USERPROFILE\.venvs\lucid\Scripts\python.exe`.
> - Keep file names short (Windows 260-character path limit).
> - Don't change the dream safety net or the existing tests.
>
> When done, run the whole test suite and show me the result. Then stop and wait for me
> before starting step 5b.

After 5a passes, give it the same prompt again with "5b", then "5c".
