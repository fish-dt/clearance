"""One-screen UI: chat on the left, policy panel on the right. Run: streamlit run ui/streamlit_app.py
Set CLEARANCE_MODE=demo for the offline demo (no AWS), or deploy first so .clearance.json exists."""
import json
import os
from pathlib import Path

import streamlit as st

from clearance.envfile import load_dotenv
from clearance.pipeline import answer_question

load_dotenv()

st.set_page_config(page_title="Clearance", layout="wide")
st.title("Clearance")
st.caption("Ask in English. Get an aggregate answer you can audit. The agent cannot see individuals, cannot write, and cannot overspend.")

DEMO = os.environ.get("CLEARANCE_MODE", "") == "demo" or not Path(".clearance.json").exists()


@st.cache_resource
def demo_deps():
    from clearance.demo import demo_deps as build
    return build()


if "client" not in st.session_state and not DEMO:
    state = json.loads(Path(".clearance.json").read_text())
    with st.sidebar:
        user, pw = st.text_input("Username", "analyst1"), st.text_input("Password", type="password")
        if st.button("Sign in"):
            from clearance.client import ApiClient, login
            st.session_state.client = ApiClient(state["app"]["ApiUrl"], login(state["identity"]["UserPoolClientId"], user, pw, state["region"]))
            st.rerun()
    st.stop()

left, right = st.columns([3, 2])
q = left.text_input("Question", "Total spend by segment this year")
if left.button("Ask") and q:
    with st.spinner("Working..."):
        if DEMO:
            a = answer_question("demo-user", q, demo_deps()).to_dict()
        else:
            a = st.session_state.client.ask(q).get("result", {"status": "error", "text": "no result", "trace": []})
    left.markdown(f"**{a['status'].upper()}**")
    left.write(a["text"])
    if a.get("sql"):
        left.code(a["sql"], language="sql")
    if a.get("rows"):
        left.dataframe(a["rows"])
    right.subheader("Policy panel")
    for t in a.get("trace", []):
        icon = {"ALLOWED": "🟢", "REFUSED": "🔴", "INFO": "🔵"}.get(t["verdict"], "⚪")
        right.write(f"{icon} **{t['stage']}** ({t['layer']}) {t.get('rule') or ''}  \n{t['detail']}")
    if a.get("budget_left") is not None:
        right.metric("Queries left today", a["budget_left"])
    if a.get("bytes_scanned"):
        right.caption(f"Bytes scanned: {a['bytes_scanned']:,}")
