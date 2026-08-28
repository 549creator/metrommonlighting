import sqlite3
from datetime import datetime, date
import streamlit as st
import pandas as pd

# ---------------------------------------------------------
# DATABASE INITIALIZATION & HELPERS
# ---------------------------------------------------------
DB_FILE = "shifts_system.db"

def get_db():
    conn = sqlite3.connect(DB_FILE, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()
    
    # Users table
    c.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            role TEXT DEFAULT 'resident',
            queue_position INTEGER NOT NULL
        )
    ''')
    
    # Shifts table
    c.execute('''
        CREATE TABLE IF NOT EXISTS shifts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shift_date TEXT NOT NULL,
            shift_type TEXT NOT NULL, -- 'Weekend' or 'Weekday'
            start_time TEXT NOT NULL,
            end_time TEXT NOT NULL,
            status TEXT DEFAULT 'Open', -- 'Open', 'Assigned', 'Closed'
            assigned_to TEXT DEFAULT NULL,
            draft_round INTEGER DEFAULT 1 -- 1, 2, or 3 for weekend draft
        )
    ''')
    
    # Opt-in bids table for ad-hoc weekday shifts
    c.execute('''
        CREATE TABLE IF NOT EXISTS bids (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            shift_id INTEGER NOT NULL,
            user_name TEXT NOT NULL,
            bid_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(shift_id, user_name)
        )
    ''')
    
    # Seed default resident roster if empty
    c.execute("SELECT COUNT(*) as cnt FROM users")
    if c.fetchone()['cnt'] == 0:
        default_residents = [f"Resident {i+1}" for i in range(16)]
        for idx, res in enumerate(default_residents):
            c.execute("INSERT INTO users (name, role, queue_position) VALUES (?, 'resident', ?)", (res, idx + 1))
        # Admin user
        c.execute("INSERT INTO users (name, role, queue_position) VALUES ('Chief Admin', 'admin', 999)")
        
    conn.commit()
    conn.close()

# ---------------------------------------------------------
# ROLLING QUEUE LOGIC
# ---------------------------------------------------------
def rotate_user_to_bottom(user_name):
    """Moves the assigned resident to the bottom of the rolling priority list."""
    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT queue_position FROM users WHERE name = ?", (user_name,))
    curr = c.fetchone()
    if not curr:
        conn.close()
        return
    curr_pos = curr['queue_position']
    
    # Shift everyone behind this user up by 1
    c.execute("UPDATE users SET queue_position = queue_position - 1 WHERE queue_position > ? AND role = 'resident'", (curr_pos,))
    
    # Place current user at maximum resident rank
    c.execute("SELECT MAX(queue_position) as max_pos FROM users WHERE role = 'resident'")
    max_pos = c.fetchone()['max_pos'] or 1
    c.execute("UPDATE users SET queue_position = ? WHERE name = ?", (max_pos, user_name))
    
    conn.commit()
    conn.close()

# ---------------------------------------------------------
# UI SETUP & AUTHENTICATION
# ---------------------------------------------------------
st.set_page_config(page_title="Extra Duty Shift Manager", layout="wide")
init_db()

st.title("🏥 Trainee Shift Allocation Portal")
st.caption("Fair, rolling-priority shift scheduler & ad-hoc claim manager")

conn = get_db()
users_df = pd.read_sql("SELECT name, role, queue_position FROM users ORDER BY queue_position ASC", conn)
user_list = users_df['name'].tolist()

# User selector simulation (Replaces full auth token for simplicity)
selected_user = st.sidebar.selectbox("👤 Logged In As:", user_list)
current_user_row = users_df[users_df['name'] == selected_user].iloc[0]
is_admin = current_user_row['role'] == 'admin'

st.sidebar.markdown("---")
st.sidebar.subheader("📊 Live Rolling Priority")
st.sidebar.dataframe(
    users_df[users_df['role'] == 'resident'][['queue_position', 'name']],
    hide_index=True,
    use_container_width=True
)

# ---------------------------------------------------------
# TABS INTERFACE
# ---------------------------------------------------------
tab_weekend, tab_weekday, tab_myshifts, tab_admin = st.tabs([
    "📅 Weekend Draft", 
    "⚡ Ad-Hoc Weekday Shifts", 
    "📋 My Confirmed Shifts", 
    "🛠 Admin Console"
])

# ---------------------------------------------------------
# TAB 1: WEEKEND DRAFT
# ---------------------------------------------------------
with tab_weekend:
    st.header("Bi-Monthly Weekend Shift Selection (11 AM - 7 PM)")
    
    # Check current user's claims in this cycle
    c = conn.cursor()
    c.execute("SELECT COUNT(*) as claimed_count FROM shifts WHERE shift_type='Weekend' AND assigned_to=?", (selected_user,))
    user_claims = c.fetchone()['claimed_count']
    
    # Current active draft round configuration (Global state)
    st.info(f"**Your Status:** You currently have **{user_claims}** weekend shift(s) confirmed.")
    
    weekend_shifts = pd.read_sql("""
        SELECT id, shift_date, start_time, end_time, draft_round, status, assigned_to 
        FROM shifts 
        WHERE shift_type = 'Weekend'
        ORDER BY shift_date ASC
    """, conn)
    
    if weekend_shifts.empty:
        st.write("No weekend shifts currently scheduled.")
    else:
        for _, shift in weekend_shifts.iterrows():
            col1, col2, col3, col4 = st.columns([3, 2, 2, 2])
            with col1:
                st.write(f"📅 **{shift['shift_date']}** ({shift['start_time']} - {shift['end_time']})")
            with col2:
                st.write(f"Draft Round: **Round {shift['draft_round']}**")
            with col3:
                status_badge = "🟢 Available" if shift['status'] == 'Open' else f"🔒 Claimed by {shift['assigned_to']}"
                st.write(status_badge)
            with col4:
                if shift['status'] == 'Open':
                    # Round limits validation:
                    can_claim = False
                    if shift['draft_round'] == 1 and user_claims < 1:
                        can_claim = True
                    elif shift['draft_round'] == 2 and user_claims < 2:
                        can_claim = True
                    elif shift['draft_round'] == 3:
                        can_claim = True
                        
                    if can_claim:
                        if st.button("Claim Shift", key=f"claim_{shift['id']}"):
                            c.execute("UPDATE shifts SET status='Assigned', assigned_to=? WHERE id=?", (selected_user, shift['id']))
                            conn.commit()
                            rotate_user_to_bottom(selected_user)
                            st.success(f"Shift on {shift['shift_date']} assigned to you!")
                            st.rerun()
                    else:
                        st.caption("⚠️ Exceeds round limit")

# ---------------------------------------------------------
# TAB 2: AD-HOC WEEKDAY SHIFTS (FAIR PRIORITY QUEUE)
# ---------------------------------------------------------
with tab_weekday:
    st.header("⚡ Weekday Ad-Hoc Opportunities")
    st.write("Opt in before the deadline. The system assigns the shift to the highest person on the priority queue.")
    
    weekday_shifts = pd.read_sql("""
        SELECT id, shift_date, start_time, end_time, status, assigned_to 
        FROM shifts 
        WHERE shift_type = 'Weekday' AND status != 'Assigned'
        ORDER BY shift_date ASC
    """, conn)
    
    if weekday_shifts.empty:
        st.info("No open ad-hoc weekday shifts at this moment.")
    else:
        for _, shift in weekday_shifts.iterrows():
            with st.container():
                col1, col2, col3 = st.columns([3, 2, 2])
                with col1:
                    st.subheader(f"Shift: {shift['shift_date']}")
                    st.write(f"🕒 Hours: {shift['start_time']} - {shift['end_time']}")
                
                # Check if current user has already opted in
                c.execute("SELECT id FROM bids WHERE shift_id=? AND user_name=?", (shift['id'], selected_user))
                has_bid = c.fetchone() is not None
                
                with col2:
                    c.execute("SELECT COUNT(*) as bid_cnt FROM bids WHERE shift_id=?", (shift['id'],))
                    bid_count = c.fetchone()['bid_cnt']
                    st.metric("Total Opt-Ins", bid_count)
                    
                with col3:
                    if not has_bid:
                        if st.button("🙋 Opt In", key=f"bid_{shift['id']}"):
                            c.execute("INSERT INTO bids (shift_id, user_name) VALUES (?, ?)", (shift['id'], selected_user))
                            conn.commit()
                            st.success("Opted in successfully!")
                            st.rerun()
                    else:
                        st.success("✓ You opted in")
                st.divider()

# ---------------------------------------------------------
# TAB 3: MY CONFIRMED SHIFTS
# ---------------------------------------------------------
with tab_myshifts:
    st.header(f"Confirmed Shifts: {selected_user}")
    my_shifts = pd.read_sql("""
        SELECT shift_date, shift_type, start_time, end_time, status 
        FROM shifts 
        WHERE assigned_to = ?
        ORDER BY shift_date ASC
    """, conn, params=(selected_user,))
    
    if my_shifts.empty:
        st.write("You have not claimed any shifts yet.")
    else:
        st.dataframe(my_shifts, use_container_width=True, hide_index=True)

# ---------------------------------------------------------
# TAB 4: ADMIN CONSOLE
# ---------------------------------------------------------
with tab_admin:
    if not is_admin:
        st.warning("🔒 Administrative access restricted to Chief/Coordinator accounts.")
    else:
        st.header("🛠 Program Administration")
        
        st.subheader("1. Post New Batch of Shifts")
        with st.form("create_shift_form"):
            s_date = st.date_input("Shift Date", min_value=date.today())
            s_type = st.selectbox("Shift Type", ["Weekend", "Weekday"])
            s_start = st.text_input("Start Time", "11:00 AM")
            s_end = st.text_input("End Time", "07:00 PM")
            s_round = st.selectbox("Draft Round Phase", [1, 2, 3], index=0)
            submitted = st.form_submit_button("Post Shift")
            
            if submitted:
                c.execute("""
                    INSERT INTO shifts (shift_date, shift_type, start_time, end_time, draft_round, status)
                    VALUES (?, ?, ?, ?, ?, 'Open')
                """, (s_date.strftime("%Y-%m-%d"), s_type, s_start, s_end, s_round))
                conn.commit()
                st.success("Shift posted successfully!")
                st.rerun()
                
        st.subheader("2. Resolve Weekday Shift Opt-Ins")
        open_bidded_shifts = pd.read_sql("""
            SELECT DISTINCT s.id, s.shift_date, s.start_time, s.end_time 
            FROM shifts s 
            JOIN bids b ON s.id = b.shift_id 
            WHERE s.status = 'Open' AND s.shift_type = 'Weekday'
        """, conn)
        
        if open_bidded_shifts.empty:
            st.write("No weekday shifts pending auto-assignment.")
        else:
            for _, s_row in open_bidded_shifts.iterrows():
                st.write(f"**Shift {s_row['shift_date']} ({s_row['start_time']} - {s_row['end_time']})**")
                
                # Fetch all bidders ordered by priority queue
                bidders = pd.read_sql("""
                    SELECT b.user_name, u.queue_position 
                    FROM bids b 
                    JOIN users u ON b.user_name = u.name 
                    WHERE b.shift_id = ?
                    ORDER BY u.queue_position ASC
                """, conn, params=(s_row['id'],))
                
                st.dataframe(bidders, hide_index=True)
                
                if st.button(f"Auto-Assign Shift #{s_row['id']} to Top Bidder", key=f"resolve_{s_row['id']}"):
                    top_candidate = bidders.iloc[0]['user_name']
                    c.execute("UPDATE shifts SET status='Assigned', assigned_to=? WHERE id=?", (top_candidate, s_row['id']))
                    conn.commit()
                    rotate_user_to_bottom(top_candidate)
                    st.success(f"Assigned to {top_candidate} and rotated them to bottom of queue!")
                    st.rerun()