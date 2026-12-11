"""Manual offline recovery checks. No real credentials, emails or Firebase writes.

Run from backend with the virtual environment's Python.
"""
import copy
import io
import os
import smtplib
import time
from contextlib import redirect_stdout
from email.utils import parsedate_to_datetime, parseaddr
from importlib.metadata import version
from types import SimpleNamespace
from datetime import datetime, timezone
from unittest.mock import patch
import werkzeug

with patch('firebase_admin.credentials.Certificate', side_effect=RuntimeError('Offline verification: Firebase disabled')):
    import app as backend

from recovery_mail import strong_password, temporary_password


class Snapshot:
    def __init__(self, ref, value):
        self.reference, self.id, self.value = ref, ref.key, copy.deepcopy(value)
        self.exists = value is not None

    def to_dict(self):
        return copy.deepcopy(self.value)


class Document:
    def __init__(self, database, collection, key):
        self.database, self.collection, self.key = database, collection, key

    def get(self, transaction=None):
        return Snapshot(self, self.database.documents.get((self.collection, self.key)))

    def update(self, value):
        batch = Batch(self.database)
        batch.update(self, value)
        batch.commit()


class Query:
    def __init__(self, database, name, filters=()):
        self.database, self.name, self.filters = database, name, filters

    def document(self, key=None):
        if key is None:
            self.database.sequence += 1
            key = str(self.database.sequence)
        return Document(self.database, self.name, key)

    def where(self, field, operator, value):
        return Query(self.database, self.name, (*self.filters, (field, value)))

    def stream(self):
        for (collection, key), data in list(self.database.documents.items()):
            if collection == self.name and all(data.get(field) == value for field, value in self.filters):
                yield Snapshot(Document(self.database, collection, key), data)


class Batch:
    def __init__(self, database):
        self.database, self.operations = database, []

    def set(self, ref, value):
        self.operations.append((ref, value, False))

    def update(self, ref, value):
        self.operations.append((ref, value, True))

    def commit(self):
        for ref, value, merge in self.operations:
            key = (ref.collection, ref.key)
            result = dict(self.database.documents.get(key, {})) if merge else {}
            for field, item in value.items():
                if item is backend.firestore.DELETE_FIELD:
                    result.pop(field, None)
                else:
                    result[field] = item
            self.database.documents[key] = result
        self.operations.clear()


class Database:
    def __init__(self):
        self.documents, self.sequence = {}, 0

    def collection(self, name):
        return Query(self, name)

    def batch(self):
        return Batch(self)

    transaction = batch


def transaction_wrapper(function):
    def run(transaction):
        result = function(transaction)
        transaction.commit()
        return result
    return run


