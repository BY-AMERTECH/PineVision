"""
PineVision backend server.

Serves the frontend static files, /api/drone/* endpoints, and Firebase user management.
Run with:  python app.py
"""

import sys
# Force UTF-8 stdout/stderr so emoji in detection.py print() calls never raise
# UnicodeEncodeError on Windows terminals that default to cp1252.
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

import os
import hashlib
import re
import time
import uuid
import threading
from datetime import datetime, timezone
from flask import Flask, send_from_directory, abort, request, jsonify
from flask_cors import CORS
import firebase_admin
from firebase_admin import credentials, firestore, auth
import requests
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash, check_password_hash
from recovery_mail import mail_configured, send_temporary_password, strong_password, temporary_password

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))

from drone_conn.routes import drone_bp
from drone_conn.live_socket import init_live_socket, socketio, disconnect_live_user
from drone_conn.firebase_client import (
    set_block_archived, permanently_delete_archived_block,
)

# Absolute path to the frontend folder (one level up from backend/)
FRONTEND = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'frontend'))


def _verify_admin_token():
    """
    Verify the Firebase ID token and confirm the caller has the 'admin'
    (Super Admin) role in Firestore.
    """
    header = request.headers.get('Authorization', '')
    if not header.startswith('Bearer '):
        return None, (jsonify({'error': 'Missing or invalid Authorization header'}), 401)
    id_token = header.split('Bearer ', 1)[1].strip()
    try:
        decoded = auth.verify_id_token(id_token)
    except Exception:
        return None, (jsonify({'error': 'Invalid or expired token'}), 401)

    if not db:
        return None, (jsonify({'error': 'Firebase not initialized'}), 500)

    user_doc = db.collection('users').document(decoded['uid']).get()
    if not user_doc.exists or user_doc.to_dict().get('role') != 'admin':
        return None, (jsonify({'error': 'Super Admin access required'}), 403)

    return decoded, None


def _verify_farm_manager_token():
    """
    Verify the Firebase ID token and confirm the caller has the
    'farm_manager' role in Firestore (Super Admins are NOT granted access
    through this gate — each gate is exclusive to its role).
    Returns (decoded_token, None) on success or (None, error_response) on failure.
    """
    header = request.headers.get('Authorization', '')
    if not header.startswith('Bearer '):
        return None, (jsonify({'error': 'Missing or invalid Authorization header'}), 401)
    id_token = header.split('Bearer ', 1)[1].strip()
    try:
        decoded = auth.verify_id_token(id_token)
    except Exception:
        return None, (jsonify({'error': 'Invalid or expired token'}), 401)

    if not db:
        return None, (jsonify({'error': 'Firebase not initialized'}), 500)

    user_doc = db.collection('users').document(decoded['uid']).get()
    if not user_doc.exists or user_doc.to_dict().get('role') != 'farm_manager':
        return None, (jsonify({'error': 'Farm Manager access required'}), 403)

    return decoded, None


def _verify_client_token():
    """Verify the Firebase ID token and require the client role."""
    header = request.headers.get('Authorization', '')
    if not header.startswith('Bearer '):
        return None, (jsonify({'error': 'Missing or invalid Authorization header'}), 401)
    try:
        decoded = auth.verify_id_token(header.split('Bearer ', 1)[1].strip())
    except Exception:
        return None, (jsonify({'error': 'Invalid or expired token'}), 401)

    if not db:
        return None, (jsonify({'error': 'Firebase not initialized'}), 500)
    user_doc = db.collection('users').document(decoded['uid']).get()
    if not user_doc.exists or user_doc.to_dict().get('role') != 'client':
        return None, (jsonify({'error': 'Client access required'}), 403)
    return decoded, None


def _validate_alert_thresholds(value):
    """Validate and normalize all three account alert threshold pairs."""
    if not isinstance(value, dict) or set(value) != {'bearing', 'nonbearing', 'discolored'}:
        return None

    normalized = {}
    for metric, bearing_rate in (
        ('bearing', True), ('nonbearing', False), ('discolored', False)
    ):
        pair = value.get(metric)
        if not isinstance(pair, dict) or set(pair) != {'watch', 'critical'}:
            return None
        watch = pair.get('watch')
        critical = pair.get('critical')
        if (isinstance(watch, bool) or not isinstance(watch, (int, float)) or
                isinstance(critical, bool) or not isinstance(critical, (int, float))):
            return None
        if not (0 <= watch <= 100 and 0 <= critical <= 100):
            return None
        if (bearing_rate and critical >= watch) or (not bearing_rate and critical <= watch):
            return None
        normalized[metric] = {'watch': watch, 'critical': critical}
    return normalized


def _verify_history_viewer_token():
    """Allow only authenticated Super Admins and Farm Managers to read shared history."""
    decoded, error = _verify_admin_token()
    if not error:
        return decoded, None
    if error[1] != 403:
        return None, error
    return _verify_farm_manager_token()
PAGES = os.path.join(FRONTEND, 'pages')

app = Flask(__name__, static_folder=None)
CORS(app)
init_live_socket(app, lambda uid: _recovery_can_transact(uid))

# Register drone blueprint
app.register_blueprint(drone_bp)

# ═══════════════════════════════════════════════════════════════════════
# FIREBASE INITIALIZATION
# ═══════════════════════════════════════════════════════════════════════

try:
    cred = credentials.Certificate('serviceAccountKey.json')
    firebase_admin.initialize_app(cred)
    db = firestore.client()
    print("✅ Firebase connected successfully!")
except Exception as e:
    print(f"❌ Firebase initialization error: {e}")
    db = None

