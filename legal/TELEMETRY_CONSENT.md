# Optional Telemetry Consent

> **Self-hosted edition, template version 2026-12-09-draft.** Adjust to your situation before other people use your instance.

"Help improve SToT by sharing anonymous performance data. (Optional)"

This choice is **separate** from accepting the Privacy Policy & Terms of Use. It is **off by default**. SToT works the same whether you turn it on or not.

## What is collected (only if you opt in)

For each transcription:

- application version;
- transcription model (for example, Whisper Base);
- detected language code;
- audio duration (rounded to the second);
- processing duration;
- result: success, failure or cancelled;
- sanitized technical error code (for example `video_too_long`);
- source type: profile, post or upload;
- time rounded to the hour, and a random event ID.

## What is never collected

Transcript contents, Instagram links, video or audio files, email addresses or email contents, passwords, cookies, access tokens, personal files, your name, and your user ID.

Events are stored as structured JSON and are **not linked to your account**.

## Why

To measure reliability and speed, find failures, and decide (through benchmarks) whether larger models really improve accuracy for the languages people use.

## Withdrawing

Turn it off at any time in **Settings → Privacy**. Collection stops immediately. Events already collected cannot be traced back to you, so they cannot be deleted individually. They are kept for **[owner to set, proposed 12 months]**.

## Not research, not AI training

Telemetry is separate from the optional research programme (see the *Research & Data Policy*).


This telemetry is not used to train AI models and contains no content that could be.
