"""Smart Parking Admin — Streamlit app.

Run:  streamlit run app.py
"""
from __future__ import annotations

import time

import pandas as pd
import streamlit as st

import anpr
import core

st.set_page_config(page_title="Garage Twin · Parking Admin", page_icon="🅿️", layout="wide")


@st.cache_resource
def get_db():
    return core.connect()


con = get_db()
ss = st.session_state
ss.setdefault("focus", None)        # slot the 3D view should fly to
ss.setdefault("last_ticket", None)  # token of the most recent entry
ss.setdefault("exit_token", None)   # token being processed at the exit gate
ss.setdefault("receipt", None)

st.markdown("""
<style>
  .block-container{padding-top:3rem;padding-bottom:1rem}
  .plate{display:inline-block;font:600 22px/1 ui-monospace,Menlo,Consolas,monospace;letter-spacing:.05em;
    background:#f4f5f0;color:#111;border:2px solid #111;border-radius:6px;padding:8px 12px;margin:4px 0 10px}
  .plate.ev{background:#1d7a3f;color:#fff}
  .ticket{border:1px solid rgba(128,128,128,.35);border-radius:10px;padding:14px 16px}
  .slotbig{font-size:44px;font-weight:700;line-height:1}
</style>
""", unsafe_allow_html=True)


def plate_html(plate: str, vtype: str) -> str:
    return f'<div class="plate {"ev" if vtype == "EV" else ""}">{plate}</div>'


def fmt_time(ts: float) -> str:
    return time.strftime("%d %b %Y, %I:%M %p", time.localtime(ts))


# ---------------------------------------------------------------- sidebar
parked = core.parked(con)
total = len(core.SLOTS)
with st.sidebar:
    st.title("🅿️ Garage Twin")
    st.caption("Parking admin console")
    c1, c2 = st.columns(2)
    c1.metric("Free", total - len(parked))
    c2.metric("Occupied", len(parked))
    st.progress(len(parked) / total, text=f"{round(len(parked) / total * 100)}% full · {total} slots")

    st.subheader("Floors")
    taken = {r["slot"] for r in parked}
    for f, (fid, name) in enumerate(core.FLOORS):
        fs = [s for s in core.SLOTS if s.floor == f]
        free = sum(1 for s in fs if s.id not in taken)
        st.write(f"**{fid}** · {name}: {free} free of {len(fs)}")

    st.subheader("Tariff")
    st.caption("  \n".join(f"{k}: ₹{v['first']} first hour, ₹{v['extra']}/hr after" for k, v in core.TARIFF.items()))

    st.subheader("Data")
    if st.button("Load demo vehicles", width="stretch"):
        n = core.seed_demo(con)
        st.toast(f"Parked {n} sample vehicles")
        st.rerun()
    if st.button("Reset database", width="stretch"):
        core.reset(con)
        ss.update(focus=None, last_ticket=None, exit_token=None, receipt=None)
        st.rerun()

tab3d, tab_in, tab_out, tab_rec = st.tabs(["3D garage", "Entry gate", "Exit gate", "Records"])

# ---------------------------------------------------------------- 3D view
with tab3d:
    if not parked:
        st.info("The garage is empty. Issue a token at the **Entry gate** tab, or click **Load demo vehicles** in the sidebar.")
    html_3d = core.render_viewer_html(core.viewer_state(con, ss.focus))
    if hasattr(st, "iframe"):
        st.iframe(html_3d, height=780)
    else:  # older Streamlit
        import streamlit.components.v1 as components
        components.html(html_3d, height=780, scrolling=False)
    st.caption("Orbit: drag to rotate, right-drag to pan, scroll to zoom. Walk: W A S D to move, drag to look, Q / E to change floor. "
               "Click any slot or car to see its token.")

# ---------------------------------------------------------------- entry gate
with tab_in:
    left, right = st.columns([1.1, 1], gap="large")
    with left:
        st.subheader("1 · Read the number plate")
        src = st.radio("Plate source", ["Camera", "Upload photo", "Upload video", "Type manually"], horizontal=True, label_visibility="collapsed")
        media = None
        if src == "Camera":
            media = st.camera_input("Point the camera at the number plate")
        elif src == "Upload photo":
            media = st.file_uploader("Photo of the vehicle", type=["jpg", "jpeg", "png"])
        elif src == "Upload video":
            media = st.file_uploader("Short video of the vehicle arriving", type=["mp4", "mov", "avi", "mkv"])
        if media is not None:
            if not anpr.available():
                st.info("Automatic plate reading is off. Type the plate below. Reason: " + (anpr.last_error() or "no reader installed (pip install easyocr \"fast-alpr[onnx]\")"))
            else:
                key = f"{src}:{media.name if hasattr(media, 'name') else 'cam'}:{media.size}"
                if ss.get("read_key") != key:          # read each new file once, so the operator's edits are never overwritten
                    with st.spinner("Reading plate…"):
                        if src == "Upload video":
                            import tempfile
                            with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as f:
                                f.write(media.getvalue())
                            found = anpr.read_plate_video(f.name)
                        else:
                            found = anpr.read_plate(media.getvalue())
                    ss["read_key"], ss["read_result"] = key, found
                    if found:
                        ss["entry_plate"] = found
                found = ss.get("read_result")
                if found:
                    st.success(f"Plate read: **{found}** ({anpr.engine_name()}). Check it below before issuing the token.")
                else:
                    st.warning("Couldn't read a plate from this file. Type it below.")

        st.subheader("2 · Confirm and issue token")
        with st.form("entry", clear_on_submit=False):
            plate = st.text_input("Number plate", key="entry_plate", placeholder="TN 09 AB 1234")
            vtype = st.selectbox("Vehicle type", core.VEHICLE_TYPES)
            go = st.form_submit_button("Assign slot & issue token", type="primary", width="stretch")
        if go:
            try:
                row = core.issue_token(con, plate, vtype)
                ss.update(last_ticket=row["token"], focus=row["slot"])
                st.rerun()
            except core.GateError as e:
                st.error(str(e))

    with right:
        st.subheader("Token")
        row = core.find_ticket(con, ss.last_ticket) if ss.last_ticket else None
        if not row:
            st.caption("The token for the next vehicle appears here, with its QR code.")
        else:
            slot = core.SLOT_BY_ID[row["slot"]]
            with st.container(border=True):
                a, b = st.columns([1.2, 1])
                with a:
                    st.markdown(f'<div class="slotbig">{row["slot"]}</div>', unsafe_allow_html=True)
                    st.caption(f"{core.FLOORS[slot.floor][1]} · Row {slot.row} · {core.SLOT_TYPE_LABEL[slot.type]} slot")
                    st.markdown(plate_html(row["plate"], row["vtype"]), unsafe_allow_html=True)
                    st.write(f"**Vehicle:** {row['vtype']}")
                    st.write(f"**Token:** `{row['token']}`")
                    st.write(f"**Entry:** {fmt_time(row['entry_ts'])}")
                with b:
                    png = core.qr_png(row)
                    st.image(png, caption="Scan at exit to pay", width=200)
                    st.download_button("Download QR", png, file_name=f"{row['token']}.png", mime="image/png", width="stretch")
            st.caption("Open the **3D garage** tab to see the vehicle's slot highlighted.")