# ═══════════════════════════════════════════════════════════════════════
# FIREBASE API ROUTES - User Management
# ═══════════════════════════════════════════════════════════════════════

class RecoveryError(Exception):
    def __init__(self, message, status=400, code='password-recovery-error'):
        super().__init__(message)
        self.status, self.code = status, code


@app.errorhandler(RecoveryError)
def recovery_error(error):
    return jsonify({'error': str(error), 'code': error.code}), error.status


def _recovery_identity():
    header = request.headers.get('Authorization', '')
    if not header.startswith('Bearer '):
        raise RecoveryError('Please sign in again.', 401)
    if db is None:
        raise RecoveryError('Password recovery is temporarily unavailable.', 503)
    try:
        decoded = auth.verify_id_token(header[7:].strip(), check_revoked=True)
    except Exception:
        raise RecoveryError('Your session has expired. Please sign in again.', 401)
    snapshot = db.collection('users').document(decoded['uid']).get()
    profile = snapshot.to_dict() if snapshot.exists else None
    if not profile or profile.get('status') == 'disabled':
        raise RecoveryError('Account access is unavailable.', 403)
    return decoded, {**profile, 'uid': decoded['uid']}


def _recovery_state(uid):
    snapshot = db.collection('password_recovery').document(uid).get()
    return snapshot.to_dict() or {} if snapshot.exists else {}


def _recovery_can_transact(uid):
    if db is None:
        return False
    try:
        state = _recovery_state(uid)
        return not state.get('mustChangePassword') and state.get('operationUntil', 0) <= time.time()
    except Exception:
        return False


def _check_recovery_state(state, decoded=None):
    if state.get('operationUntil', 0) > time.time():
        raise RecoveryError('A password update is in progress. Please try again shortly.', 409)
    if not state.get('mustChangePassword'):
        return
    if state.get('expiresAt', 0) <= time.time():
        raise RecoveryError('Your temporary password has expired. Request a new one using Forgot Password.',
                            403, 'temporary-password-expired')
    if decoded and decoded.get('auth_time', 0) <= state.get('issuedAt', 0):
        raise RecoveryError('Sign in again using the temporary password from your email.', 401)


def _password_activity(batch, profile, action, details, actor_id=None):
    # Same collection and field names as auth.logActivity and the existing viewers.
    batch.set(db.collection('activity_logs').document(), {
        'userId': profile['uid'], 'user': profile.get('username', ''),
        'email': profile.get('email', ''), 'role': profile.get('role', ''),
        'action': action, 'details': details, 'status': 'success',
        'timestamp': firestore.SERVER_TIMESTAMP,
        **({'actorId': actor_id} if actor_id else {}),
    })


def _password_notification(batch, profile, action, notification_id=None):
    title = {
        'login': 'Successful sign-in',
        'temporary_password_login': 'Temporary password used to sign in',
        'password_changed': 'Password changed successfully',
        'temporary_password_expiring': 'Your temporary password expires soon',
    }[action]
    name = profile.get('fullName') or profile.get('username') or 'User'
    details = ('Your temporary password expires within five minutes. Change it now to continue using PineVision.'
               if action == 'temporary_password_expiring' else name + ': ' + title.lower() + '.')
    batch.set(db.collection('alerts').document(notification_id), {
        'severity': 'info', 'type': 'Password Recovery', 'title': title,
        'user': profile.get('username', ''), 'userId': profile['uid'],
        'role': profile.get('role', ''), 'details': details,
        'timestamp': firestore.SERVER_TIMESTAMP, 'resolved': False,
        'passwordRecoveryEvent': True, 'recipientIds': [profile['uid']], 'action': action,
        'read': False,
    })


def _record_staff_password_change(user_id):
    """Notify the affected managed account after a staff password reset succeeds."""
    try:
        snapshot = db.collection('users').document(user_id).get()
        profile = snapshot.to_dict() or {}
        if profile.get('role') not in ('client', 'farm_manager'):
            return
        batch = db.batch()
        profile = {**profile, 'uid': user_id}
        _password_activity(batch, profile, 'password_changed', 'Password changed by authorized account staff')
        _password_notification(batch, profile, 'password_changed')
        batch.commit()
    except Exception:
        print('❌ Password was changed, but its activity notification could not be recorded')


def run_password_expiry_reminders(now=None):
    """One scheduled pass. Transactions deduplicate reminders across worker processes."""
    now = time.time() if now is None else now
    for snapshot in db.collection('password_recovery').where('mustChangePassword', '==', True).stream():
        candidate = snapshot.to_dict() or {}
        if not (0 < candidate.get('expiresAt', 0) - now <= 300):
            continue
        ref = db.collection('password_recovery').document(snapshot.id)

        @firestore.transactional
        def remind(transaction):
            state = ref.get(transaction=transaction).to_dict() or {}
            profile_snapshot = db.collection('users').document(snapshot.id).get(transaction=transaction)
            profile = profile_snapshot.to_dict() or {}
            generation = state.get('issuedAt')
            if (not state.get('mustChangePassword') or not (0 < state.get('expiresAt', 0) - now <= 300)
                    or not state.get('lastLoginAuthTime') or state.get('operationUntil', 0) > now
                    or state.get('expiryReminderSentFor') == generation
                    or not profile_snapshot.exists or profile.get('status') == 'disabled'
                    or profile.get('role') not in ('client', 'farm_manager')):
                return
            _password_notification(transaction, {**profile, 'uid': snapshot.id}, 'temporary_password_expiring',
                                   'temporary-expiry-' + snapshot.id + '-' + str(generation))
            transaction.update(ref, {'expiryReminderSentFor': generation})

        remind(db.transaction())


