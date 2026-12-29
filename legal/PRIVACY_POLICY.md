# Privacy Policy

> **Self-hosted edition, template version 2026-12-09-draft.** SToT is software you run yourself. This text describes what the software does with data. The person who installs and runs an instance (the "operator") is responsible for that instance, for telling its users the truth about it and for following the privacy laws that apply to them. Review and adjust this text before you let other people use your instance.

Privacy contact for this instance: **the operator** (set it in your own copy of this file).

## 1. Summary

- SToT stores everything on the computer or server it runs on. The authors of the software never receive your data: there is no hosted service, no account with the authors and no telemetry that is sent to them.
- Videos and audio are deleted as soon as processing ends. Transcripts are kept for the retention period set by the operator (30 days by default) unless you delete them sooner.
- Nothing is used for research or AI training unless the operator switches the research program on **and** you separately agree to it.

## 2. Information the software handles

### 2.1 Account
An email address and a password hash (scrypt) for the local account, the dates on which terms were accepted, and session records. There is no password recovery by e-mail; the operator resets passwords with `tools/stot_admin.py`.

### 2.2 Content you submit
Instagram links, uploaded video files, the audio extracted from them, the transcripts and the analysis (hooks, language, performance and similar fields produced by the ILIE engine). Temporary media is removed after processing. Requested MP3 downloads are removed after 24 hours.

### 2.3 Optional: sign-in with Google
Only if the operator configured their own Google OAuth client. Then Google sees the sign-in and SToT receives your email address.

### 2.4 Optional: anonymous performance data
A switch in Settings. It is stored locally in the instance database and is not transmitted by the software.

### 2.5 Optional: research participation
Off unless the operator enables it. If enabled, records are written only for the categories you agreed to, are encrypted at rest and stay on the instance. You can withdraw at any time.

### 2.6 Optional: connecting an Instagram account
If the operator configured their own Meta developer app, you can connect your own Instagram professional account through Meta's official login. The access token is stored encrypted on the instance. Disconnecting deletes it. Meta's own terms and privacy policy apply to that connection.

## 3. Where data goes

- Instagram and Meta (graph.facebook.com, instagram.com, their content servers): the links and account names you ask SToT to fetch are requested from them.
- Hugging Face (huggingface.co): the speech model is downloaded once; no user data is sent.
- Google: only when Google sign-in is configured and used.
- Nobody else. In particular the software does not contact its authors or any analytics service.

## 4. Your choices

Delete a transcript or your whole account in the app. The operator can export or delete any data in the instance. If you are not the operator, ask the operator for access or deletion.

## 5. Security

Passwords are hashed with scrypt; sessions use random tokens stored hashed; admin pages are only served over HTTPS or on a private address; Meta and research data are encrypted at rest. Keep the host updated and read `SECURITY.md`.

## 6. Age
SToT is not meant for children under 13 (or the age required in your country).

## 7. Changes
This template is versioned. When it changes users are asked to accept it again.