def main():
    database = Database()
    now = int(time.time()) + 10
    claims = {'uid': 'offline-operator', 'auth_time': now + 2}
    record = SimpleNamespace(uid='offline-operator', email='operator@example.invalid', disabled=False)
    operator = {'uid': record.uid, 'username': 'operator', 'email': record.email, 'role': 'client', 'status': 'active'}
    manager = {'uid': 'offline-manager', 'username': 'manager', 'email': 'manager@example.invalid', 'role': 'farm_manager', 'status': 'active'}
    database.documents[('users', record.uid)] = dict(operator)
    database.documents[('users', manager['uid'])] = dict(manager)
    with patch.object(werkzeug, '__version__', version('werkzeug'), create=True):
        client = backend.app.test_client()
    checked = 0

    def check(condition, description):
        nonlocal checked
        if not condition:
            raise AssertionError(description)
        checked += 1
        print('Checked:', description)

    def post(path, body, authenticated=False):
        return client.post(path, json=body, headers={'Authorization': 'Bearer offline-token'} if authenticated else {})

    def actions():
        return [value['action'] for (collection, _), value in database.documents.items() if collection == 'activity_logs']

    with patch.object(backend, 'db', database), \
         patch.object(backend.firestore, 'transactional', side_effect=transaction_wrapper), \
         patch.object(backend.auth, 'verify_id_token', side_effect=lambda *args, **kwargs: dict(claims)), \
         patch.object(backend.auth, 'get_user_by_email', return_value=record), \
         patch.object(backend.auth, 'update_user') as update_user, \
         patch.object(backend, 'mail_configured', return_value=True), \
         patch.object(backend, 'send_temporary_password') as send, \
         patch.object(backend, 'disconnect_live_user'), \
         patch.object(backend.time, 'time', return_value=now):
        check(all(strong_password(temporary_password()) for _ in range(20)), 'generated passwords contain all required character groups')
        check(not strong_password('weakpassword') and not strong_password('Short1!'), 'weak passwords are rejected')
        response = post('/api/auth/password-reset', {'email': 'not-an-email'})
        check(response.status_code == 400 and not update_user.called, 'invalid email cannot reset an account')
        with patch.object(backend, 'mail_configured', return_value=False):
            response = post('/api/auth/password-reset', {'email': record.email})
            check(response.status_code == 503 and not update_user.called, 'missing SMTP leaves working password unchanged')
        response = post('/api/auth/password-reset', {'email': record.email})
        check(response.status_code == 200, 'registered email can request a temporary password')
        temporary = send.call_args.args[2]
        state = database.documents[('password_recovery', record.uid)]
        check(state['mustChangePassword'] and state['expiresAt'] == now + 1200, 'temporary password expires in 20 minutes')
        check(backend.check_password_hash(state['temporaryPasswordHash'], temporary), 'only a salted temporary-password hash is stored privately')
        check(temporary not in response.get_data(as_text=True) and all(temporary != value for doc in database.documents.values() for value in doc.values()), 'plaintext temporary password is absent from API and stored documents')
        check(database.documents[('users', record.uid)]['mustChangePassword'], 'public account flag is set by backend')
        check(actions() == ['forgot_password_request', 'temporary_password_issued'], 'existing activity-log schema receives requested and issued events')
        response = client.get('/api/users', headers={'Authorization': 'Bearer offline-token'})
        check(response.status_code == 403 and response.json['code'] == 'password-change-required', 'transactions are blocked while a password change is required')
        response = post('/api/auth/password-recovery/session', {}, True)
        check(response.status_code == 200 and response.json['mustChangePassword'], 'temporary login is routed to forced-change state')
        check('temporaryPasswordHash' not in response.json, 'session response does not expose recovery hashes')
        with patch.object(backend.auth, 'verify_id_token', side_effect=RuntimeError('revoked token')):
            response = post('/api/auth/password-recovery/session', {}, True)
            check(response.status_code == 401, 'revoked sessions cannot use password recovery')
        original_auth_time = claims['auth_time']
        claims['auth_time'] = now
        response = post('/api/auth/password-recovery/session', {}, True)
        check(response.status_code == 401, 'sessions from before issuance must sign in again')
        claims['auth_time'] = original_auth_time
        check(actions().count('temporary_password_login') == 1, 'temporary login adds exactly one activity entry')
        alerts = [v for (collection, _), v in database.documents.items() if collection == 'alerts']
        check(set(alerts[-1]['recipientIds']) == {record.uid}, 'temporary-login alert targets only its own account')
        post('/api/auth/password-recovery/session', {}, True)
        check(actions().count('temporary_password_login') == 1, 'session checks do not duplicate login notifications')
        with patch.object(backend.time, 'time', return_value=now + 1201):
            response = post('/api/auth/password-recovery/session', {}, True)
            check(response.status_code == 403 and response.json['code'] == 'temporary-password-expired', 'expired temporary login is rejected')
        change_path = '/api/auth/change-temporary-password'
        response = post(change_path, {'newPassword': 'weak', 'confirmPassword': 'weak'}, True)
        check(response.status_code == 400, 'weak replacement password is rejected')
        response = post(change_path, {'newPassword': 'StrongNewPassword1!', 'confirmPassword': 'different'}, True)
        check(response.status_code == 400, 'password confirmation is checked server-side')
        response = post(change_path, {'newPassword': temporary, 'confirmPassword': temporary}, True)
        check(response.status_code == 400, 'temporary password cannot be reused as the permanent password')
        response = post(change_path, {'newPassword': 'StrongNewPassword1!', 'confirmPassword': 'StrongNewPassword1!'}, True)
        check(response.status_code == 200, 'valid password replacement completes')
        check(database.documents[('password_recovery', record.uid)] == {'mustChangePassword': False}, 'completion removes temporary hash and expiry')
        check(database.documents[('users', record.uid)]['mustChangePassword'] is False and 'temporaryPasswordExpiresAt' not in database.documents[('users', record.uid)], 'completion clears account flag and expiry')
        check(actions().count('password_changed') == 1, 'password change adds its activity entry')
        alerts = [v for (collection, _), v in database.documents.items() if collection == 'alerts']
        check(alerts[-1]['action'] == 'password_changed' and set(alerts[-1]['recipientIds']) == {record.uid}, 'password-change alert targets only its own account')
        response = post(change_path, {'newPassword': 'AnotherPassword1!', 'confirmPassword': 'AnotherPassword1!'}, True)
        check(response.status_code == 409, 'completed recovery cannot be replayed')
        check(all(backend._recovery_rate_limit('unknown@example.invalid') for _ in range(3)), 'rate limiter reserves three allowed requests')
        check(not backend._recovery_rate_limit('unknown@example.invalid'), 'fourth request in an hour is rejected')
        with patch.object(backend.time, 'time', return_value=now + 3601):
            check(backend._recovery_rate_limit('unknown@example.invalid'), 'hourly limit resets after its window')
        with patch.object(backend.auth, 'get_user_by_email', side_effect=backend.auth.UserNotFoundError('Not found')):
            response = post('/api/auth/password-reset', {'email': 'missing@example.invalid'})
            check(response.status_code == 200 and 'If this email is registered' in response.json['message'], 'unknown email gets the same generic success message')
        send.side_effect = RuntimeError('SMTP failure')
        update_user.reset_mock()
        response = post('/api/auth/password-reset', {'email': record.email})
        check(response.status_code == 200 and not update_user.called, 'SMTP failure preserves both account privacy and the current password')
        check(database.documents[('password_recovery', record.uid)] == {'mustChangePassword': False}, 'SMTP failure restores prior recovery state')
        database.documents[('password_recovery', record.uid)] = {'operationUntil': now + 60}
        response = post('/api/auth/password-reset', {'email': record.email})
        check(response.status_code == 200 and not update_user.called, 'lease blocks overlapping issuance without revealing account existence')
        check(not backend._recovery_can_transact(record.uid), 'live connections are blocked during recovery operations')
    print(f'Completed {checked} offline checks; no real emails, credentials or cloud writes used.')


