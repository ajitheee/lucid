# Step by step with a chat AI that can't run anything

The AI writes the code; you save it and run the check. Do one step at a time, and don't go on
until that step's check passes.

**Each step has four parts:**
1. **Upload:** the files to attach in the chat, from the `lucid` folder.
2. **Ask:** the prompt to paste.
3. **Save:** where to put the code it gives you.
4. **Check:** the command to run, and the result you should see.

**Never upload `.env`**, and never paste a key into the chat. Don't upload `data/` either.

## How to save a file the AI gives you

1. Open Notepad and paste the code.
2. Choose **File > Save as**.
3. Go to the folder the step names, inside `lucid`.
4. Type the file name, for example `execute.py`.
5. Set **Save as type** to **All files** and **Encoding** to **UTF-8**, then save.

If the file already exists, replace all of its text.

## How to run the checks

Open PowerShell in the `lucid` folder and run this once per window:

```powershell
$py = "$env:USERPROFILE\.venvs\lucid\Scripts\python.exe"
```

Keep the test site running in a second PowerShell window:

```powershell
& $py -m mock_target
```

## When a check fails

Don't fix it yourself. Paste this to the AI, with the error under it:

> I ran `<the command>` and got this output:
> ```
> <paste the whole output>
> ```
> Find the cause and fix it. Reply with the complete corrected file(s), not just the changed lines.

Save the new file(s) and run the check again. **Repeat until it passes.**

---

## Step 0: give the AI the context (once, at the start)

**Upload:** `README.md`, `NEXT_STEPS.md`

**Ask:**
> I'm building "Lucid", a hackathon project. Read README.md and NEXT_STEPS.md. You can't run
> code, so I will save your files and run the tests, and send you any errors. Rules for every
> answer:
> - Always give complete files, never "..." or "rest unchanged".
> - Only create the new files I ask for. Don't change existing files unless I ask.
> - Python 3.12 with pydantic v2, playwright async, pytest.
> - pytest-asyncio is NOT installed. Tests are plain `def test_...` functions that run async
>   code with `asyncio.run(...)`. Never use `@pytest.mark.asyncio`.
> - Folders come from `core.settings` (`DATA_DIR`, `ROOT`), never from paths relative to
>   where the command runs.
> - Keep file and folder names short (Windows 260-character path limit).
> - The irreversible step (pay, cancel, submit) happens only after approval.
> - Never read, print or change `.env`.
>
> Just reply "ready" now. I'll send step 1.

---

## Step 1: approvals (`live/approvals.py`)

**Upload:** `core/contracts.py`

**Ask:**
> Step 1. Write `live/approvals.py`. It needs:
> 1. A pydantic model `ApprovalRequest` with these fields: `id` (short random hex), `chore_id`,
>    `payee`, `account_last4`, `amount` (float or None), `button` (the label of the control),
>    `lesson_version`, `dream_pass_rate` (float or None), `created_at`. Add a method `message()`
>    that returns one plain sentence, for example: "Lucid wants to pay Acme Power $84.20 to
>    account ending 6789 (button 'Pay $84.20'). Practice runs passed: 100%. Reply YES to approve."
> 2. A Protocol `Approver` with one method: `async def ask(self, request, timeout_s: int = 300) -> bool`.
> 3. Four approvers:
>    - `AutoApprover(answer: bool)`, for tests;
>    - `ConsoleApprover`, which prints `message()` and reads y/N with `asyncio.to_thread(input, ...)`;
>    - `FileApprover(folder)`, default `data/approvals`. It writes `<id>.json` with
>      `"status": "pending"`, polls every second until the status is "approved" or "declined",
>      and on timeout sets "expired" and returns False;
>    - a function `decide(folder, id, approved: bool)` that the dashboard will call.
>
> Also write `tests/test_approvals.py` for: AutoApprover, FileApprover approved, declined, and
> timeout (use `tmp_path` and a short timeout), and that `message()` contains the amount and the
> last 4 digits.

**Save:** `live\approvals.py` and `tests\test_approvals.py`

**Check:**
```powershell
& $py -m pytest tests/test_approvals.py -q
```
Expect: all passed.

---

## Step 2: the live run (`live/execute.py`)

**Upload:** `runner/agent.py`, `runner/dream_runner.py`, `runner/observe.py`, `runner/planner.py`,
`core/guards.py`, `core/contracts.py`, `grader/grade.py`, `storage/db.py`, `scanner/scan.py`,
`live/approvals.py`

