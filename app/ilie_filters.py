"""Explicit, inclusive UTC collection-date filters for owner encrypted exports."""
from datetime import date

def predicate_for(body):
    start=date.fromisoformat(body.date_from) if body.date_from else None
    end=date.fromisoformat(body.date_to) if body.date_to else None
    if start and end and start>end: raise ValueError('Invalid date range.')
    if len(body.language)>12 or len(body.topic)>80: raise ValueError('Filter too long.')
    if body.min_views is not None and not 0 <= body.min_views <= 10**15: raise ValueError('Invalid minimum views.')
    if not (body.ilie_only or start or end or body.language or body.topic or body.min_views is not None): return None
    def matches(rec):
        if rec.get('category') not in ('ilie_video_record','ilie_instagram_record','ilie_education_insights'): return False
        r=rec['data']['record']; source=r.get('source',{}); meta=r['metadata']
        day=date.fromisoformat((source.get('collected_at') or rec['created'])[:10])
        if start and day<start or end and day>end: return False
        if body.language and (meta.get('language') or '').casefold()!=body.language.casefold(): return False
        if body.topic and body.topic.casefold() not in [t.casefold() for t in (r.get('analysis') or {}).get('main_topics',[])]: return False
        views=r.get('engagement',{}).get('views')
        return body.min_views is None or (views is not None and views>=body.min_views)
    return matches