def check_account_creation():
    database = Database()
    now = int(time.time())
    claims = {'uid': 'creating-manager', 'auth_time': now + 2}
    database.documents[('users', claims['uid'])] = {
        'uid': claims['uid'], 'username': 'manager', 'role': 'farm_manager', 'status': 'active',
    }
    with patch.object(werkzeug, '__version__', version('werkzeug'), create=True):
        client = backend.app.test_client()

    def post(path, body):
        return client.post(path, json=body, headers={'Authorization': 'Bearer offline-token'})

    with patch.object(backend, 'db', database), \
         patch.object(backend.firestore, 'transactional', side_effect=transaction_wrapper), \
         patch.object(backend.auth, 'verify_id_token', side_effect=lambda *args, **kwargs: dict(claims)), \
         patch.object(backend.auth, 'create_user') as create, \
         patch.object(backend.auth, 'update_user') as update, \
         patch.object(backend.auth, 'delete_user') as delete, \
         patch.object(backend, 'mail_configured', return_value=True), \
         patch.object(backend, 'send_temporary_password') as send, \
         patch.object(backend.time, 'time', return_value=now):
        for role in ('client', 'farm_manager'):
            claims['uid'] = 'creating-manager'
            uid = 'new-' + role
            create.return_value = SimpleNamespace(uid=uid)
            body = {'fullName': 'New account', 'username': uid, 'email': uid + '@example.invalid',
                    'password': 'InitialOnly42!', 'role': role, 'status': 'active', 'createdBy': 'forged-manager'}
            response = post('/api/fm/users', body)
            assert response.status_code == 201 and response.json['emailSent'] is True
            assert create.call_args.kwargs['disabled'] is True
            state = database.documents[('password_recovery', uid)]
            assert state['mustChangePassword'] and state['expiresAt'] == now + 1200
            assert backend.check_password_hash(state['temporaryPasswordHash'], body['password'])
            assert database.documents[('users', uid)]['mustChangePassword'] is True
            assert database.documents[('users', uid)]['createdBy'] == 'creating-manager'
            assert 'password' not in database.documents[('users', uid)]
            assert body['password'] not in response.get_data(as_text=True)
            assert send.call_args.kwargs == {'username': uid, 'role': role}
            assert send.call_args.args[:3] == (body['email'], body['fullName'], body['password'])
            update.assert_called_with(uid, disabled=False)

            claims['uid'] = uid
            response = post('/api/auth/password-recovery/session', {})
            assert response.status_code == 200 and response.json['mustChangePassword'] is True
            assert not backend._recovery_can_transact(uid)
            response = post('/api/auth/change-temporary-password', {
                'newPassword': 'PersonalOnly84!', 'confirmPassword': 'PersonalOnly84!',
            })
            assert response.status_code == 200 and backend._recovery_can_transact(uid)
            assert database.documents[('password_recovery', uid)] == {'mustChangePassword': False}
            print('Checked welcome email, hashed temporary state, first-login gate and completion for:', role)

        claims['uid'] = 'creating-manager'
        create.reset_mock()
        send.reset_mock()
        with patch.object(backend, 'mail_configured', return_value=False):
            response = post('/api/fm/users', body)
            assert response.status_code == 503 and not create.called
        for role in ('admin', 'unknown'):
            response = post('/api/fm/users', {**body, 'role': role})
            assert response.status_code == 403 and not create.called
        print('Checked missing email configuration and unsupported roles create no account')

        create.return_value = SimpleNamespace(uid='mail-failure')
        send.side_effect = RuntimeError('Offline SMTP failure')
        response = post('/api/fm/users', {**body, 'role': 'client'})
        assert response.status_code == 201 and response.json['emailSent'] is False
        assert database.documents[('password_recovery', 'mail-failure')]['mustChangePassword']
        assert not delete.called
        print('Checked email failure warns about the existing account and retains the password gate')

        create.return_value = SimpleNamespace(uid='storage-failure')
        with patch.object(Batch, 'commit', side_effect=RuntimeError('Offline storage failure')):
            response = post('/api/fm/users', {**body, 'role': 'client'})
        assert response.status_code == 503
        delete.assert_called_once_with('storage-failure')
        print('Checked setup failure removes the newly created, still-disabled Auth account')

        claims['uid'] = 'new-client'
        create.reset_mock()
        response = post('/api/fm/users', body)
        assert response.status_code == 403 and not create.called
        response = client.post('/api/fm/users', json=body)
        assert response.status_code == 401 and not create.called
        print('Checked Field Operator and unauthenticated requests cannot create accounts')


