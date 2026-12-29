"""Authenticated, opt-in contact feedback; separate from research."""
from datetime import timedelta
from .db import db, transaction, utcnow, iso
from .errors import ApiError
CATEGORIES = ('Feature suggestion','Report a problem','Transcription quality','General feedback')
STATUSES = ('New','Reviewed','Resolved')
DDL = '''CREATE TABLE IF NOT EXISTS feedback (
 id INTEGER PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 category TEXT NOT NULL, message TEXT NOT NULL, allow_contact INTEGER NOT NULL DEFAULT 0,
 status TEXT NOT NULL DEFAULT 'New', created_at TEXT NOT NULL)'''

def _ensure_table(c):
    c.execute(DDL)
    if 'display_name' not in {r['name'] for r in c.execute('PRAGMA table_info(feedback)')}:
        c.execute('ALTER TABLE feedback ADD COLUMN display_name TEXT')

def submit(uid, category, message, allow_contact=False, display_name=None):
    display_name = (display_name or '').strip() or None
    if display_name and len(display_name)>80:
        raise ApiError(400,'invalid_feedback','Name must be at most 80 characters.')
    message=message.strip()
    if category not in CATEGORIES or not 5<=len(message)<=2000:
        raise ApiError(400,'invalid_feedback','Choose a category and enter 5–2,000 characters.')
    with transaction() as c:
        _ensure_table(c)
        c.execute('DELETE FROM feedback WHERE created_at < ?', (iso(utcnow()-timedelta(days=365)),))
        n=c.execute('SELECT count(*) FROM feedback WHERE user_id=? AND created_at>=?',(uid,iso(utcnow()-timedelta(days=1)))).fetchone()[0]
        if n>=3: raise ApiError(429,'feedback_limit','You may submit up to three feedback messages per 24 hours.')
        if c.execute('SELECT count(*) FROM feedback').fetchone()[0]>=5000: raise ApiError(503,'feedback_full','Feedback is temporarily unavailable.')
        c.execute('INSERT INTO feedback(user_id,category,message,allow_contact,created_at,display_name) VALUES(?,?,?,?,?,?)',(uid,category,message,int(allow_contact),iso(utcnow()),display_name))
    return {'ok':True}

def list_items(limit=100):
    with transaction() as c:
        _ensure_table(c)
        c.execute('DELETE FROM feedback WHERE created_at < ?', (iso(utcnow()-timedelta(days=365)),))
        return [dict(r) for r in c.execute('SELECT f.id,f.display_name AS name,f.status,f.category,f.created_at,f.message,CASE WHEN f.allow_contact=1 THEN u.email ELSE NULL END AS contact_email FROM feedback f JOIN users u ON u.id=f.user_id ORDER BY f.id DESC LIMIT ?', (min(max(int(limit),1),5000),))]

def change_status(item,status):
    if status not in STATUSES: raise ApiError(400,'invalid_status','Invalid feedback status.')
    with transaction() as c:
        _ensure_table(c)
        if c.execute('UPDATE feedback SET status=? WHERE id=?',(status,item)).rowcount!=1: raise ApiError(404,'not_found','Feedback not found.')
    return {'ok':True}
