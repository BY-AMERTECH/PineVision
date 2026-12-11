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

import json
import os
from flask import Flask, send_from_directory, abort, request, jsonify
from flask_cors import CORS
import firebase_admin
from firebase_admin import credentials, firestore, auth
import requests

from drone_conn.routes import drone_bp
from drone_conn.live_socket import init_live_socket, socketio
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
init_live_socket(app)

# Register drone blueprint
app.register_blueprint(drone_bp)

# ═══════════════════════════════════════════════════════════════════════
# FIREBASE INITIALIZATION
# ═══════════════════════════════════════════════════════════════════════

try:
    raw = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON")
    if raw:
        cred = credentials.Certificate(json.loads(raw))
    else:
        cred = credentials.Certificate("serviceAccountKey.json")
    firebase_admin.initialize_app(cred)
    db = firestore.client()
    print("✅ Firebase connected successfully!")
except Exception as e:
    print(f"❌ Firebase initialization error: {e}")
    db = None

# ═══════════════════════════════════════════════════════════════════════
# FIREBASE API ROUTES - User Management
# ═══════════════════════════════════════════════════════════════════════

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
    """Send Firebase's password reset email for a username or email address."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = {}
    identifier = data.get('identifier', '')
    if not isinstance(identifier, str) or not identifier.strip():
        return jsonify({'error': 'Username or email is required'}), 400

    identifier = identifier.strip()
    email = identifier if '@' in identifier else None

    if email is None:
        if not db:
            return jsonify({'error': 'Password reset is temporarily unavailable'}), 503
        try:
            matches = db.collection('users').where('username', '==', identifier).limit(1).get()
            if matches:
                email = (matches[0].to_dict() or {}).get('email')
        except Exception as error:
            print(f"❌ Password reset lookup failed: {error}")
            return jsonify({'error': 'Password reset is temporarily unavailable'}), 503

    # Keep the response the same for unknown usernames/emails to avoid account discovery.
    if not email:
        return jsonify({'message': 'If an account matches those details, you’ll receive a password reset email.'}), 200

    try:
        response = requests.post(
            'https://identitytoolkit.googleapis.com/v1/accounts:sendOobCode',
            params={'key': 'AIzaSyBQT2B0OHvBeoDgEWGt9dnMfpeu_D1T34c'},
            json={'requestType': 'PASSWORD_RESET', 'email': email},
            timeout=10,
        )
    except requests.RequestException as error:
        print(f"❌ Firebase password reset request failed: {error}")
        return jsonify({'error': 'Password reset is temporarily unavailable'}), 503

    if response.ok:
        return jsonify({'message': 'If an account matches those details, you’ll receive a password reset email.'}), 200

    try:
        error_data = response.json().get('error', {})
    except ValueError:
        error_data = {}
    error_code = error_data.get('message', '')
    if error_code in ('EMAIL_NOT_FOUND', 'INVALID_EMAIL'):
        return jsonify({'message': 'If an account matches those details, you’ll receive a password reset email.'}), 200
    if error_code == 'TOO_MANY_ATTEMPTS_TRY_LATER':
        return jsonify({'error': 'Too many reset requests. Please try again later.'}), 429

    print(f"❌ Firebase password reset failed: {error_code or response.status_code}")
    return jsonify({'error': 'Password reset is temporarily unavailable'}), 503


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


@app.route('/api/fm/users', methods=['POST'])
def fm_create_user():
    """Farm Manager: create a new user — only client or farm_manager roles allowed."""
    _, err = _verify_farm_manager_token()
    if err:
        return err

    try:
        data = request.json
        role = data.get('role', 'client')
        if role == 'admin':
            return jsonify({'error': 'Farm Managers cannot create Super Admin accounts'}), 403

        user = auth.create_user(
            email=data['email'],
            password=data['password'],
            display_name=data['fullName']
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
            'lastLogin': None
        }

        db.collection('users').document(user.uid).set(user_data)
        return jsonify({'message': 'User created successfully', 'userId': user.uid}), 201

    except auth.EmailAlreadyExistsError:
        return jsonify({'error': 'Email already exists'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 400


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
