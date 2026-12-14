"""Lucid's local dashboard. Launch with python -m streamlit run ui/app.py."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from typing import get_args

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core.settings import DATA_DIR, load_env

load_env()

import altair as alt
import pandas as pd
import streamlit as st

from core.contracts import ChoreId
from live.approvals import APPROVALS_DIR, ApprovalRequest, decide
from live.execute import PROOF_LOCKER_DIR
from runner.dream_runner import RUNS_DIR
from storage.db import Store

_STYLE = """
<style>
  .block-container { max-width: 1120px; padding-top: 2rem; padding-bottom: 3rem; }
  #MainMenu, footer { visibility: hidden; }
  header[data-testid="stHeader"] { background: transparent; }
  h1, h2, h3 { letter-spacing: -0.02em; font-weight: 600; color: #111827; }
  div[data-testid="stMetric"] {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    padding: 0.85rem 1rem;
  }
  div[data-testid="stMetricLabel"] { font-size: 0.78rem; color: #6b7280; }
  div[data-testid="stMetricValue"] { font-size: 1.5rem; font-weight: 600; color: #111827; }
  div[data-testid="stVerticalBlockBorderWrapper"] {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    box-shadow: none;
  }
  .stTabs [data-baseweb="tab-list"] {
    gap: 1.25rem;
    border-bottom: 1px solid #e5e7eb;
  }
  .stTabs [data-baseweb="tab"] {
    padding: 0.5rem 0.1rem;
    font-size: 0.9rem;
    font-weight: 500;
    color: #6b7280;
  }
  .stTabs [aria-selected="true"] { color: #111827; font-weight: 600; }
  .dot-ok { color: #16a34a; font-weight: 600; font-size: 0.85rem; }
  .dot-err { color: #dc2626; font-weight: 600; font-size: 0.85rem; }
  .meta-line { color: #6b7280; font-size: 0.82rem; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
</style>
"""


def label(value: str) -> str:
    return value.replace("_", " ").capitalize()


def show_json(path: Path) -> None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st.caption("Record unavailable.")
    else:
        st.json(payload, expanded=False)


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def pending_approvals() -> list[ApprovalRequest]:
    pending: list[ApprovalRequest] = []
    if not APPROVALS_DIR.is_dir():
        return pending
    for path in sorted(APPROVALS_DIR.glob("*.json")):
        data = read_json(path)
        if not data or data.get("status") != "pending":
            continue
        try:
            request = ApprovalRequest.model_validate(data["request"])
        except (KeyError, ValueError, TypeError):
            continue
        if request.id == path.stem:
            pending.append(request)
    return pending


def trace_link(run) -> None:
    if run.trace_url.startswith(("https://", "http://")):
        st.link_button("Open trace", run.trace_url)
    else:
        with st.expander("Local run record"):
            show_json(RUNS_DIR / f"{run.run_id}.json")


def render_kpis(store: Store, dreams: list, pending_count: int) -> None:
    total = len(dreams)
    passed = sum(1 for r in dreams if r.passed)
    rate_str = f"{passed / total:.1%}" if total else "—"
    active_lessons = sum(
        1 for chore in get_args(ChoreId) for lesson in store.lessons(chore) if lesson.status == "active"
    )
    live_runs = store.runs(mode="live")
    live_passed = sum(1 for r in live_runs if r.passed)

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Dreams", f"{passed}/{total}" if total else "0")
    c2.metric("Pass rate", rate_str)
    c3.metric("Active lessons", str(active_lessons))
    c4.metric("Pending approvals", str(pending_count))
    c5.metric("Live commits", f"{live_passed}/{len(live_runs)}" if live_runs else "0")


def dream_grid(store: Store, dreams: list) -> None:
    c1, c2, c3 = st.columns(3)
    chore = c1.selectbox(
        "Chore",
        [None, *get_args(ChoreId)],
        format_func=lambda c: label(c) if c else "All chores",
    )
    filtered = [r for r in reversed(dreams) if chore is None or r.chore_id == chore]
    versions = sorted({r.lesson_version for r in filtered})
    version = c2.selectbox(
        "Lesson Memory",
        [None, *versions],
        format_func=lambda v: "All versions" if v is None else f"v{v}",
    )
    filtered = [r for r in filtered if version is None or r.lesson_version == version]
    outcome = c3.selectbox("Outcome", ["All", "Passed", "Failed"])
    if outcome == "Passed":
        filtered = [r for r in filtered if r.passed]
    elif outcome == "Failed":
        filtered = [r for r in filtered if not r.passed]

    if not filtered:
        st.info("No dream runs match these filters.")
        return

    page_size = 9
    pages = (len(filtered) + page_size - 1) // page_size
    page = st.selectbox("Page", range(1, pages + 1), format_func=lambda p: f"Page {p} of {pages}") if pages > 1 else 1
    offset = (page - 1) * page_size
    st.caption(f"Showing {offset + 1}–{min(offset + page_size, len(filtered))} of {len(filtered)} runs")

    for i, run in enumerate(filtered[offset : offset + page_size]):
        if i % 3 == 0:
            columns = st.columns(3)
        with columns[i % 3].container(border=True):
            status_html = (
                '<span class="dot-ok">● Passed</span>'
                if run.passed
                else '<span class="dot-err">● Failed</span>'
            )
            st.markdown(f"{status_html} &nbsp; **{label(run.chore_id)}** · v{run.lesson_version}", unsafe_allow_html=True)
            variant = store.get_variant(run.variant_id) if run.variant_id else None
            st.write(" · ".join(label(t.family) for t in variant.traps) if variant else "Variant unavailable")
            st.markdown(
                f'<div class="meta-line">{run.steps} steps · {run.duration_s:.1f}s · {run.run_id}</div>',
                unsafe_allow_html=True,
            )
            if run.failed_check:
                st.caption(f"Failed check: `{run.failed_check}`")
            trace_link(run)
            with st.expander("Screenshot"):
                shot = RUNS_DIR / f"{run.run_id}.png"
                if shot.is_file():
                    st.image(str(shot), use_container_width=True)
                else:
                    st.caption("Screenshot unavailable.")


def pass_rates(store: Store, dreams: list) -> None:
    if not dreams:
        st.info("Pass rates appear after the first graded dream.")
        return

    frame = pd.DataFrame(
        [{"Chore": label(r.chore_id), "Version": f"v{r.lesson_version}", "Passed": int(r.passed)} for r in dreams]
    )
    stats = frame.groupby(["Chore", "Version"], sort=True)["Passed"].agg(Passed="sum", Runs="count").reset_index()
    stats["Rate"] = stats["Passed"] / stats["Runs"]

    bars = (
        alt.Chart(stats)
        .mark_bar(cornerRadiusTopLeft=4, cornerRadiusTopRight=4)
        .encode(
            x=alt.X("Chore:N", title=None, axis=alt.Axis(labelAngle=0)),
            xOffset="Version:N",
            y=alt.Y("Rate:Q", title="Pass rate", scale=alt.Scale(domain=[0, 1.05]), axis=alt.Axis(format="%")),
            color=alt.Color(
                "Version:N",
                title="Memory",
                scale=alt.Scale(range=["#9ca3af", "#2563eb", "#16a34a", "#0f766e"]),
            ),
            tooltip=["Chore:N", "Version:N", "Passed:Q", "Runs:Q", alt.Tooltip("Rate:Q", format=".1%")],
        )
        .properties(height=300)
    )
    st.altair_chart(bars, use_container_width=True)

    summary = stats.copy()
    summary["Pass rate"] = summary["Rate"].map("{:.1%}".format)
    summary = summary[["Chore", "Version", "Passed", "Runs", "Pass rate"]].rename(columns={"Version": "Memory"})
    st.dataframe(summary, hide_index=True, use_container_width=True)

    st.subheader("By trap family")
    fam_rows: dict[tuple[str, str, str], list[bool]] = defaultdict(list)
    for r in dreams:
        variant = store.get_variant(r.variant_id) if r.variant_id else None
        for t in (variant.traps if variant else []):
            fam_rows[(label(r.chore_id), f"v{r.lesson_version}", label(t.family))].append(bool(r.passed))
    if fam_rows:
        fam_df = pd.DataFrame(
            [
                {
                    "Chore": c,
                    "Memory": v,
                    "Trap family": fam,
                    "Passed": sum(vals),
                    "Runs": len(vals),
                    "Pass rate": f"{sum(vals) / len(vals):.1%}",
                }
                for (c, v, fam), vals in sorted(fam_rows.items())
            ]
        )
        st.dataframe(fam_df, hide_index=True, use_container_width=True)


def lessons(store: Store) -> None:
    chore_filter = st.selectbox(
        "Chore",
        [None, *get_args(ChoreId)],
        format_func=lambda c: label(c) if c else "All chores",
        key="lesson-chore-filter",
    )
    chores = [chore_filter] if chore_filter else list(get_args(ChoreId))
    found = [lesson for chore in chores for lesson in store.lessons(chore)]
    if not found:
        st.info("No lessons recorded yet.")
        return
    for lesson in found:
        with st.container(border=True):
            left, right = st.columns([4, 1])
            left.markdown(f"**{label(lesson.chore_id)} · {label(lesson.family)}** &nbsp; `v{lesson.version}` · {label(lesson.kind)}")
            right.markdown(f"**{lesson.status.upper()}**")
            st.write(lesson.rule)
            if lesson.guard:
                st.json(lesson.guard.model_dump())
            delta = lesson.pass_rate_after - lesson.pass_rate_before
            st.caption(f"Validation: {lesson.pass_rate_before:.0%} → {lesson.pass_rate_after:.0%} ({delta:+.0%}) · `{lesson.id}`")
            with st.expander("Validation report"):
                show_json(DATA_DIR / "lessons" / f"{lesson.id}.json")


@st.fragment(run_every=2)
def approvals() -> None:
    pending = pending_approvals()
    if "last_decision" in st.session_state:
        st.info(st.session_state.last_decision)
    if not pending:
        st.caption("No approvals pending.")
        return

    for request in pending:
        with st.container(border=True):
            st.subheader(label(request.chore_id))
            st.write(request.message().removesuffix(" Reply YES to approve."))
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Payee", request.payee or "—")
            c2.metric("Account", f"•••• {request.account_last4}" if request.account_last4 else "—")
            c3.metric("Amount", f"${request.amount:.2f}" if request.amount is not None else "—")
            c4.metric(
                "Dream pass rate",
                f"{request.dream_pass_rate:.0%}" if request.dream_pass_rate is not None else "—",
            )
            st.caption(f"Button: `{request.button}` · Request `{request.id}` · Memory v{request.lesson_version}")
            yes, no = st.columns(2)
            approve = yes.button("Approve", key=f"yes-{request.id}", type="primary", use_container_width=True)
            decline = no.button("Decline", key=f"no-{request.id}", use_container_width=True)
            if approve or decline:
                try:
                    result = decide(APPROVALS_DIR, request.id, approved=approve)
                except (OSError, ValueError):
                    st.warning("The request changed. Check its status after refresh.")
                else:
                    st.session_state.last_decision = f"Request {request.id} · {label(result['status'])}"
                    st.rerun()


def proof_locker(store: Store) -> None:
    live = {r.run_id: r for r in reversed(store.runs(mode="live"))}
    folders = sorted((p.name for p in PROOF_LOCKER_DIR.glob("*") if p.is_dir()), reverse=True)
    ids = list(dict.fromkeys([*live, *folders]))
    if not ids:
        st.info("No live runs or proof recorded yet.")
        return

    selected = st.selectbox(
        "Live run",
        ids,
        format_func=lambda k: f"{label(live[k].chore_id)} · {k}" if k in live else k,
    )
    folder = PROOF_LOCKER_DIR / selected
    proof = read_json(folder / "proof.json") if folder.is_dir() else None

    left, right = st.columns([1, 1.15])
    with left:
        with st.container(border=True):
            if selected in live:
                run = live[selected]
                st.markdown(f"**{'Passed' if run.passed else 'Failed'}** · Lesson Memory v{run.lesson_version}")
                trace_link(run)
            if proof:
                st.caption(f"URL: {proof.get('url', '—')}")
                if proof.get("confirmation_text"):
                    st.code(proof["confirmation_text"], language=None)
                st.caption(f"Approved: `{proof.get('approved')}` · Recorded: `{proof.get('recorded_at', '—')}`")
                with st.expander("proof.json"):
                    st.json(proof, expanded=False)
            elif not folder.is_dir():
                st.caption("No proof folder for this run.")

    with right:
        shot = folder / "page.png"
        if shot.is_file():
            st.image(str(shot), caption=selected, use_container_width=True)
        else:
            st.caption("No confirmation screenshot for this run.")


def main() -> None:
    st.set_page_config(page_title="Lucid · Run dashboard", layout="wide")
    st.markdown(_STYLE, unsafe_allow_html=True)

    title_col, btn_col = st.columns([6, 1])
    with title_col:
        st.markdown("# Lucid")
        st.caption("Nightmare training, lesson memory validation, and live approval controls.")
    with btn_col:
        st.write("")
        st.button("Refresh", use_container_width=True)

    with closing(Store()) as store:
        dreams = store.runs(mode="dream")
        pending = pending_approvals()
        render_kpis(store, dreams, len(pending))
        approvals_label = f"Approvals ({len(pending)})" if pending else "Approvals"
        grid, rates, memory, decisions, proof = st.tabs(
            ["Dream grid", "Pass rates", "Lessons", approvals_label, "Proof locker"]
        )
        with grid:
            dream_grid(store, dreams)
        with rates:
            pass_rates(store, dreams)
        with memory:
            lessons(store)
        with decisions:
            approvals()
        with proof:
            proof_locker(store)


if __name__ == "__main__":
    main()
