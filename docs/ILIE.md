# ILIE — Instagram Learning & Intelligence Engine

ILIE turns the transcripts and public post metadata you collect into structured, exportable analysis. It runs locally, is rule-based and deterministic, and never sends anything anywhere. It is a **downstream layer**: it reads what the extraction pipeline stored and never changes how posts are retrieved.

## Capabilities

| Area | What ILIE produces | Status |
|---|---|---|
| Content classification | Hierarchical topic taxonomy (English and Persian lexicons), subtopics, key terms, audience, complexity, purpose | Implemented, rule-based |
| Hook analysis | 20 hook types (question, bold claim, story, contrarian, number list, ...), features and the opening window of the transcript | Implemented (text only; timing is estimated) |
| Script structure | Opening / body / closing, pacing, information density, format | Implemented (relative positions) |
| Caption and CTA | Caption structure, hashtags, CTA types and position | When Meta supplies the caption |
| Communication style | Tones and rhetorical techniques | Implemented, content-level |
| Performance | Age-adjusted engagement rates, ratios, growth and acceleration windows, percentile, rank, tier | Implemented; windows filled from real repeated observations |
| Virality indicators | Comparison with the account's own history and with peer/topic/language/duration groups; groups under 5 posts are suppressed | Implemented |
| Strategy | Associations with evidence strength, trends, account/category comparison, recommendations marked *evidence* or *exploratory* | Implemented; weak on small data by design |
| Learning and evaluation | Pattern model, hold-out evaluation, a promotion gate and rollback; versions are only activated when the gate passes | Implemented; with little data nothing is activated and the dashboard says so |
| Visual analysis | On-screen text, framing, transitions | **Not supported** (no media is retained) |
| Shares, saves, reach of third-party accounts | – | **Restricted**: Meta does not provide them |

Scores are indicators computed from the data you collected, not predictions or guarantees.

## Dashboard

Sign in to `/admin/login` → *ILIE*. Overview, filters, distributions, rankings, comparisons, trends, strategy and the learning/evaluation panel. The brand profile used for recommendations is `schemas/ilie_brand_profile.json`; edit it to describe your own account.

## JSON export (admin only)

Four modes, streamed (nothing is written to disk), JSON or JSONL, optionally gzip, validated against `schemas/ilie_export_schema_v6.json`:

| Mode | Contents |
|---|---|
| `single_post` | One post with transcript analysis and performance |
| `batch` | All posts of one transcription job |
| `profile` | One account's posts and account-level analytics |
| `master` | Everything collected on this instance |

Exports contain only data **you** collected, never the consent-based research store (a separate, encrypted store that is off by default). Export endpoints require an administrator session (two-factor when required by `ADMIN_REQUIRE_2FA`).

## Data and privacy

Tables prefixed `ilx_` in the local SQLite database. Delete a post or account in the app and the analysis is reconciled. Learning never trains on research-program records; no neural or LLM learning is included.

More detail: [Architecture](ARCHITECTURE.md), `schemas/` (JSON schemas), `tools/make_data_dictionary.py` (data dictionary generator), `tools/ilie_audit.py`.
