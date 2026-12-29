"""Coarse educational/research insights; no original content or external identifiers."""
import math
import re
from .ilie import analyze_text, TOPICS

CATEGORY = 'ilie_education_insights'

def band(value, bounds):
    if isinstance(value, bool) or not isinstance(value, (int,float)) or not math.isfinite(value) or value < 0:
        return None
    for bound in bounds:
        if value < bound: return f'under_{bound}'
    return f'{bounds[-1]}_plus'

def build(job, *, text, language, duration, processing_seconds):
    a = analyze_text(text)
    lang = language if isinstance(language,str) and re.fullmatch('[a-z]{2,3}',language) else None
    return {'schema_version':'3.0','engine':'ILIE','platform':'upload' if job['source_type']=='upload' else 'instagram',
            'metadata':{'language':lang,'duration_band_seconds':band(duration,(15,30,60,180,600))},
            'analysis':{'main_topics':[t for t in a['topics'] if t in TOPICS],
                        'keywords':sorted(set(a['keywords']) & {k for terms in TOPICS.values() for k in terms})[:20],
                        'method':'fixed_vocabulary_rules_not_verified'},
            'performance':{'model':job['model'] if job['model'] in ('tiny','base','small','medium','large-v3') else 'other',
                           'processing_band_seconds':band(processing_seconds,(5,10,30,60,180)), 'outcome':'success'}}

def export_record(rec):
    if rec.get('category') != CATEGORY: return rec
    return {'category':CATEGORY,'created_date':rec['created'][:10], 'data':rec['data']}
