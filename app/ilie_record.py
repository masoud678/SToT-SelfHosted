"""ILIE 2.0 per-media record. No network requests or generative claims."""
from datetime import datetime, timezone
import re
import math
from .ilie import analyze_text, publication_record
from .instagram import classify, USERNAME_RE

VERSION = '2.0'

def now():
    return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')

def string(value, maximum=10000):
    return value[:maximum] if isinstance(value, str) and value.strip() else None

def count(value):
    return value if type(value) is int and 0 <= value <= 10**15 else None

def seconds(value):
    return round(value, 3) if type(value) in (int,float) and math.isfinite(value) and value >= 0 else None

def metadata_from_info(info):
    """Only allowlisted provider fields, not raw extractor JSON or direct media URLs."""
    username = info.get('uploader_id')
    username = username if isinstance(username, str) and USERNAME_RE.fullmatch(username) and not username.isdigit() else None
    caption = string(info.get('description'))
    return {'caption': caption, 'username': username,
            'followers_count': count(info.get('channel_follower_count')),
            'posts_count': None, 'views': count(info.get('view_count')),
            'likes': count(info.get('like_count')), 'comments': count(info.get('comment_count')),
            'provider': 'yt_dlp', 'snapshot_at': now()}

def analysis_for(text, segments, language):
    text = text or ''
    basic = analyze_text(text)
    sentences = [x.strip() for x in re.split(r'(?<=[.!?؟。])\s+|\n+', text) if x.strip()]
    # Select distributed sentences to cover the content, not only its opening.
    selected = sorted({0, len(sentences)//2, len(sentences)-1}) if sentences else []
    summary = ' '.join(sentences[i] for i in selected)[:700] or None
    # A segment crossing the 3-second boundary cannot establish exact first-3s words.
    early = [s for s in segments if 0 <= s['start'] < 3 and s['end'] <= 3]
    overlaps = any(s['start'] < 3 < s['end'] for s in segments)
    hook = ' '.join(s['text'] for s in early).strip() or None
    cta = next((s[:500] for s in sentences if re.search(r'\b(?:subscribe|follow me|follow us|follow to|follow for|follow along|click the link|comment below|share this|sign up|buy now)\b|دنبال کنید|سابسکرایب|لینک را', s, re.I)), None)
    # These are rule-based candidate inferences, not observed demographics.
    hits = set(basic['keywords'])
    sectors, audiences = [], []
    if hits & {'robot','robotics','servo','servos','ربات'}:
        sectors.append('Robotics'); audiences.append('Robotics enthusiasts')
    if hits & {'esp32','esp32-s3','arduino','embedded systems','electronics','3d printing'}:
        sectors.append('Embedded systems and electronics'); audiences.append('Makers and electronics developers')
    if hits & {'hvac','compressor','refrigeration'}:
        sectors.append('HVAC/R'); audiences.append('HVAC/R professionals and learners')
    if hits & {'ai','artificial intelligence','هوش مصنوعی'}:
        sectors.append('Artificial intelligence'); audiences.append('AI enthusiasts')
    return {'summary': summary, 'main_topics': basic['topics'], 'keywords': basic['keywords'],
            'business_sectors': sectors or None, 'target_audience': audiences or None,
            'hook_first_3s': None if overlaps else hook, 'call_to_action': cta,
            'method': {'summary':'extractive_distributed_sentences', 'topics':'local_keyword_rules_limited_en_fa',
                       'hook':'complete_whisper_segments_in_first_3s_only', 'cta':'explicit_phrase_match', 'business_sectors':'rule_based_inference', 'target_audience':'rule_based_inference'},
            'hook_boundary_uncertain': overlaps}

def build(job, entry, *, text, language, duration, processing_seconds, segments=(), full=False,
          purpose='research', consent_given=False, rights_confirmed=False):
    is_link = job['source_type'] in ('post','profile')
    # Full link content is permitted only in explicit, owner-controlled QA, never research.
    if full and is_link and purpose != 'owner_private_test':
        raise ValueError('Instagram transcript research is not permitted')
    raw = (getattr(entry, 'ilie_metadata', None) or {}) if is_link else {}
    publication = publication_record(entry) if is_link else None
    publication = publication or {}
    link = classify(entry.url) if is_link else None
    if link and (link.kind != 'post' or not link.shortcode):
        raise ValueError('canonical individual video URL required')
    caption = raw.get('caption') if rights_confirmed else None
    # Extract only observed caption tokens. Null means caption unavailable.
    hashtags = list(dict.fromkeys(re.findall(r'(?<!\w)#[\w]+', caption)))[:100] if caption is not None else None
    mentions = list(dict.fromkeys(re.findall(r'(?<!\w)@[A-Za-z0-9_.]+', caption)))[:100] if caption is not None else None
    record = {'schema_version': VERSION, 'engine':'ILIE', 'platform':'instagram' if is_link else 'upload',
        'source': {'url':link.url if link else None, 'shortcode':link.shortcode if link else None,
                   'source_type':job['source_type'], 'consent_given':consent_given,
                   'rights_confirmed':rights_confirmed, 'purpose':purpose, 'collected_at':now()},
        'metadata': {'media_type':publication.get('content_type') if is_link else 'uploaded_media',
                     'caption':caption, 'hashtags':hashtags, 'mentions':mentions,
                     'published_at':publication.get('published_at'), 'published_date':publication.get('published_date'),
                     'duration_seconds':seconds(duration), 'language':language},
        'account': {k:raw.get(k) for k in ('username','followers_count','posts_count')},
        'engagement': {**{k:raw.get(k) for k in ('views','likes','comments')},
                       'snapshot_at':raw.get('snapshot_at'), 'snapshot_date':(raw.get('snapshot_at') or '')[:10] or None},
        'transcript': {'source':'speech_to_text' if full else None, 'model':job['model'] if full else None,
                       'text':text if full else None},
        'analysis':analysis_for(text, segments, language) if full else None,
        'performance': {'model':job['model'], 'processing_seconds':seconds(processing_seconds), 'outcome':'success'},
        'data_quality': {'metadata_provider':raw.get('provider'), 'publication_date_source':publication.get('publication_date_source'),
                         'metadata_origin':'existing_download_metadata_only', 'caption_max_characters':10000, 'engagement_counts':'provider_reported_not_independently_verified', 'visual_analysis':False,
                         'transcript_included':full, 'missing_fields':[]}}
    for section in ('source','metadata','account','engagement','transcript','analysis','performance'):
        value = record[section]
        if value is None: record['data_quality']['missing_fields'].append(section)
        else: record['data_quality']['missing_fields'].extend(f'{section}.{k}' for k,v in value.items() if v is None)
    return record