def check_account_events_and_ownership():
    database = Database()
    now = int(time.time())
    claims = {'uid': 'manager-a', 'auth_time': now + 2}
    for uid, role, owner in [('manager-a', 'farm_manager', None), ('manager-b', 'farm_manager', None),
                             ('operator-a', 'client', 'manager-a'), ('operator-b', 'client', 'manager-b'),
                             ('legacy-user', 'client', None), ('child-manager', 'farm_manager', 'manager-a')]:
        database.documents[('users', uid)] = {'uid': uid, 'username': uid, 'role': role, 'status': 'active',
                                             **({'createdBy': owner} if owner else {})}
        database.documents[('activity_logs', uid)] = {'userId': uid, 'user': uid, 'action': 'login',
                                                      'timestamp': datetime.fromtimestamp(now, timezone.utc)}
    with patch.object(werkzeug, '__version__', version('werkzeug'), create=True):
        client = backend.app.test_client()
    headers = {'Authorization': 'Bearer offline-token'}
    with patch.object(backend, 'db', database), \
         patch.object(backend.firestore, 'transactional', side_effect=transaction_wrapper), \
         patch.object(backend.auth, 'verify_id_token', side_effect=lambda *args, **kwargs: dict(claims)):
        for manager, expected in [('manager-a', {'manager-a', 'operator-a', 'child-manager'}), ('manager-b', {'manager-b', 'operator-b'})]:
            claims['uid'] = manager
            for path in ['/api/fm/activity-logs?limit=100', '/api/fm/activity-logs?sessions=1']:
                response = client.get(path, headers=headers)
                assert response.status_code == 200
                assert {entry['userId'] for entry in response.json['logs']} == expected
            print('Checked activity and session histories include self and isolate created accounts for:', manager)
        claims['uid'] = 'operator-a'
        assert client.get('/api/fm/activity-logs', headers=headers).status_code == 403
        assert client.get('/api/fm/activity-logs').status_code == 401
        assert client.get('/api/fm/activity-logs?managerId=manager-b', headers=headers).status_code == 403
        print('Checked account history cannot be requested by an operator, anonymously, or by supplying another owner')

        response = client.post('/api/auth/password-recovery/session', json={}, headers=headers)
        assert response.status_code == 200 and not response.json['mustChangePassword']
        alerts = [value for (collection, _), value in database.documents.items() if collection == 'alerts']
        assert len(alerts) == 1 and alerts[0]['action'] == 'login' and alerts[0]['recipientIds'] == ['operator-a']
        client.post('/api/auth/password-recovery/session', json={}, headers=headers)
        client.get('/api/auth/password-recovery/session', headers=headers)
        assert len([1 for collection, _ in database.documents if collection == 'alerts']) == 1
        print('Checked ordinary successful login produces one personal notification, without duplicates on retries or page loads')

        notification_id = next(key for (collection, key), value in database.documents.items()
                               if collection == 'alerts' and value['action'] == 'login')
        path = '/api/auth/notifications/' + notification_id + '/read'
        alert = database.documents[('alerts', notification_id)]
        assert alert['read'] is False
        response = client.post(path, headers=headers, json={'read': True})
        assert response.status_code == 200 and database.documents[('alerts', notification_id)]['read'] is True
        assert 'readAt' in database.documents[('alerts', notification_id)]
        response = client.post(path, headers=headers, json={'read': False})
        assert response.status_code == 200 and database.documents[('alerts', notification_id)]['read'] is False
        assert 'readAt' not in database.documents[('alerts', notification_id)]
        for body in [{'read': 'true'}, {'read': True, 'userId': 'manager-a'}]:
            assert client.post(path, headers=headers, json=body).status_code == 400
        claims['uid'] = 'manager-a'
        assert client.post(path, headers=headers, json={'read': True}).status_code == 403
        claims['uid'] = 'operator-a'
        assert client.post('/api/auth/notifications/missing/read', headers=headers, json={'read': True}).status_code == 404
        assert client.post(path, json={'read': True}).status_code == 401
        current = database.documents[('alerts', notification_id)]
        assert current['userId'] == 'operator-a' and current['recipientIds'] == ['operator-a'] and current['action'] == 'login'
        print('Checked persistent read/unread state, read timestamp removal, metadata-only changes and rejection of another account or malformed requests')

        for uid in ['operator-a', 'operator-b', 'legacy-user', 'child-manager']:
            database.documents[('password_recovery', uid)] = {
                'mustChangePassword': True, 'issuedAt': now - 1000, 'expiresAt': now + 200,
                **({'lastLoginAuthTime': now - 900} if uid != 'legacy-user' else {}),
            }
        database.documents[('password_recovery', 'operator-b')]['expiresAt'] = now - 1
        database.documents[('users', 'child-manager')]['status'] = 'disabled'
        backend.run_password_expiry_reminders(now)
        reminders = [value for (collection, _), value in database.documents.items()
                     if collection == 'alerts' and value['action'] == 'temporary_password_expiring']
        assert len(reminders) == 1 and reminders[0]['recipientIds'] == ['operator-a']
        backend.run_password_expiry_reminders(now + 60)
        assert len([value for (collection, _), value in database.documents.items()
                    if collection == 'alerts' and value['action'] == 'temporary_password_expiring']) == 1
        print('Checked scheduled reminder is personal and deduplicated; expired, disabled and never-logged-in accounts are skipped')
        state = database.documents[('password_recovery', 'operator-a')]
        state['issuedAt'] = now + 100
        state['expiresAt'] = now + 1400
        state['lastLoginAuthTime'] = now + 101
        backend.run_password_expiry_reminders(now + 1100)
        reminders = [value for (collection, _), value in database.documents.items()
                     if collection == 'alerts' and value['action'] == 'temporary_password_expiring']
        assert len(reminders) == 2
        state['mustChangePassword'] = False
        backend.run_password_expiry_reminders(now + 1150)
        assert len([value for (collection, _), value in database.documents.items()
                    if collection == 'alerts' and value['action'] == 'temporary_password_expiring']) == 2
        print('Checked reissued password gets its own reminder and completed changes cancel reminders')

        claims['uid'] = 'manager-a'
        with patch.object(backend.auth, 'update_user'):
            response = client.post('/api/fm/users/operator-a/reset-password', headers=headers,
                                   json={'newPassword': 'StaffChanged42!'})
            assert response.status_code == 200
            changes = [value for (collection, _), value in database.documents.items()
                       if collection == 'alerts' and value['action'] == 'password_changed']
            assert len(changes) == 1 and changes[0]['recipientIds'] == ['operator-a']
            before = len([1 for collection, _ in database.documents if collection == 'alerts'])
            response = client.put('/api/fm/users/operator-a', headers=headers, json={
                'fullName': 'Edited operator', 'username': 'operator-a', 'email': 'operator@example.invalid',
                'role': 'client', 'status': 'active', 'createdBy': 'manager-b',
            })
            assert response.status_code == 200
            assert database.documents[('users', 'operator-a')]['createdBy'] == 'manager-a'
            assert len([1 for collection, _ in database.documents if collection == 'alerts']) == before
            edits = [value for (collection, _), value in database.documents.items()
                     if collection == 'activity_logs' and value.get('action') == 'update_user']
            assert len(edits) == 1 and edits[0]['userId'] == 'operator-a' and edits[0]['actorId'] == 'manager-a'
        print('Checked staff password changes notify only the target; profile edits are logged without a bell notification or ownership changes')