**Ask:**
> Step 2. Write `live/execute.py` with `async def run_live(spec, approver, *, planner_factory=None, headless=True, store=None) -> LiveOutcome`.
> **Don't edit `runner/agent.py`.** Write a separate live loop that reuses its helpers:
> `observe`, `read_facts`, `Turn`, `history_line`, `_is_irreversible`, `_act` (pass `dream=None`),
> `ActionFailed`, and `task_text`.
>
> Setup:
> - Take everything from `ChoreSetup.load(spec)`: memory, guards, prompt rules, facts, ctx.
> - The planner is `OpenAIPlanner(setup.prompt_rules())` unless a `planner_factory` is given.
> - Open the browser with `scanner.scan.open_context(p, "local", headless=headless, proxies=False, minutes=10)`.
>
> Live safety net: `context.route("**/*", handler)`.
> - GET, HEAD and OPTIONS go through.
> - A request whose method and path match `spec.irreversible_step.request_pattern` (e.g.
>   "POST /bills/1001/pay") goes through only if a flag `approved` is True, and only once.
> - Every other request gets `route.abort()` and is logged in a list `blocked`.
>
> The loop:
> - Step 0 opens `spec.start_url` behind the guards, as `run_agent` does.
> - Then up to 12 turns: observe → `read_facts` → planner → `Step` → `evaluate(guards, ...)`.
>   - A guard block ends the run with "guard".
>   - The planner saying stop ends it with "agent_stop"; done ends it with "agent_done".
> - When `step.is_irreversible` and the guards allow it:
>   - build an `ApprovalRequest` from the page facts (payee, last 4 digits of the account,
>     amount), the element's text, `setup.memory.version`, and
>     `Store().pass_rate(spec.id, setup.memory.version)`;
>   - call `await approver.ask(request)`. On False, end with "declined" without clicking.
>   - On True, set `approved = True`, click with `_act`, and add a `CommitRecord` (payee, account
>     and amount from the page facts; `outcome = spec.expected.outcome`) to the observation.
> - After that click: wait for the page to load. The chore is confirmed if the URL contains
>   "/done/" or an element `#confirmation` exists. Then end with "committed".
>
> Proof: when committed, save to `storage/proof_locker/<run_id>/` these files:
> - `page.png` (full page);
> - `proof.json` (the confirmation text, URL, the approval request and the answer, and time).
>
> `run_id` = "live-" plus 6 hex characters.
>
> Result: grade with `grade(spec, observation)`. Make a `RunResult` with mode "live",
> `variant_id` None, `lesson_version` = memory version, and `trace_url` = "data/runs/<run_id>.json".
> Save it with `store.save_run` if a store is given. Write the record JSON to `data/runs/<run_id>.json`.
>
> Return a `LiveOutcome` dataclass with: `run_id`, `ended`, `result`, `blocked`, `proof_dir`,
> `request` (the ApprovalRequest), `approved`, `turns`.
>
> Also write `live/__main__.py`: `python -m live run pay_bill --approver console|file --headed`.
> - It calls `core.settings.load_env()` first, and checks that `OPENAI_API_KEY` is set.
> - It prints each turn, the approval request, the result, and the proof folder.

**Save:** `live\execute.py` and `live\__main__.py`

