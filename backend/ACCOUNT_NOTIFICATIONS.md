# Account notifications and manager activity access

Only the affected account receives notifications for successful login (ordinary
or temporary-password login), password changes and an upcoming temporary-password
expiry. Failed login attempts and profile edits do not create bell notifications.
Profile edits remain in Activity Logs. No Super Admin login flow was added.

The bell badge counts unread items. Its menu has All, Unread and Read filters;
each item can be marked read/unread. Clicking an item opens a full-details modal
with its title, complete message, account, role, timestamp and read status, and
marks it read. `read` and `readAt` persist in the existing alert document. Older
notifications without `read` count as unread. Updates use authenticated
`POST /api/auth/notifications/<id>/read` with a boolean `read` body; only the
affected account may change those metadata fields, including during a required
password change. Read status is separate from the alert's existing `resolved`
state. No browser security-rule exception is required for these backend writes.

New managed accounts store `createdBy` from the verified Farm Manager token;
incoming request data cannot choose the creator. Farm Manager Audit Logs,
Activity, session history and the dashboard activity feed use
`GET /api/fm/activity-logs`, which verifies the caller and queries their own
account plus accounts whose `createdBy` matches. Limit is 1–200 entries;
`sessions=1` returns the complete
login/logout history for those accounts. Legacy accounts without an established
creator are excluded. Their ownership must be assigned from verified information;
this feature does not guess owners. Legacy ownership can be assigned only from
verified information or the user's explicit account selection.

Firestore rules independently enforce log ownership and prevent browser changes
to roles, creator, account status and recovery fields. Account creation/deletion
uses the existing backend routes. Existing broadcast password alerts remain in
history, but only their affected account (and existing Super Admin audit access)
can read them. The bell queries by `userId`, so old recipient arrays cannot make
another manager's events appear. Existing unrelated monitoring/scan behavior is
unchanged.

## Scheduled reminder

The backend starts a Socket.IO background scheduled task on its first HTTP
request. Every 60 seconds it checks active temporary passwords. An enabled
managed account that has successfully signed in receives one in-app reminder
within the last five minutes before expiry. Expired, changed, disabled or
never-used temporary passwords are skipped. Firestore transactions and a
generation-specific notification ID prevent duplicates across server workers.
Reissuing a temporary password creates a new generation eligible for a reminder.

The deployed backend must remain running, with Firebase access; a suspended or
stopped worker cannot send reminders. There is no browser timer or external cron
service dependency. If downtime covers the entire reminder window, the reminder
is skipped after expiry. Polling means delivery can occur up to a minute after
entering the five-minute window. No reminder email is sent.

## Verification and publishing

From `backend`, run `venv/Scripts/python.exe check_password_recovery.py` for
isolated in-memory checks. For rules, from the repository root run:

```
firebase emulators:exec --only firestore --project demo-pinevision-notifications --config firebase.notifications.conf "node scripts/check-notification-rules.cjs"
```

This requires Java and Firebase CLI and uses a demo project, not live data.
`firebase.notifications.conf` is a separate emulator-only config; the existing
`firebase.json` is unchanged. No extra composite indexes are needed for the new
queries. The activity endpoint reads history only for the manager's own accounts;
its query cost grows with their history, so large deployments may later need
server pagination and indexed chronological queries.

Publish the updated `firestore.rules` using the project's rules workflow before
deployment. Editing this file does not publish rules; backend checks alone do not
prevent direct browser reads under the old rules. The changes do not publish
rules, assign existing creators, or alter live activity history.

## Files in this update

| File | Change |
| --- | --- |
| `backend/app.py` | Personal login/password notifications, verified creator field, scoped activity endpoint, profile-edit activity and backend expiry-reminder task. |
| `frontend/js/auth.js` | Avoid duplicate managed-login logs and adapt scoped backend history for existing views. |
| `frontend/js/password-recovery.js` | Query the affected account's notifications, including legacy-event isolation and account-notification labels. |
| `frontend/pages/farm-manager/auditlogs.html` | Load scoped activity and session history. |
| `frontend/pages/farm-manager/activity.html` | Load scoped activity history. |
| `frontend/pages/farm-manager/dashboard.html` | Load scoped activity and personal recent notifications. |
| `frontend/pages/farm-manager/alerts.html` | Load personal account alerts. |
| `firestore.rules` | Enforce log ownership, personal recovery-alert access and protected account authority fields. |
| `backend/check_password_recovery.py` | Offline checks for personal events, ownership, reminder timing/deduplication, profile edits and staff resets. |
| `scripts/check-password-recovery-loader.cjs` | Check authenticated scoped-history loading and timestamp adaptation. |
| `scripts/check-notification-rules.cjs` (new) | Local emulator checks for log and notification access isolation. |
| `firebase.notifications.conf` (new) | Separate demo Firestore emulator configuration. |
| `backend/ACCOUNT_NOTIFICATIONS.md` (new) | Behavior, deployment requirements, limitations and changed-file list. |
| `backend/PASSWORD_RECOVERY.md` | Update recipient, activity and verification documentation. |
| `llm-context/knowledge.md` | Record the verified ownership and scheduling behavior. |