_reminder_worker = None
_reminder_worker_lock = threading.Lock()
_reminders_available = db is not None


def _start_password_reminders():
    global _reminder_worker
    if not _reminders_available or _reminder_worker is not None:
        return
    with _reminder_worker_lock:
        if _reminder_worker is not None:
            return

        def scheduled_reminders():
            while True:
                try:
                    run_password_expiry_reminders()
                except Exception:
                    print('❌ Password-expiry reminder check failed; retrying next minute')
                socketio.sleep(60)

        _reminder_worker = socketio.start_background_task(scheduled_reminders)


def _recovery_rate_limit(email):
    """Persistent, atomic limit: at most three requests per email per hour."""
    key = hashlib.sha256(email.encode('utf-8')).hexdigest()
    ref = db.collection('password_recovery_limits').document(key)

    @firestore.transactional
    def reserve(transaction):
        snapshot = ref.get(transaction=transaction)
        previous = snapshot.to_dict() or {} if snapshot.exists else {}
        now = time.time()
        attempts = [stamp for stamp in previous.get('attempts', []) if stamp > now - 3600]
        if len(attempts) >= 3:
            return False
        transaction.set(ref, {'attempts': attempts + [now]})
        return True

    return reserve(db.transaction())


def _claim_password_operation(uid, pending=None):
    """Serialize issue/change operations across workers with a short-lived lease."""
    ref = db.collection('password_recovery').document(uid)
    operation = uuid.uuid4().hex

    @firestore.transactional
    def claim(transaction):
        snapshot = ref.get(transaction=transaction)
        previous = snapshot.to_dict() or {} if snapshot.exists else {}
        if previous.get('operationUntil', 0) > time.time():
            raise RecoveryError('A password update is already in progress. Try again shortly.', 409)
        if pending is None:
            _check_recovery_state(previous)
            if not previous.get('mustChangePassword'):
                raise RecoveryError('No temporary password change is required.', 409)
        transaction.set(ref, {**previous, **(pending or {}),
                              'operationId': operation, 'operationUntil': time.time() + 90})
        return previous

    return operation, claim(db.transaction())


def _release_password_operation(uid, operation, previous=None):
    ref = db.collection('password_recovery').document(uid)

    @firestore.transactional
    def release(transaction):
        snapshot = ref.get(transaction=transaction)
        state = snapshot.to_dict() or {} if snapshot.exists else {}
        if state.get('operationId') != operation:
            return
        restored = previous if previous is not None else state
        transaction.set(ref, {key: value for key, value in restored.items()
                              if key not in ('operationId', 'operationUntil')})

    release(db.transaction())


@app.before_request
def restrict_temporary_password_transactions():
    _start_password_reminders()
    # Account recovery itself remains accessible while normal transactions are blocked.
    if (request.method == 'OPTIONS' or not request.path.startswith('/api/')
            or request.path == '/api/test' or request.path.startswith('/api/auth/')):
        return
    decoded, _ = _recovery_identity()
    state = _recovery_state(decoded['uid'])
    if state.get('mustChangePassword') or state.get('operationUntil', 0) > time.time():
        raise RecoveryError('Change your temporary password before using other features.',
                            403, 'password-change-required')


@app.route('/api/auth/password-recovery/session', methods=['GET', 'POST'])
def password_recovery_session():
    decoded, profile = _recovery_identity()
    state = _recovery_state(profile['uid'])
    _check_recovery_state(state, decoded)
    if request.method == 'POST' and profile.get('role') in ('client', 'farm_manager'):
        ref = db.collection('password_recovery').document(profile['uid'])

        @firestore.transactional
        def record_login(transaction):
            snapshot = ref.get(transaction=transaction)
            current = snapshot.to_dict() or {}
            _check_recovery_state(current, decoded)
            if current.get('lastLoginAuthTime') != decoded['auth_time']:
                transaction.set(ref, {**current, 'lastLoginAuthTime': decoded['auth_time']})
                transaction.update(db.collection('users').document(profile['uid']), {'lastLogin': firestore.SERVER_TIMESTAMP})
                action = 'temporary_password_login' if current.get('mustChangePassword') else 'login'
                _password_activity(transaction, profile, action, 'Signed in successfully')
                _password_notification(transaction, profile, action)

        record_login(db.transaction())
    return jsonify({'mustChangePassword': bool(state.get('mustChangePassword')),
                    'expiresAt': state.get('expiresAt') if state.get('mustChangePassword') else None})


@app.route('/api/auth/notifications/<notification_id>/read', methods=['POST'])
def update_notification_read_state(notification_id):
    """Only the affected signed-in account may change notification read metadata."""
    decoded, _ = _recovery_identity()
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {'read'} or not isinstance(data['read'], bool):
        raise RecoveryError('Choose a valid notification read state.')
    ref = db.collection('alerts').document(notification_id)

    @firestore.transactional
    def mark(transaction):
        snapshot = ref.get(transaction=transaction)
        if not snapshot.exists:
            raise RecoveryError('Notification not found.', 404)
        notification = snapshot.to_dict() or {}
        if notification.get('userId') != decoded['uid'] or notification.get('passwordRecoveryEvent') is not True:
            raise RecoveryError('You cannot update this notification.', 403)
        transaction.update(ref, {'read': data['read'],
                                  'readAt': firestore.SERVER_TIMESTAMP if data['read'] else firestore.DELETE_FIELD})

    mark(db.transaction())
    return jsonify({'read': data['read']})


