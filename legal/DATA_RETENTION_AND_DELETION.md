# Data Retention and Deletion

> **Self-hosted edition, template version 2026-12-09-draft.** Adjust to your situation before other people use your instance.

We keep personal information only as long as it is needed for the purpose it was collected for. Retention is enforced automatically by the server.

| Data | Retention | How it is deleted |
|---|---|---|
| Downloaded or uploaded video files | Until processing of that video ends (success, failure or cancellation) | Deleted immediately by the worker; leftover files are removed at server start |
| Extracted audio | In memory only during transcription | Released when transcription ends |
| Transcripts | 30 days (configurable) | Automatic hourly clean-up; you can delete them earlier in History |
| Job records (link, status, timestamps) | 30 days | Automatic clean-up |
| Account record (email, user ID, creation date, status, terms acceptance, consent choices) | Until you delete your account | Settings → Delete account |
| Consent history | Until you delete your account | Deleted with the account |
| Sessions | Up to 30 days, or until sign-out | Removed at sign-out and by automatic clean-up |
| Email sign-in tokens (hashed) | Expire after 15 minutes; records removed after 24 hours | Automatic clean-up |
| Daily usage counters (keyed hash of email) | Until the end of the quota day | Automatic clean-up |
| IP-based rate-limit counters | In memory, at most 1 hour | Not written to disk |
| Anonymous telemetry (only if you opted in) | **[Owner to set, proposed 12 months]** | Not linked to any account, so it cannot be deleted per user |
| Research records (only with research consent) | **[Owner to set, default 365 days]**, encrypted, stored separately | Automatic purge; Settings → Delete my research contributions; account deletion |
| Research consent decision | Until account deletion | Deleted with the account |
| Server logs | **[Owner to set, proposed 14 days]** | Log rotation |

## Account deletion

Settings → Delete account (type `DELETE` to confirm) immediately:

1. cancels any queued or running job and deletes its temporary files;
2. deletes your account, transcripts, job history, sessions, pending sign-in links and consent records.

Backups, if enabled in production, may keep deleted data until they expire. **[Owner to define the backup retention period, proposed 7 days.]**

*Note (legal review):* BC PIPA s. 35 requires an organization that uses personal information to make a decision directly affecting an individual to keep it for at least one year after the decision. SToT makes no such decisions, apart from possible account suspensions for abuse. Counsel should confirm whether suspension records need a separate retention rule.