# ---------------------------------------------------------------- exit gate
with tab_out:
    left, right = st.columns([1.1, 1], gap="large")
    with left:
        st.subheader("Scan the token")
        how = st.radio("Token source", ["Camera", "Upload QR image", "Enter token or plate"], horizontal=True, label_visibility="collapsed")
        text = None
        if how == "Camera":
            shot = st.camera_input("Show the token QR code to the camera")
            if shot is not None:
                text = core.decode_qr(shot.getvalue())
                if not text:
                    st.warning("No QR code found. Hold it closer and try again.")
        elif how == "Upload QR image":
            up = st.file_uploader("Token QR image", type=["png", "jpg", "jpeg"])
            if up is not None:
                text = core.decode_qr(up.getvalue())
                if not text:
                    st.warning("No QR code found in this image.")
        else:
            text = st.text_input("Token or plate", placeholder="TK-1211-1042 or TN 09 AB 1234") or None

        if text:
            t = core.find_ticket(con, text)
            if not t:
                st.error("No ticket matches this token or plate.")
            elif ss.exit_token != t["token"]:
                ss.update(exit_token=t["token"], receipt=None)

    with right:
        st.subheader("Payment")
        if ss.receipt:
            r = ss.receipt
            st.success(f"Paid ₹{r['amount']} · {r['plate']} released from {r['slot']} after {r['dur']}.")
        t = core.find_ticket(con, ss.exit_token) if ss.exit_token else None
        if t and t["status"] == "closed" and not ss.receipt:
            st.info(f"Token {t['token']} was already paid (₹{t['amount']}) on {fmt_time(t['exit_ts'])}.")
        elif t and t["status"] == "parked":
            amount = core.fee(t["vtype"], t["entry_ts"])
            with st.container(border=True):
                st.markdown(plate_html(t["plate"], t["vtype"]), unsafe_allow_html=True)
                c1, c2 = st.columns(2)
                c1.write(f"**Slot:** {t['slot']}")
                c1.write(f"**Vehicle:** {t['vtype']}")
                c2.write(f"**Token:** `{t['token']}`")
                c2.write(f"**Entry:** {time.strftime('%I:%M %p', time.localtime(t['entry_ts']))}")
                st.write(f"**Parked for:** {core.fmt_duration(time.time() - t['entry_ts'])}")
                st.metric("Amount to collect", f"₹{amount}")
                if st.button("Payment received · open barrier", type="primary", width="stretch"):
                    row, paid = core.close_ticket(con, t["token"])
                    ss.receipt = {"amount": paid, "plate": row["plate"], "slot": row["slot"],
                                  "dur": core.fmt_duration(time.time() - row["entry_ts"])}
                    ss.focus = None
                    st.rerun()
        elif not ss.receipt:
            st.caption("Scan or enter a token to see the amount due.")

# ---------------------------------------------------------------- records
with tab_rec:
    rows = core.history(con)
    if not rows:
        st.caption("No tickets yet.")
    else:
        df = pd.DataFrame([dict(r) for r in rows])
        df["entry"] = df["entry_ts"].map(lambda x: time.strftime("%Y-%m-%d %H:%M", time.localtime(x)))
        df["exit"] = df["exit_ts"].map(lambda x: time.strftime("%Y-%m-%d %H:%M", time.localtime(x)) if pd.notna(x) else "")
        df["fee due / paid (₹)"] = [r["amount"] if r["status"] == "closed" else core.fee(r["vtype"], r["entry_ts"]) for r in rows]
        today0 = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        paid_today = df[(df.status == "closed") & (df.exit_ts >= today0)]["amount"].sum()
        c1, c2, c3 = st.columns(3)
        c1.metric("Revenue today", f"₹{int(paid_today)}")
        c2.metric("Exits today", int(((df.status == "closed") & (df.exit_ts >= today0)).sum()))
        c3.metric("Inside now", int((df.status == "parked").sum()))
        show = df[["token", "plate", "vtype", "slot", "entry", "exit", "status", "fee due / paid (₹)"]]
        st.dataframe(show, width="stretch", hide_index=True)
        st.download_button("Download CSV", show.to_csv(index=False).encode(), "parking_records.csv", "text/csv")