@app.route('/api/auth/change-temporary-password', methods=['POST'])
def change_temporary_password():
    decoded, profile = _recovery_identity()
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not strong_password(data.get('newPassword')):
        raise RecoveryError('Use 10–128 characters with uppercase, lowercase, a number and a symbol; no spaces.')
    password = data['newPassword']
    if password != data.get('confirmPassword'):
        raise RecoveryError('Passwords do not match.')
    state = _recovery_state(profile['uid'])
    _check_recovery_state(state, decoded)
    if not state.get('mustChangePassword'):
        raise RecoveryError('No temporary password change is required.', 409)
    if check_password_hash(state.get('temporaryPasswordHash', ''), password):
        raise RecoveryError('Choose a password different from the temporary password.')
    operation, previous = _claim_password_operation(profile['uid'])
    changed = False
    try:
        # Recheck the generation under the lease; a concurrent reissue invalidates this login.
        _check_recovery_state(previous, decoded)
        auth.update_user(profile['uid'], password=password)
        changed = True
        batch = db.batch()
        batch.set(db.collection('password_recovery').document(profile['uid']), {'mustChangePassword': False})
        batch.update(db.collection('users').document(profile['uid']), {
            'mustChangePassword': False, 'temporaryPasswordExpiresAt': firestore.DELETE_FIELD,
        })
        _password_activity(batch, profile, 'password_changed', 'Temporary password replaced successfully')
        _password_notification(batch, profile, 'password_changed')
        batch.commit()
    except Exception:
        # If Auth changed but the batch failed, retain the gate and metadata for recovery.
        _release_password_operation(profile['uid'], operation, None if changed else previous)
        print('❌ Temporary password change could not be completed')
        raise RecoveryError('Could not finish the password change. Request a new temporary password if needed.', 503)
    return jsonify({'message': 'Password changed successfully.'})

@app.route('/api/test', methods=['GET'])
def api_test():
    """Test endpoint to verify backend and Firebase connection"""
    return jsonify({
        'message': 'Backend is working!', 
        'status': 'success',
        'firebase': 'connected' if db else 'disconnected'
    }), 200


@app.route('/api/client/blocks/<block_id>/archive', methods=['POST'])
def archive_client_block(block_id):
    decoded, error = _verify_client_token()
    if error:
        return error
    try:
        set_block_archived(block_id, decoded['uid'], True)
        return jsonify({'success': True}), 200
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 409
    except Exception as exc:
        print(f"❌ Failed to archive block: {exc}")
        return jsonify({'error': 'Failed to archive block'}), 500


@app.route('/api/client/blocks/<block_id>/restore', methods=['POST'])
def restore_client_block(block_id):
    decoded, error = _verify_client_token()
    if error:
        return error
    try:
        set_block_archived(block_id, decoded['uid'], False)
        return jsonify({'success': True}), 200
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 409
    except Exception as exc:
        print(f"❌ Failed to restore block: {exc}")
        return jsonify({'error': 'Failed to restore block'}), 500


@app.route('/api/client/blocks/<block_id>/permanent', methods=['DELETE'])
def permanently_delete_client_block(block_id):
    decoded, error = _verify_client_token()
    if error:
        return error
    try:
        permanently_delete_archived_block(block_id, decoded['uid'])
        return jsonify({'success': True}), 200
    except LookupError as exc:
        return jsonify({'error': str(exc)}), 404
    except ValueError as exc:
        return jsonify({'error': str(exc)}), 409
    except Exception as exc:
        print(f"❌ Failed to permanently delete block: {exc}")
        return jsonify({'error': 'Permanent deletion was incomplete. Retry from Archive.'}), 500


@app.route('/api/client/alert-thresholds', methods=['GET', 'PUT'])
def client_alert_thresholds():
    """Read or update the authenticated client's own alert thresholds."""
    decoded, err = _verify_client_token()
    if err:
        return err

    settings_ref = db.collection('user_settings').document(decoded['uid'])
    try:
        if request.method == 'GET':
            settings_doc = settings_ref.get()
            saved = (settings_doc.to_dict() or {}).get('alertThresholds') if settings_doc.exists else None
            thresholds = _validate_alert_thresholds(saved) if saved else None
            return jsonify({'alertThresholds': thresholds or {
                'bearing': {'watch': 75, 'critical': 60},
                'nonbearing': {'watch': 30, 'critical': 50},
                'discolored': {'watch': 15, 'critical': 25},
            }}), 200

        data = request.get_json(silent=True) or {}
        thresholds = _validate_alert_thresholds(data.get('alertThresholds'))
        if thresholds is None:
            return jsonify({'error': 'Thresholds must include valid bearing, non-bearing, and non-viable watch/critical values'}), 400
        settings_ref.set({'alertThresholds': thresholds}, merge=True)
        return jsonify({'alertThresholds': thresholds}), 200
    except Exception as exc:
        print(f"❌ Failed to process alert thresholds for {decoded['uid']}: {exc}")
        return jsonify({'error': 'Could not load or save alert thresholds'}), 500