def check_mail_format():
    from recovery_mail import send_temporary_password
    environment = {'SMTP_HOST': 'smtp.example.invalid', 'SMTP_FROM': 'sender@example.invalid',
                   'SMTP_USERNAME': 'sender@example.invalid', 'SMTP_PASSWORD': 'offline-only-password',
                   'SMTP_PORT': '587', 'SMTP_SSL': 'false'}
    captured = io.StringIO()
    ids = set()
    with patch.dict(os.environ, environment, clear=True), patch('recovery_mail.smtplib.SMTP') as factory, redirect_stdout(captured):
        smtp = factory.return_value.__enter__.return_value
        smtp.send_message.return_value = {}
        for options in ({}, {'username': 'new_operator', 'role': 'client'}):
            send_temporary_password('recipient@example.invalid', 'Reader <name>', 'OfflineOnly42!',
                                    datetime.now(timezone.utc), **options)
            message = smtp.send_message.call_args.args[0]
            assert smtp.send_message.call_args.kwargs == {'from_addr': 'sender@example.invalid',
                                                         'to_addrs': ['recipient@example.invalid']}
            assert parseaddr(message['From']) == ('PineVision', 'sender@example.invalid')
            assert parsedate_to_datetime(message['Date']).utcoffset().total_seconds() == 0
            assert len(message.get_all('Message-ID')) == 1 and message['Message-ID'].endswith('@example.invalid>')
            ids.add(str(message['Message-ID']))
            assert message['Auto-Submitted'] == 'auto-generated'
            html = message.get_body(preferencelist=('html',)).get_content()
            plain = message.get_body(preferencelist=('plain',)).get_content()
            assert 'Reader &lt;name&gt;' in html and 'OfflineOnly42!' in html
            assert 'PineVision' in plain and ('requested' in plain or 'created' in plain)
            assert 'cid:pinevision-email-logo' in html
            assert any(part.get_content_type() == 'image/png' for part in message.walk())
            assert b'\r\n' in message.as_bytes()
        assert len(ids) == 2
        smtp.send_message.side_effect = smtplib.SMTPDataError(550, b'Offline provider rejection')
        try:
            send_temporary_password('recipient@example.invalid', 'Reader', 'OfflineOnly42!', datetime.now(timezone.utc))
            raise AssertionError('Provider rejection must propagate to the recovery caller')
        except smtplib.SMTPDataError:
            pass
    output = captured.getvalue()
    assert 'SMTP code: 550' in output and 'accepted by SMTP' in output
    assert 'OfflineOnly42!' not in output and 'offline-only-password' not in output
    print('Checked SMTP message headers, sender/envelope consistency, unique IDs, logo, plain/HTML alternatives and redacted failure logging; no email sent')


if __name__ == '__main__':
    main()
    check_account_creation()
    check_account_events_and_ownership()
    check_mail_format()
