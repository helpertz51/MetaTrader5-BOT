from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent
CONTROL = ROOT / "bot_control.json"
STATUS = ROOT / "bot_status.json"
LOG = ROOT / "dashboard_engine.log"
PIDFILE = ROOT / "bot_engine.pid"

st.set_page_config(page_title="MetaBot | SMC Dashboard", page_icon="📊", layout="wide")
st.markdown("""
<style>
.stApp {background:#0b1220;color:#e5e7eb}
.block-container {padding-top:1.2rem;max-width:1500px}
[data-testid="stMetric"] {background:#111c2e;border:1px solid #26364e;border-radius:12px;padding:14px}
[data-testid="stMetricLabel"] {color:#9caec5}
</style>
""", unsafe_allow_html=True)
st.title("MetaBot · SMC / ICT Control Room")
st.caption("Deriv MT5 DEMO · Engine controls · Live SMC status · Auto-refresh every 2 seconds")


def read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def send(command: str, **extra: str) -> None:
    payload = {"command": command, "at": datetime.now().isoformat(timespec="microseconds")}
    payload.update(extra)
    tmp = CONTROL.with_name(f"{CONTROL.stem}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        last_error = None
        for attempt in range(5):
            try:
                os.replace(tmp, CONTROL)
                last_error = None
                break
            except PermissionError as exc:
                last_error = exc
                time.sleep(0.05 * (attempt + 1))
        if last_error is not None:
            raise last_error
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def read_engine_pid() -> int | None:
    try:
        return int(PIDFILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def process_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


@st.fragment(run_every=2)
def live_panel() -> None:
    status = read_json(STATUS)
    state = status.get("state", "STOPPED")
    pid = read_engine_pid()
    alive = process_alive(pid)
    if not alive:
        try:
            PIDFILE.unlink(missing_ok=True)
        except OSError:
            pass
        if state in ("RUNNING", "PAUSED"):
            state = "STOPPED"

    with st.sidebar:
        st.subheader("Engine controls")
        execution_mode = st.selectbox(
            "Execution mode",
            ["signal", "manual", "auto"],
            format_func=lambda mode: {"signal": "Signal only", "manual": "Manual approval", "auto": "Demo auto"}[mode],
            help="Signal only never places orders. Manual requires approval for each signal. Demo auto may place orders on Deriv DEMO.",
        )
        if st.button("▶ START DEMO ENGINE", type="primary", use_container_width=True):
            if not alive:
                env = os.environ.copy()
                env["MT5BOT_DEMO_ONLY"] = "1"
                env["MT5BOT_EXECUTION_MODE"] = execution_mode
                log_handle = open(LOG, "a", encoding="utf-8")
                send("RESUME")
                proc = subprocess.Popen(
                    [sys.executable, "-m", "mt5bot", "run", "--live"],
                    cwd=ROOT,
                    env=env,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
                )
                PIDFILE.write_text(str(proc.pid), encoding="utf-8")
                st.toast("Demo engine start requested")
            else:
                st.warning("Engine already appears to be running or paused.")
        c1, c2 = st.columns(2)
        if c1.button("Ⅱ PAUSE", use_container_width=True):
            send("PAUSE")
        if c2.button("▶ RESUME", use_container_width=True):
            send("RESUME")
        if st.button("■ STOP ENGINE", use_container_width=True):
            send("STOP")
        st.divider()
        st.warning("Dashboard-launched trading is locked to DEMO accounts.")

    st.subheader("Engine status")
    c1, c2, c3 = st.columns(3)
    c1.metric("State", state)
    c2.metric("Market", f"{status.get('symbol', '—')} · {status.get('timeframe', '—')}")
    c3.metric("Last update", status.get("updated_at", "Waiting for engine"))
    if state == "RUNNING":
        st.success("Engine is running. New entries are subject to the configured risk guard.")
    elif state == "PAUSED":
        st.warning("Engine paused. No new trading cycle is processed until Resume.")
    else:
        st.info("Engine stopped. Start only after confirming MT5 is logged into Deriv-Demo.")

    st.subheader("Deriv DEMO account")
    a, b, c, d = st.columns(4)
    currency = status.get("currency", "")
    a.metric("Balance", f"{status['balance']:,.2f} {currency}" if "balance" in status else "—")
    b.metric("Equity", f"{status['equity']:,.2f} {currency}" if "equity" in status else "—")
    c.metric("Open positions", status.get("positions", "—"))
    d.metric("Floating P/L", f"{status['floating_pnl']:+,.2f} {currency}" if "floating_pnl" in status else "—")
    if status:
        st.caption(f"Account {status.get('login', '—')} · {status.get('server', '—')} · {status.get('strategy', 'SMC')}")

    st.subheader("Risk monitor")
    x, y = st.columns(2)
    dd = float(status.get("daily_drawdown_percent", 0.0))
    limit = float(status.get("daily_loss_limit_percent", 3.0))
    x.metric("Daily equity drawdown", f"{dd:.2f}%", f"Limit {limit:.2f}%")
    if status.get("daily_loss_halted"):
        y.error("Daily loss limit reached — new entries are blocked for the rest of the trading day.")
    else:
        y.success("Daily loss guard active")

    st.subheader("Latest SMC / ICT evaluation")
    pending = status.get("pending_signal")
    if pending and status.get("execution_mode") == "manual":
        st.warning(f"Manual approval required: {pending.get('side')} — {pending.get('reason')}")
        preview = pending.get("preview") or {}
        if preview:
            st.markdown("**Trade preview (indicative quote; engine recalculates on approval)**")
            pv1, pv2, pv3, pv4 = st.columns(4)
            pv1.metric("Entry", f"{preview.get('entry', 0):.5f}")
            pv2.metric("Stop Loss", f"{preview.get('stop_loss', 0):.5f}")
            pv3.metric("Take Profit", f"{preview.get('take_profit', 0):.5f}")
            pv4.metric("Volume", f"{preview.get('volume_lots', 0):.2f} lots")
            rv1, rv2, rv3 = st.columns(3)
            currency = preview.get("currency", status.get("currency", ""))
            risk_money = preview.get("estimated_risk_money")
            reward_money = preview.get("estimated_reward_money")
            rv1.metric("Estimated risk", f"{risk_money:.2f} {currency}" if isinstance(risk_money, (int, float)) else "Unavailable")
            rv2.metric("Estimated reward", f"{reward_money:.2f} {currency}" if isinstance(reward_money, (int, float)) else "Unavailable")
            rv3.metric("Spread", f"{preview.get('spread_pips', 0):.2f} pips")
            if not preview.get("volume_valid") or not preview.get("spread_acceptable"):
                st.error("This signal preview fails a sizing or spread check. Do not approve.")
            if preview.get("stops_widened_by_broker_minimum"):
                st.warning("Broker minimum stop distance widened one or more stop levels.")
        approval_blocked = (
            not preview
            or not preview.get("volume_valid", False)
            or not preview.get("spread_acceptable", False)
            or preview.get("estimated_risk_money") is None
        )
        p1, p2 = st.columns(2)
        if p1.button("APPROVE THIS SIGNAL", type="primary", use_container_width=True, disabled=approval_blocked):
            send("APPROVE", signal_id=str(pending.get("id", "")))
        if p2.button("REJECT THIS SIGNAL", use_container_width=True):
            send("DENY", signal_id=str(pending.get("id", "")))
    signal = status.get("last_signal") or {}
    if signal:
        side = signal.get("side", "NONE")
        st.markdown(f"**Signal:** `{side}`  ·  **Bar:** `{signal.get('time', '—')}`")
        st.write(signal.get("reason", "No reason available"))
        readings = signal.get("indicators", {})
        if readings:
            st.json(readings, expanded=False)
    else:
        st.info("Waiting for the first completed market-bar evaluation.")

    st.subheader("Engine activity")
    stats = status.get("stats", {})
    cols = st.columns(6)
    for col, label, key in zip(
        cols,
        ["Cycles", "Bars", "Signals", "Opened", "Closed", "Errors"],
        ["cycles", "bars", "signals", "orders_opened", "orders_closed", "errors"],
    ):
        col.metric(label, stats.get(key, 0))

    with st.expander("Engine log"):
        try:
            lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-100:]
            st.code("\n".join(lines) if lines else "No engine log yet.")
        except OSError:
            st.info("No engine log yet.")


live_panel()