@app.route('/api/auth/password-reset', methods=['POST'])
def request_password_reset():
    """Issue an expiring temporary password for an existing Manager/Field Operator."""
    data = request.get_json(silent=True)
    email = data.get('email', '') if isinstance(data, dict) else ''
    if not isinstance(email, str) or len(email) > 254 or not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email.strip()):
        raise RecoveryError('Enter a valid registered email address.')
    email = email.strip().lower()
    if db is None or not mail_configured():
        raise RecoveryError('Temporary-password email is not configured. Contact your Farm Manager.', 503)
    if not _recovery_rate_limit(email):
        raise RecoveryError('Too many requests for this email. Try again in one hour.', 429)
    message = 'If this email is registered, a temporary password has been sent. Check your inbox and spam folder.'
    try:
        record = auth.get_user_by_email(email)
    except auth.UserNotFoundError:
        return jsonify({'message': message})
    snapshot = db.collection('users').document(record.uid).get()
    profile = snapshot.to_dict() if snapshot.exists else {}
    if (record.disabled or profile.get('status') == 'disabled'
            or profile.get('role') not in ('farm_manager', 'client')):
        return jsonify({'message': message})
    profile = {**profile, 'uid': record.uid}
    password = temporary_password()
    issued_at = int(time.time())
    expires_at = issued_at + 20 * 60
    pending = {'mustChangePassword': True, 'issuedAt': issued_at, 'expiresAt': expires_at,
               'temporaryPasswordHash': generate_password_hash(password)}
    try:
        operation, previous = _claim_password_operation(record.uid, pending)
    except RecoveryError:
        # An in-progress request must not reveal that the email belongs to an account.
        return jsonify({'message': message})
    changed = False
    try:
        batch = db.batch()
        _password_activity(batch, profile, 'forgot_password_request', 'Requested a temporary password')
        batch.commit()
        # Deliver before invalidating a working password. A failed send restores the old state.
        send_temporary_password(record.email, profile.get('fullName'), password,
                                datetime.fromtimestamp(expires_at, timezone.utc))
        auth.update_user(record.uid, password=password)
        changed = True
        disconnect_live_user(record.uid)
        batch = db.batch()
        batch.set(db.collection('password_recovery').document(record.uid), pending)
        batch.update(db.collection('users').document(record.uid), {
            'mustChangePassword': True,
            'temporaryPasswordExpiresAt': datetime.fromtimestamp(expires_at, timezone.utc),
        })
        _password_activity(batch, profile, 'temporary_password_issued', 'Issued temporary password valid for 20 minutes')
        batch.commit()
    except Exception:
        _release_password_operation(record.uid, operation, None if changed else previous)
        print('❌ Temporary password issuance or delivery failed')
        # Preserve the same public response for unknown accounts and delivery failures.
        return jsonify({'message': message})
    return jsonify({'message': message})


@app.route('/api/users', methods=['GET'])
def get_users():
    """Get users from Firestore with cursor-based pagination."""
    _, err = _verify_admin_token()
    if err:
        return err

    try:
        page_size = min(int(request.args.get('limit', 50)), 200)
        start_after = request.args.get('startAfter')

        query = db.collection('users').limit(page_size)
        if start_after:
            start_doc = db.collection('users').document(start_after).get()
            if start_doc.exists:
                query = query.start_after(start_doc)

        users = []
        for doc in query.stream():
            user_data = doc.to_dict()
            user_data['id'] = doc.id
            users.append(user_data)

        return jsonify(users), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/users', methods=['POST'])