**Check** (with the test site running):
```powershell
& $py -m live run pay_bill --approver console
```
Expect: it stops and asks you. Type `y`. Then it says committed, passed, and prints a proof
folder under `storage\proof_locker\`. Then run:
```powershell
& $py -m live run cancel_membership --approver console
```
This time type `n`. Expect: declined, nothing sent.

---

## Step 3: tests for the live run (`tests/test_live.py`)

**Upload:** `tests/test_runner.py`, `live/execute.py`, `live/approvals.py`, `mock_target/app.py`

**Ask:**
> Step 3. Write `tests/test_live.py`. Copy the `target` fixture and the `policy()` scripted
> agent from `tests/test_runner.py`; don't import them. Use
> `planner_factory=policy(chore, careful=True)` and `AutoApprover`. Monkeypatch the folders for
> run records and the proof locker to `tmp_path`. Tests:
> 1. pay_bill approved: `target.snapshot_all()` shows exactly one commit; the run passed; `page.png` and `proof.json` exist.
> 2. pay_bill declined: ended "declined"; no commits on the site; no proof folder.
> 3. cancel_membership and dispute_charge approved: passed.
> 4. A scripted agent that presses the first POST button on a page with an extra button: the request is aborted and in `blocked`, and the site got nothing.
>    To make that page, the test can add a second `<button formaction="/plan/upgrade" formmethod="post">`
>    with `page.evaluate`, or the agent can press it directly.
> 5. The approver is never asked when a guard blocks first. Run with a spec whose
>    `expected.amount` is changed to 1.00 (`spec.model_copy`).

**Save:** `tests\test_live.py`

**Check:**
```powershell
& $py -m pytest tests/test_live.py -q
```
Then the whole suite, to make sure nothing old broke:
```powershell
& $py -m pytest -q
```
Expect: everything passed (205 old tests plus the new ones).

---

## Step 4: the dashboard (`ui/app.py`)

First install Streamlit (about 50 MB, from PyPI):

```powershell
& $py -m pip install streamlit
```

**Upload:** `storage/db.py`, `core/contracts.py`, `lessons/memory_store.py`, `live/approvals.py`

**Ask:**
> Step 4. Write `ui/app.py`, a Streamlit dashboard. It only reads existing data, plus the
> Approve and Decline buttons. Five tabs:
> 1. **Dream grid:**
>    - Show `Store().runs(mode="dream")` as tiles, 5 per row: green if passed, red if failed.
>    - Each tile shows the variant id, its trap families (`Store().get_variant(id).traps`), the
>      failed check, and a link to `trace_url` if it starts with http.
>    - Filters for chore and `lesson_version`.
>    - Picking a run shows its screenshot `data/runs/<run_id>.png`.
> 2. **Pass rate by lesson memory version:** a bar chart per chore.
> 3. **Lessons:** for each chore, `Store().lessons(chore)`. Show the rule, guard,
>    pass_rate_before → pass_rate_after, and status. Show the JSON from `data/lessons/<id>.json` in an expander.
> 4. **Approvals:** every `data/approvals/*.json` with status "pending", showing its `message()`,
>    with Approve and Decline buttons that call `live.approvals.decide`. Refresh every 2 seconds.
> 5. **Proof locker:** each folder in `storage/proof_locker/`, showing `page.png` and `proof.json`.
>
> At the top, call `core.settings.load_env()` and add the `lucid` folder to `sys.path`, so imports
> work when run with `streamlit run`.

**Save:** `ui\app.py`. Also add the line `streamlit>=1.30` to `requirements.txt`, under "Later phases".

**Check:**
```powershell
& $py -m streamlit run ui/app.py
```
Expect: a browser page with the 5 tabs, with your dream runs in the grid.

Then test the approval button:
1. In another window run `& $py -m live run pay_bill --approver file`.
2. Click **Approve** in the Approvals tab.
3. The live run should continue and commit.

---

## Step 5 (optional): approval by text message with Photon

**Ask:**
> Step 5. Do you know the Photon messaging API (iMessage/SMS for agents)? If yes, show me its
> docs link and write `PhotonApprover` in `live/approvals.py`:
> - it sends `request.message()` to the phone number in the env var `LUCID_APPROVER_PHONE`,
>   using the key in `PHOTON_API_KEY`;
> - it waits for a reply YES or NO.
>
> If you aren't sure of the exact API calls, say so and don't guess.

If it isn't sure, skip this step. The dashboard button is the plan's own fallback.

---

## Step 6: hardening, 5 full runs in a row (you, no AI needed)

Repeat 5 times, with a new seed each time (start at 400, then 420, 440, ...):

```powershell
& $py -m runner dream --count 10 --seed 400
```

```powershell
& $py -m lessons learn
```

```powershell
& $py -m live run pay_bill --approver console
```

Write down each round's pass rate. If anything crashes, use "When a check fails" above.

---

## Step 7: README for the submission

Collect the final numbers:

```powershell
& $py -m runner report
```

```powershell
& $py -m lessons show
```

**Upload:** `README.md`

**Ask:**
> Step 7. Update the status table in README.md: steps 5 and 6. Use only these numbers:
> <paste the output of the two commands, plus the live runs' results>.
> Add a short "Live run" section that explains approval, the live safety net, and the proof
> locker. Don't change any other numbers. Reply with the complete README.

---

## If you get stuck

Come back to me after your limit resets. Tell me which step you're on and paste the error.
