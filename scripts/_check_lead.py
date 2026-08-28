import sqlite3

conn = sqlite3.connect("leadagent.db")
conn.row_factory = sqlite3.Row
rows = conn.execute(
    """
    SELECT l.id, l.company_name, l.email, l.status, m.subject, m.status AS msg_status,
           m.sent_at, m.provider_message_id
    FROM leads l
    JOIN outreach_messages m ON m.lead_id = l.id
    WHERE l.email LIKE '%klinikankara%'
    ORDER BY m.id DESC LIMIT 3
    """
).fetchall()
for r in rows:
    print(dict(r))