def create_user():
    """Create new user in Firebase Authentication and Firestore"""
    _, err = _verify_admin_token()
    if err:
        return err

    try:
        data = request.json
        
        # Create user in Firebase Authentication
        user = auth.create_user(
            email=data['email'],
            password=data['password'],
            display_name=data['fullName']
        )
        
        # Save to Firestore
        user_data = {
            'uid': user.uid,
            'fullName': data['fullName'],
            'username': data['username'],
            'email': data['email'],
            'role': data.get('role', 'client'),
            'status': data.get('status', 'active'),
            'permissions': data.get('permissions', []),
            'createdAt': firestore.SERVER_TIMESTAMP,
            'lastLogin': None
        }
        
        db.collection('users').document(user.uid).set(user_data)
        
        return jsonify({
            'message': 'User created successfully',
            'userId': user.uid
        }), 201
        
    except auth.EmailAlreadyExistsError:
        return jsonify({'error': 'Email already exists'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/users/<user_id>', methods=['PUT'])
def update_user(user_id):
    """Update existing user"""
    _, err = _verify_admin_token()
    if err:
        return err

    try:
        data = request.json
        
        # Update Firebase Auth
        auth.update_user(
            user_id,
            email=data.get('email'),
            display_name=data.get('fullName'),
            disabled=(data.get('status') == 'disabled')
        )
        
        # Update Firestore
        db.collection('users').document(user_id).update({
            'fullName': data['fullName'],
            'username': data['username'],
            'email': data['email'],
            'role': data['role'],
            'status': data['status'],
            'permissions': data.get('permissions', []),
            'updatedAt': firestore.SERVER_TIMESTAMP
        })
        
        return jsonify({'message': 'User updated successfully'}), 200
        
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/users/<user_id>', methods=['DELETE'])
def delete_user(user_id):
    """Delete a user from Firebase Authentication and Firestore."""
    _, err = _verify_admin_token()
    if err:
        return err

    try:
        try:
            auth.delete_user(user_id)
        except auth.UserNotFoundError:
            pass

        db.collection('users').document(user_id).delete()
        return jsonify({'message': 'User deleted successfully'}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/users/<user_id>/reset-password', methods=['POST'])
def reset_password(user_id):
    """Reset user password"""
    _, err = _verify_admin_token()
    if err:
        return err

    try:
        data = request.json
        auth.update_user(user_id, password=data['newPassword'])
        _record_staff_password_change(user_id)
        return jsonify({'message': 'Password reset successfully'}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/users/<user_id>/toggle-status', methods=['POST'])
def toggle_status(user_id):
    """Enable/Disable user account"""
    _, err = _verify_admin_token()
    if err:
        return err

    try:
        # Get current status from Firestore
        user_doc = db.collection('users').document(user_id).get()
        current_status = user_doc.to_dict().get('status', 'active')
        
        # Toggle status
        new_status = 'disabled' if current_status == 'active' else 'active'
        
        # Update Firebase Auth
        auth.update_user(user_id, disabled=(new_status == 'disabled'))
        
        # Update Firestore
        db.collection('users').document(user_id).update({
            'status': new_status,
            'updatedAt': firestore.SERVER_TIMESTAMP
        })
        
        return jsonify({
            'message': f'User {new_status}',
            'status': new_status
        }), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 400


# ═══════════════════════════════════════════════════════════════════════
# STAFF HISTORY AND FARM MANAGER API ROUTES
# Shared block history is restricted to Super Admins and Farm Managers.
# The /api/fm/* endpoints are Farm Manager-only and filter out Super Admins.
# ═══════════════════════════════════════════════════════════════════════

@app.route('/api/history/crop-cycles', methods=['GET'])
def get_crop_cycle_history():
    """Return cycle records for a block to authorized staff history views."""
    _, err = _verify_history_viewer_token()
    if err:
        return err

    block_id = (request.args.get('block_id') or '').strip()
    if not block_id or len(block_id) > 128:
        return jsonify({'error': 'A valid block_id is required'}), 400

    try:
        block_doc = db.collection('blocks').document(block_id).get()
        if not block_doc.exists:
            return jsonify({'error': 'Block not found'}), 404
        cycles = []
        # The blockId association is the authoritative link. Older cycle
        # records may not have a userId, so filtering by the current block
        # owner's userId would silently hide valid history.
        query = db.collection('cropCycles').where('blockId', '==', block_id)
        for cycle_doc in query.stream():
            data = cycle_doc.to_dict() or {}

            def timestamp_ms(value):
                if value is None:
                    return None
                if hasattr(value, 'timestamp'):
                    return int(value.timestamp() * 1000)
                if isinstance(value, (int, float)):
                    return int(value)
                return None

            def json_value(value):
                if value is None or isinstance(value, (str, int, float, bool)):
                    return value
                if hasattr(value, 'isoformat'):
                    return value.isoformat()
                return str(value)

            cycles.append({
                'id': cycle_doc.id,
                'status': json_value(data.get('status')),
                'planted': json_value(data.get('planted')),
                'forcingDate': json_value(data.get('forcingDate')),
                'startDate': json_value(data.get('startDate')),
                'daf': json_value(data.get('daf')),
                'legacy': bool(data.get('legacy', False)),
                'createdAtMs': timestamp_ms(data.get('createdAt')),
                'startedAtMs': timestamp_ms(data.get('startedAt')),
                'completedAtMs': timestamp_ms(data.get('completedAt')),
            })
        return jsonify({'cycles': cycles}), 200
    except Exception as exc:
        app.logger.exception("Failed to load crop cycle history for %s", block_id)
        return jsonify({'error': f'Could not load crop cycle history: {type(exc).__name__}: {exc}'}), 500

@app.route('/api/fm/users', methods=['GET'])
def fm_get_users():
    """Farm Manager: list users — excludes all Super Admin (admin) accounts."""
    _, err = _verify_farm_manager_token()
    if err:
        return err

    try:
        page_size = min(int(request.args.get('limit', 50)), 200)
        start_after = request.args.get('startAfter')

        query = db.collection('users').limit(page_size + 50)  # over-fetch to allow filtering
        if start_after:
            start_doc = db.collection('users').document(start_after).get()
            if start_doc.exists:
                query = query.start_after(start_doc)

        users = []
        for doc in query.stream():
            user_data = doc.to_dict()
            if user_data.get('role') == 'admin':
                continue  # Never expose Super Admin accounts to Farm Managers
            user_data['id'] = doc.id
            users.append(user_data)
            if len(users) >= page_size:
                break

        return jsonify(users), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/fm/activity-logs', methods=['GET'])
def fm_activity_logs():
    """Return the manager's own activity and activity of their created accounts."""
    caller, error = _verify_farm_manager_token()
    if error:
        return error
    try:
        limit = max(1, min(int(request.args.get('limit', '100')), 200))
    except ValueError:
        return jsonify({'error': 'Invalid activity limit'}), 400
    sessions = request.args.get('sessions') == '1'
    logs = []
    account_ids = {caller['uid']}
    for account in db.collection('users').where('createdBy', '==', caller['uid']).stream():
        # Legacy accounts without verified ownership are deliberately excluded.
        account_ids.add(account.id)
    for user_id in sorted(account_ids):
        for entry in db.collection('activity_logs').where('userId', '==', user_id).stream():
            data = entry.to_dict() or {}
            if sessions and data.get('action') not in ('login', 'logout', 'temporary_password_login'):
                continue
            stamp = data.get('timestamp')
            sort_time = stamp.timestamp() if hasattr(stamp, 'timestamp') else 0
            data['timestamp'] = stamp.isoformat() if hasattr(stamp, 'isoformat') else None
            if sessions and data.get('action') == 'temporary_password_login':
                data['action'] = 'login'
            logs.append((sort_time, {'id': entry.id, **data}))
    logs.sort(key=lambda row: row[0], reverse=True)
    return jsonify({'logs': [row[1] for row in (logs if sessions else logs[:limit])]})


@app.route('/api/fm/users', methods=['POST'])
def fm_create_user():
    """Create a managed account with an emailed, expiring first-login password."""
    creator, err = _verify_farm_manager_token()
    if err:
        return err

    if not mail_configured():
        return jsonify({'error': 'Account email is not configured. Contact your Farm Manager.'}), 503

    user = None
    initialized = False
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or any(not isinstance(data.get(field), str) or not data[field].strip()
                                             for field in ('email', 'password', 'fullName', 'username')):
            return jsonify({'error': 'Full name, username, email and temporary password are required'}), 400
        role = data.get('role', 'client')
        if role not in ('client', 'farm_manager'):
            return jsonify({'error': 'Farm Managers can create only Field Operator or Farm Manager accounts'}), 403

        issued_at = int(time.time())
        expires_at = issued_at + 20 * 60
        expiry = datetime.fromtimestamp(expires_at, timezone.utc)
        password_hash = generate_password_hash(data['password'])

        user = auth.create_user(
            email=data['email'],
            password=data['password'],
            display_name=data['fullName'],
            # Do not allow first login until the mandatory-change gate is persisted.
            disabled=True
        )

        user_data = {
            'uid': user.uid,
            'fullName': data['fullName'],
            'username': data['username'],
            'email': data['email'],
            'role': role,
            'status': data.get('status', 'active'),
            'permissions': data.get('permissions', []),
            'createdAt': firestore.SERVER_TIMESTAMP,
            'lastLogin': None,
            'mustChangePassword': True,
            'temporaryPasswordExpiresAt': expiry,
            'createdBy': creator['uid'],
        }

        batch = db.batch()
        batch.set(db.collection('users').document(user.uid), user_data)
        batch.set(db.collection('password_recovery').document(user.uid), {
            'mustChangePassword': True, 'issuedAt': issued_at, 'expiresAt': expires_at,
            'temporaryPasswordHash': password_hash,
        })
        _password_activity(batch, user_data, 'temporary_password_issued',
                           'Issued account-creation temporary password valid for 20 minutes')
        batch.commit()
        initialized = True
        auth.update_user(user.uid, disabled=user_data['status'] == 'disabled')

        try:
            send_temporary_password(data['email'], data['fullName'], data['password'], expiry,
                                    username=data['username'], role=role)
        except Exception:
            print('❌ Account created but welcome email delivery failed')
            return jsonify({'message': 'Account created, but the welcome email could not be sent. '
                            'The user can request a new temporary password using Forgot Password.',
                            'userId': user.uid, 'emailSent': False}), 201
        return jsonify({'message': 'Account created and welcome email sent. The user must change their temporary password at first login.',
                        'userId': user.uid, 'emailSent': True}), 201

    except auth.EmailAlreadyExistsError:
        return jsonify({'error': 'Email already exists'}), 400
    except Exception:
        if user is not None:
            if initialized:
                print('❌ Account created but activation could not finish')
                return jsonify({'message': 'Account created, but activation could not finish and no welcome email was sent. '
                                'Refresh Accounts and enable the account before using Forgot Password.',
                                'userId': user.uid, 'emailSent': False}), 201
            try:
                auth.delete_user(user.uid)
            except Exception:
                print('❌ Incomplete new account remains disabled; cleanup required')
        print('❌ Could not create account with temporary-password setup')
        return jsonify({'error': 'Could not create the account. Check the account details and try again.'}), 503


@app.route('/api/fm/users/<user_id>', methods=['PUT'])
def fm_update_user(user_id):
    """Farm Managers may update their own profile, not another manager's."""
    caller, err = _verify_farm_manager_token()
    if err:
        return err

    try:
        target = db.collection('users').document(user_id).get()
        if not target.exists:
            return jsonify({'error': 'User not found'}), 404
        if target.to_dict().get('role') == 'admin':
            return jsonify({'error': 'Farm Managers cannot modify Super Admin accounts'}), 403
        if target.to_dict().get('role') == 'farm_manager' and user_id != caller['uid']:
            return jsonify({'error': 'Farm Managers cannot modify another Farm Manager account'}), 403

        data = request.get_json(silent=True) or {}
        if data.get('role') == 'admin':
            return jsonify({'error': 'Farm Managers cannot assign the Super Admin role'}), 403
        if user_id == caller['uid'] and data.get('status') == 'disabled':
            return jsonify({'error': 'You cannot disable your own account'}), 403

        auth.update_user(
            user_id,
            email=data.get('email'),
            display_name=data.get('fullName'),
            disabled=(data.get('status') == 'disabled')
        )

        db.collection('users').document(user_id).update({
            'fullName': data['fullName'],
            'username': data['username'],
            'email': data['email'],
            'role': data['role'],
            'status': data['status'],
            'permissions': data.get('permissions', []),
            'updatedAt': firestore.SERVER_TIMESTAMP
        })

        try:
            batch = db.batch()
            _password_activity(batch, {**target.to_dict(), **data, 'uid': user_id}, 'update_user',
                               'Profile edited by a Farm Manager', actor_id=caller['uid'])
            batch.commit()
        except Exception:
            print('❌ Profile updated, but its activity entry could not be recorded')

        return jsonify({'message': 'User updated successfully'}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/fm/users/<user_id>', methods=['DELETE'])
def fm_delete_user(user_id):
    """Farm Manager: delete a user — cannot delete Super Admin accounts."""
    _, err = _verify_farm_manager_token()
    if err:
        return err

    try:
        target = db.collection('users').document(user_id).get()
        if not target.exists:
            return jsonify({'error': 'User not found'}), 404
        if target.to_dict().get('role') == 'admin':
            return jsonify({'error': 'Farm Managers cannot delete Super Admin accounts'}), 403
        if target.to_dict().get('role') == 'farm_manager':
            return jsonify({'error': 'Farm Managers cannot delete Farm Manager accounts'}), 403

        try:
            auth.delete_user(user_id)
        except auth.UserNotFoundError:
            pass

        db.collection('users').document(user_id).delete()
        return jsonify({'message': 'User deleted successfully'}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/fm/users/<user_id>/reset-password', methods=['POST'])
def fm_reset_password(user_id):
    """Farm Managers may reset their own password, not another manager's."""
    caller, err = _verify_farm_manager_token()
    if err:
        return err

    try:
        target = db.collection('users').document(user_id).get()
        if not target.exists:
            return jsonify({'error': 'User not found'}), 404
        if target.to_dict().get('role') == 'admin':
            return jsonify({'error': 'Farm Managers cannot reset Super Admin passwords'}), 403
        if target.to_dict().get('role') == 'farm_manager' and user_id != caller['uid']:
            return jsonify({'error': 'Farm Managers cannot reset another Farm Manager password'}), 403

        data = request.json
        auth.update_user(user_id, password=data['newPassword'])
        _record_staff_password_change(user_id)
        return jsonify({'message': 'Password reset successfully'}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 400


@app.route('/api/fm/users/<user_id>/toggle-status', methods=['POST'])
def fm_toggle_status(user_id):
    """Farm Managers can toggle client accounts but cannot disable themselves."""
    caller, err = _verify_farm_manager_token()
    if err:
        return err

    try:
        user_doc = db.collection('users').document(user_id).get()
        if not user_doc.exists:
            return jsonify({'error': 'User not found'}), 404
        if user_doc.to_dict().get('role') == 'admin':
            return jsonify({'error': 'Farm Managers cannot modify Super Admin account status'}), 403
        if user_doc.to_dict().get('role') == 'farm_manager' and user_id != caller['uid']:
            return jsonify({'error': 'Farm Managers cannot modify another Farm Manager account'}), 403

        data = request.get_json(silent=True) or {}
        requested_status = data.get('status')
        if requested_status is not None and requested_status not in ('active', 'disabled'):
            return jsonify({'error': 'Status must be active or disabled'}), 400

        if requested_status:
            new_status = requested_status
        else:
            current_status = user_doc.to_dict().get('status', 'active')
            new_status = 'disabled' if current_status == 'active' else 'active'

        if user_id == caller['uid'] and new_status == 'disabled':
            return jsonify({'error': 'You cannot disable your own account'}), 403

        auth.update_user(user_id, disabled=(new_status == 'disabled'))
        db.collection('users').document(user_id).update({
            'status': new_status,
            'updatedAt': firestore.SERVER_TIMESTAMP
        })

        return jsonify({'message': f'User {new_status}', 'status': new_status}), 200
    except Exception as e:
        return jsonify({'error': str(e)}), 400


# ═══════════════════════════════════════════════════════════════════════
# FRONTEND SERVING ROUTES
# ═══════════════════════════════════════════════════════════════════════

@app.route('/')
@app.route('/index.html')
def serve_login():
    """Serve login page"""
    return send_from_directory(PAGES, 'index.html')


@app.route('/client/<path:page>')
def serve_client_page(page):
    """Serve client pages"""
    return _serve_page('client', page)


@app.route('/admin/<path:page>')
def serve_admin_page(page):
    """Serve Super Admin pages"""
    return _serve_page('admin', page)


@app.route('/farm-manager/<path:page>')
def serve_farm_manager_page(page):
    """Serve Farm Manager pages"""
    return _serve_page('farm-manager', page)


def _serve_page(role, page):
    """Helper function to serve role-specific pages"""
    role_dir = os.path.join(PAGES, role)
    target = os.path.normpath(os.path.join(role_dir, page))
    if not target.startswith(role_dir + os.sep) and target != role_dir:
        abort(403)
    if not os.path.isfile(target):
        abort(404)
    return send_from_directory(role_dir, page)


@app.route('/frontend/<path:path>')
def serve_frontend_alias(path):
    """Serve frontend assets with /frontend/ prefix"""
    target = os.path.normpath(os.path.join(FRONTEND, path))
    if not target.startswith(FRONTEND + os.sep) and target != FRONTEND:
        abort(403)
    if not os.path.isfile(target):
        abort(404)
    return send_from_directory(FRONTEND, path)


@app.route('/<path:path>')
def serve_frontend(path):
    """Catch-all: serve anything else directly from frontend/"""
    target = os.path.normpath(os.path.join(FRONTEND, path))
    if not target.startswith(FRONTEND + os.sep) and target != FRONTEND:
        abort(403)
    if not os.path.isfile(target):
        abort(404)
    return send_from_directory(FRONTEND, path)


if __name__ == '__main__':
    print("🚀 Starting PineVision Backend Server...")
    print("📡 Frontend: http://localhost:5000")
    print("🔥 Firebase: User Management API enabled")
    print("🚁 Drone: Endpoints available via /api/drone/*")

    # Pre-initialize the YOLO detector before accepting any HTTP requests.
    # With debug=True Werkzeug spawns a child process (WERKZEUG_RUN_MAIN=true)
    # that actually handles requests; the parent is only the file-change watcher.
    # Initializing in the child ensures the model loads exactly once, before the
    # first upload request arrives, without wasting time in the watcher process.
    if os.environ.get('WERKZEUG_RUN_MAIN') == 'true':
        from drone_conn.detection import get_detector as _get_detector
        print("📦 Pre-initializing YOLO detector...")
        try:
            _get_detector()
            print("✅ YOLO detector ready")
        except Exception as _exc:
            print(f"⚠️  Detector pre-initialization failed: {_exc}")
            print("   Upload requests will return a proper JSON error if the model cannot load.")

    socketio.run(app, host='0.0.0.0', port=5000, debug=True)
