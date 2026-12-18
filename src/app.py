"""Phase 7: Streamlit UI for the HDFC Mutual Fund FAQ assistant.

Run:
    streamlit run src/app.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.generate import generate_answer
from src.retrieve import load_last_updated
from src.store import get_collection

EXAMPLES = [
    "What is the expense ratio of HDFC Large Cap Fund?",
    "What is the ELSS lock-in for HDFC ELSS Tax Saver Fund?",
    "Should I buy HDFC Large Cap?",
]


def _db_is_empty() -> bool:
    try:
        return get_collection().count() == 0
    except Exception:
        return True


def _parse_answer(text: str) -> tuple[str, str | None, str | None]:
    source = None
    updated = None
    lines = []
    for line in text.splitlines():
        m = re.match(r"^Source:\s*(https?://\S+)\s*$", line.strip())
        if m:
            source = m.group(1)
            continue
        if line.strip().lower().startswith("last updated from sources:"):
            updated = line.strip().split(":", 1)[1].strip()
            continue
        lines.append(line)
    body = "\n".join(lines).strip()
    return body, source, updated


def _run_query(question: str) -> None:
    question = (question or "").strip()
    if not question:
        st.warning("Please enter a question.")
        return
    if _db_is_empty():
        st.error("The document index is empty. Run `python scripts/ingest.py` before asking questions.")
        return
    with st.spinner("Looking up official sources..."):
        answer = generate_answer(question)
    st.session_state["last_question"] = question
    st.session_state["last_answer"] = answer


st.set_page_config(page_title="HDFC MF FAQ Assistant", page_icon="📊", layout="centered")
st.title("HDFC Mutual Fund FAQ Assistant")
st.caption("Factual answers about selected HDFC mutual fund schemes using official public pages.")
st.info("**Facts-only. No investment advice.**")

try:
    updated = load_last_updated()
except Exception:
    updated = "unknown"
st.caption(f"Corpus last updated from sources: {updated}")

st.subheader("Try an example")
cols = st.columns(3)
for col, example in zip(cols, EXAMPLES):
    if col.button(example, use_container_width=True):
        st.session_state["question_input"] = example
        _run_query(example)

question = st.text_input(
    "Ask a factual question",
    key="question_input",
    placeholder="e.g., What is the exit load for HDFC Mid Cap Fund?",
)
if st.button("Submit", type="primary"):
    _run_query(question)

if st.session_state.get("last_answer"):
    st.subheader("Answer")
    body, source, last_updated = _parse_answer(st.session_state["last_answer"])
    st.write(body)
    if source:
        st.markdown(f"**Source:** [{source}]({source})")
    if last_updated:
        st.caption(f"Last updated from sources: {last_updated}")
    with st.expander("Raw answer"):
        st.code(st.session_state["last_answer"])
