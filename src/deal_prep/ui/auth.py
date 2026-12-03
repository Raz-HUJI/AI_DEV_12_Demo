"""Optional passcode gate for the Streamlit UI (CLAUDE.md guardrail 3).

- `APP_ACCESS_KEY` unset/blank -> open access (local development).
- `APP_ACCESS_KEY` set -> a password form blocks the page until the exact key is entered. The
  comparison uses `hmac.compare_digest` (constant time); the key itself is never stored in
  session state or echoed to the browser.
"""

from __future__ import annotations

import hmac

import streamlit as st

from deal_prep.config import get_app_access_key

AUTH_STATE_KEY = "deal_prep_authenticated"


def check_passcode(candidate: str, expected: str) -> bool:
    """Constant-time comparison of UTF-8 encoded passcodes."""
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def require_access() -> bool:
    """Return True when the viewer may use the app; otherwise render the gate and return False."""
    expected = get_app_access_key()
    if not expected:
        return True
    if st.session_state.get(AUTH_STATE_KEY):
        return True

    st.title("Deal-Prep Copilot")
    st.info("This workspace is protected. Enter the access key to continue.")
    with st.form("access_gate", clear_on_submit=True):
        candidate = st.text_input("Access key", type="password", key="access_key_input")
        submitted = st.form_submit_button("Unlock")

    if submitted:
        if check_passcode(candidate or "", expected):
            st.session_state[AUTH_STATE_KEY] = True
            st.rerun()
        else:
            st.error("Incorrect access key.")
    return False
