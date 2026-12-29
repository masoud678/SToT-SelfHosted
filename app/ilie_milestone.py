"""Owner-only milestone status and optional SMTP notification. No record contents leave the server."""
import argparse,json,os,smtplib,ssl
from email.message import EmailMessage
from . import ilie_archive,research
from .config import settings
from .db import transaction
THRESHOLD=100

def status():
    n=ilie_archive.status()['eligible_ilie_records']
    return {'eligible_records':n,'threshold':THRESHOLD,'milestone':n//THRESHOLD,'next_milestone':(n//THRESHOLD+1)*THRESHOLD,'ready':n>=THRESHOLD,'smtp_configured':bool(settings.smtp_configured)}

def notify():
    s=status()
    if not research.collection_active() or not s['ready']: return 'NO_MILESTONE'
    if not settings.smtp_configured: return 'SMTP_NOT_CONFIGURED'
    # Only aggregate counts and a fixed dashboard link are sent, never research contents.
    recipient=os.environ.get('OWNER_TRANSCRIPTION_EMAIL','').strip()
    if not recipient: return 'OWNER_EMAIL_NOT_CONFIGURED'
    with transaction() as c:
        c.execute('CREATE TABLE IF NOT EXISTS ilie_milestone (id INTEGER PRIMARY KEY CHECK(id=1), sent INTEGER NOT NULL)')
        row=c.execute('SELECT sent FROM ilie_milestone WHERE id=1').fetchone()
        if row and row[0]>=s['milestone']: return 'ALREADY_NOTIFIED'
        msg=EmailMessage(); msg['From']=settings.smtp_from; msg['To']=recipient; msg['Subject']='SToT: ILIE archive milestone'
        msg.set_content(f"{s['eligible_records']} eligible ILIE records are ready. Sign in to your owner dashboard to export them.\n{settings.base_url}/admin/login\n")
        if not settings.smtp_starttls: return 'SMTP_TLS_REQUIRED'
        with smtplib.SMTP(settings.smtp_host,settings.smtp_port,timeout=10) as server:
            server.starttls(context=ssl.create_default_context())
            if settings.smtp_user: server.login(settings.smtp_user,settings.smtp_password)
            server.send_message(msg)
        c.execute('INSERT INTO ilie_milestone(id,sent) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET sent=excluded.sent',(s['milestone'],))
    return 'MILESTONE_SENT'

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('action',choices=['status','notify']);a=p.parse_args()
    print(json.dumps(status(),indent=2) if a.action=='status' else notify())
