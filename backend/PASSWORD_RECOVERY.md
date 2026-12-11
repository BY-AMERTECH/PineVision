# Temporary-password recovery

This feature uses the existing Flask/Firebase and vanilla JavaScript application.
It does not add public signup. Farm Manager account creation also uses the
existing temporary-password gate and branded email template.

## Configuration

Copy `.env.example` to `backend/.env` and fill in real SMTP settings, or set the
variables in the backend environment. Port 587 uses STARTTLS; set `SMTP_SSL=true`
and your provider's implicit TLS port when required. No additional Firebase web
API key is needed: password operations use the existing Firebase Admin SDK.
Without SMTP settings, recovery returns a clear unavailable error and does not
change anyone's password.

The mailer supplies a PineVision sender display name, UTC Date, unique Message-ID,
automatic-message header, explicit SMTP envelope and matching plain/HTML content.
It logs only submission outcome, message ID and safe error class/code, never
passwords or email bodies. SMTP acceptance is not proof of Inbox delivery.

For a Gmail sender, keep the authenticated Gmail and From address aligned. Google
controls authentication for `gmail.com`; Flask cannot configure its DNS or force
Inbox placement. Gmail may still classify an accepted message as spam. Inspect
the recipient's Spam warning and Show original authentication results before
attributing a cause. A recipient can mark a legitimate message Not spam and add
the sender to Contacts; this is a recipient-side setting, not an app-wide fix.
Existing Spam messages are not changed by updating the mailer.

Restart Flask after configuration. Open the app through `http://localhost:5000`.
The changed backend must also be running wherever the frontend's configured API
points; a frontend update alone cannot provide the recovery endpoints.

Publish the updated root `firestore.rules` through your normal rules workflow
before using recovery against live data. This change does not publish them.
The rules prevent clearing the password-change gate from the browser and restrict
access to business data while a temporary password is active.

## Behavior and data

- Registered Farm Managers and Field Operators can request a temporary password
  by email. Unknown, disabled and unsupported-role accounts get the same generic
  response. The limit is three requests per normalized email per rolling hour,
  tracked transactionally in the private `password_recovery_limits` collection.
- Forgot-password temporary passwords contain 16 characters, including all required groups, and
  expire after 20 minutes. Only a salted hash is retained in private
  `password_recovery` records; plaintext is used transiently for Auth and email.
- Recovery sends the email before replacing the current Auth password so an SMTP
  failure does not lock out a working account. Auth and SMTP cannot commit as one
  transaction: a later Auth failure can leave an emailed password unusable. The
  old password is retained when Auth was not changed. Delivery failures are
  logged on the backend while public responses remain generic to protect account
  existence. Requests can be retried within the rate limit. Private operation
  leases serialize requests and password changes.
- Temporary-password expiry is enforced by application login, backend access and
  Firestore rules. Firebase Email/Password itself has no per-password expiry.
- The dashboard modal cannot be dismissed; navigation and transactions remain
  blocked until replacement. New passwords require 10–128 characters with mixed
  case, a digit and a symbol, no spaces, and must differ from the temporary one.
- Existing `alerts` and `activity_logs` store the new events. `recipientIds` and
  `passwordRecoveryEvent` identify server-owned account notifications. Successful
  logins and password changes notify only the affected account. Staff password
  resets also notify the affected managed account. Profile edits are logged, not
  sent as bell notifications. See `ACCOUNT_NOTIFICATIONS.md` for ownership,
  scheduled reminders and the required rules deployment.
- Accounts created by a Farm Manager receive a branded welcome email with their
  username, manager-entered temporary password and 20-minute expiry. Both Field
  Operators and Farm Managers must use the same dashboard change modal at first
  login. Auth is initially disabled until the private gate and profile flags are
  committed. Plaintext passwords are never persisted in Firestore. Missing SMTP
  configuration blocks creation. If email delivery fails after creation, the UI
  explicitly warns that the account exists; enabled users can use Forgot Password.
  Profile edit and staff-reset permissions are unchanged; these routes now record
  the affected account's activity. Super Admin creation paths are unchanged and
  still conflict with the Farm Manager-only rule.

Existing permissive rules unrelated to the recovery gate are not a complete
authorization audit. Frontend-only flags are never the authoritative gate.

## Verification

Run `venv/Scripts/python.exe check_password_recovery.py` from `backend` for isolated
offline checks using in-memory data and mocked Auth/mail. These do not use real
credentials, send email, or write cloud documents.

For end-to-end verification, use designated test accounts and a real inbox:

1. Request a temporary password for a Field Operator; inspect the email and expiry.
   Check unknown-email messaging and the fourth request's rate-limit response.
2. Sign in with the emailed password. Confirm a static dashboard modal blocks
   sidebar navigation, Escape, backdrop clicks and transactions in every role tree.
3. Confirm only the affected user receives the login event without refreshing.
   Its creator can inspect the activity log; unrelated managers cannot.
4. Try weak, mismatched and unchanged passwords, then complete a valid change.
   Verify the modal closes, main features unlock, the temporary password stops
   working, only the affected account receives the event, and its creator can
   inspect the activity entry.
5. Request another temporary password and let it expire. Confirm login is rejected
   and the message directs the user to request a new one. Test two tabs and
   overlapping requests, plus SMTP/backend outage handling.

These manual steps affect real test accounts and live documents. Offline checks
cannot establish email delivery, deployed rule behavior or Firebase end-to-end
behavior. No live detection run is needed for this feature's verification.
