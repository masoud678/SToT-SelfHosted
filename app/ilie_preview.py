"""One-shot private owner QA. Explicitly arm one owned URL; never collect other users.
Encrypted, separate from research, one record, maximum 24-hour retention.
"""
import argparse
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path
from .config import settings
from .instagram import classify
from . import quota

TTL=86400

def paths():
    root=settings.data_dir/'ilie_owner_qa'
    return root, root/'armed.enc', root/'report.enc'

def key():
    return hmac.new(settings.resolved_secret().encode(), b'ilie-owner-qa-v1', hashlib.sha256).digest()

def write(path, value):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp=path.with_name('.'+secrets.token_hex(10))
    nonce=os.urandom(12)
    data=nonce+AESGCM(key()).encrypt(nonce,json.dumps(value,ensure_ascii=False,allow_nan=False).encode(),b'ilie-owner-qa-v1')
    fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    try:
        with os.fdopen(fd,'wb') as f: f.write(data)
        os.replace(tmp,path)
    finally: tmp.unlink(missing_ok=True)

def read(path):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not path.exists(): return None
    blob=path.read_bytes()
    obj=json.loads(AESGCM(key()).decrypt(blob[:12],blob[12:],b'ilie-owner-qa-v1'))
    if obj['expires'] <= time.time():
        path.unlink(missing_ok=True)
        return None
    return obj

def purge():
    for path in paths()[1:]:
        if path.exists() and path.stat().st_mtime < time.time()-TTL: path.unlink(missing_ok=True)

def arm(url):
    if not os.environ.get('OWNER_TRANSCRIPTION_EMAIL','').strip(): raise ValueError('owner email not configured')
    link=classify(url)
    if not link.shortcode: raise ValueError('Use a canonical owned post/reel URL')
    _, marker, report=paths()
    report.unlink(missing_ok=True)
    write(marker, {'url':link.url,'expires':time.time()+TTL,'armed_at':time.time()})

def capture(job, entry, **kwargs):
    if job['source_type']!='post' or not quota.is_owner_key(job['quota_key']): return False
    _, marker, report=paths()
    armed=read(marker)
    if not armed or classify(entry.url).url != armed['url']: return False
    # Only a new request submitted after explicit authorization may qualify.
    from datetime import datetime
    created=datetime.fromisoformat(job['created_at']).timestamp()
    if created < armed['armed_at']: return False
    from .ilie_record import build
    obj=build(job,entry,**kwargs,full=True,purpose='owner_private_test',consent_given=True,rights_confirmed=True)
    write(report,{'expires':time.time()+TTL,'record':obj})
    marker.unlink(missing_ok=True)
    return True

def main():
    p=argparse.ArgumentParser(); sub=p.add_subparsers(dest='cmd',required=True)
    a=sub.add_parser('arm'); a.add_argument('url'); a.add_argument('--confirm-owned-content',action='store_true',required=True)
    sub.add_parser('export'); sub.add_parser('clear')
    a=p.parse_args()
    if a.cmd=='arm': arm(a.url); print('ILIE_OWNER_TEST_ARMED')
    elif a.cmd=='clear':
        for path in paths()[1:]: path.unlink(missing_ok=True)
        print('ILIE_OWNER_TEST_CLEARED')
    else:
        obj=read(paths()[2]);
        if not obj: raise SystemExit('No completed owner test report. Submit the armed URL from the owner account.')
        print(json.dumps(obj['record'],indent=2,ensure_ascii=False,allow_nan=False))

if __name__=='__main__': main()
