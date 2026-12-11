/* Temporary-password gate and recovery-event notifications. Existing page styles are reused. */
(function () {
    'use strict';
    let gate;
    let unsubscribeAlerts;
    let unsubscribeProfile;
    let modal;
    let modalElement;
    let expiryTimer;
    let notificationEvents = [];
    let notificationFilter = 'all';
    let selectedNotificationId;
    let notificationModal;
    let notificationModalElement;
    const pendingNotifications = new Set();

    function eyeIcon(visible) {
        return '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">' +
            '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>' +
            (visible ? '<path d="M3 3l18 18"/>' : '') + '</svg>';
    }

    function passwordField(id, label) {
        return '<label class="form-label" for="' + id + '">' + label + '</label>' +
            '<div class="input-group mb-3"><input id="' + id + '" class="form-control" type="password" autocomplete="new-password" aria-describedby="recovery-requirements" minlength="10" maxlength="128" required>' +
            '<button class="btn btn-outline-secondary" type="button" data-recovery-toggle="' + id + '" aria-controls="' + id +
            '" aria-label="Show ' + label.toLowerCase() + '" aria-pressed="false">' + eyeIcon(false) + '</button></div>';
    }

    function passwordRequirements(password, confirmation) {
        return [
            {id: 'length', label: '10–128 characters', met: password.length >= 10 && password.length <= 128},
            {id: 'lowercase', label: 'A lowercase letter (a–z)', met: /[a-z]/.test(password)},
            {id: 'uppercase', label: 'An uppercase letter (A–Z)', met: /[A-Z]/.test(password)},
            {id: 'number', label: 'A number (0–9)', met: /\d/.test(password)},
            {id: 'symbol', label: 'A symbol (such as ! or @)', met: /[!"#$%&'()*+,\-./:;<=>?@[\]\\^_`{|}~]/.test(password)},
            {id: 'spaces', label: 'No spaces', met: password.length > 0 && !/\s/.test(password)},
            {id: 'match', label: 'Passwords match', met: password.length > 0 && password === confirmation}
        ];
    }

    function showGate() {
        if (modalElement) {
            modalElement.dataset.completed = 'false';
            modal.show();
            return modalElement;
        }
        modalElement = document.createElement('div');
        modalElement.id = 'password-recovery-modal';
        modalElement.className = 'modal fade';
        // The existing custom .modal uses z-index 1000; Bootstrap's backdrop uses 1050.
        modalElement.style.zIndex = '1060';
        modalElement.tabIndex = -1;
        modalElement.setAttribute('aria-labelledby', 'password-recovery-title');
        modalElement.innerHTML = '<div class="modal-dialog modal-dialog-centered"><div class="modal-content">' +
            '<div class="modal-header"><h2 id="password-recovery-title" class="modal-title fs-5">Change your temporary password</h2></div>' +
            '<div class="modal-body"><p id="password-recovery-description">You must choose a new password before using PineVision.</p>' +
            '<p id="password-recovery-message" role="status" aria-live="polite"></p>' +
            '<form id="password-recovery-form">' + passwordField('recovery-new-password', 'New password') +
            passwordField('recovery-confirm-password', 'Confirm password') +
            '<ul id="recovery-requirements" class="list-unstyled small mb-3" aria-live="polite" aria-label="Password requirements">' +
            passwordRequirements('', '').map(rule => '<li id="recovery-rule-' + rule.id + '" class="text-muted">○ ' + rule.label + '</li>').join('') + '</ul>' +
            '<p class="small">Choose a password different from the temporary one.</p>' +
            '<button class="btn btn-primary w-100" id="recovery-submit" type="submit">Change password</button></form>' +
            '<button class="btn btn-secondary w-100 mt-3" id="recovery-retry" type="button" hidden>Retry connection</button>' +
            '<button class="btn btn-secondary w-100 mt-3" id="recovery-signout" type="button">Sign out and return to login</button>' +
            '</div></div></div>';
        document.body.appendChild(modalElement);
        const updateChecklist = () => {
            const password = modalElement.querySelector('#recovery-new-password').value;
            const confirmation = modalElement.querySelector('#recovery-confirm-password').value;
            passwordRequirements(password, confirmation).forEach(rule => {
                const row = modalElement.querySelector('#recovery-rule-' + rule.id);
                const text = (rule.met ? '✓ ' : '○ ') + rule.label;
                if (row.textContent !== text) row.textContent = text;
                row.className = rule.met ? 'text-success' : 'text-muted';
            });
        };
        modalElement.querySelector('#recovery-new-password').addEventListener('input', updateChecklist);
        modalElement.querySelector('#recovery-confirm-password').addEventListener('input', updateChecklist);
        updateChecklist();
        modalElement.querySelectorAll('[data-recovery-toggle]').forEach(button => {
            button.onclick = () => {
                const input = document.getElementById(button.dataset.recoveryToggle);
                const visible = input.type === 'password';
                input.type = visible ? 'text' : 'password';
                button.setAttribute('aria-pressed', String(visible));
                const label = input.id === 'recovery-new-password' ? 'new password' : 'confirm password';
                button.setAttribute('aria-label', (visible ? 'Hide ' : 'Show ') + label);
                button.innerHTML = eyeIcon(visible);
            };
        });
        modal = new bootstrap.Modal(modalElement, {backdrop: 'static', keyboard: false});
        modalElement.addEventListener('hide.bs.modal', event => {
            if (modalElement.dataset.completed !== 'true') event.preventDefault();
        });
        modalElement.querySelector('#recovery-signout').onclick = () => auth.logout();
        modal.show();
        return modalElement;
    }

    function blockShell() {
        const elements = Array.from(document.body.children).filter(el =>
            el !== modalElement && !el.classList.contains('modal-backdrop') && el.tagName !== 'SCRIPT');
        const prior = elements.map(el => el.inert);
        elements.forEach(el => { el.inert = true; });
        return () => elements.forEach((el, index) => { el.inert = prior[index]; });
    }

    function recoveryError(error, resolve) {
        const element = showGate();
        element.querySelector('#password-recovery-title').textContent = error.code === 'recovery/temporary-password-expired'
            ? 'Temporary password expired' : 'Account access unavailable';
        element.querySelector('#password-recovery-description').textContent = 'Retry the connection or return to login to continue securely.';
        element.querySelector('#password-recovery-message').textContent = error.message;
        element.querySelector('#password-recovery-form').hidden = true;
        const retry = element.querySelector('#recovery-retry');
        retry.hidden = error.code === 'recovery/temporary-password-expired';
        retry.onclick = () => checkState(resolve);
    }

    async function checkState(resolve) {
        try {
            const state = await auth.recoveryRequest('/api/auth/password-recovery/session', null, 'GET');
            auth.updateRecoverySession(state.mustChangePassword);
            if (!state.mustChangePassword) {
                if (modalElement) {
                    modalElement.dataset.completed = 'true';
                    modal.hide();
                }
                bindNotifications();
                resolve(true);
                return;
            }
            if (!location.pathname.endsWith('/dashboard.html')) {
                const role = auth.getSession().role === 'farm_manager' ? 'farm-manager' : 'client';
                location.replace('/' + role + '/dashboard.html');
                resolve(false);
                return;
            }
            const element = showGate();
            element.querySelector('#password-recovery-title').textContent = 'Change your temporary password';
            element.querySelector('#password-recovery-description').textContent = 'You must choose a new password before using PineVision.';
            const form = element.querySelector('#password-recovery-form');
            const submit = element.querySelector('#recovery-submit');
            const message = element.querySelector('#password-recovery-message');
            form.hidden = false;
            submit.disabled = false;
            element.querySelector('#recovery-retry').hidden = true;
            message.textContent = 'Temporary password expires at ' + new Date(state.expiresAt * 1000).toLocaleTimeString() + '.';
            clearTimeout(expiryTimer);
            expiryTimer = setTimeout(() => {
                submit.disabled = true;
                message.textContent = 'Your temporary password has expired. Return to login and request a new one.';
            }, Math.max(0, state.expiresAt * 1000 - Date.now()));
            bindNotifications();
            form.onsubmit = async event => {
                event.preventDefault();
                const password = element.querySelector('#recovery-new-password').value;
                const confirmation = element.querySelector('#recovery-confirm-password').value;
                if (password !== confirmation) { message.textContent = 'Passwords do not match.'; return; }
                if (!/^(?=.*[a-z])(?=.*[A-Z])(?=.*\d)(?=.*[!"#$%&'()*+,\-./:;<=>?@[\]\\^_`{|}~])\S{10,128}$/.test(password)) {
                    const missing = [];
                    if (password.length < 10 || password.length > 128) missing.push('10–128 characters');
                    if (!/[A-Z]/.test(password)) missing.push('an uppercase letter');
                    if (!/[a-z]/.test(password)) missing.push('a lowercase letter');
                    if (!/\d/.test(password)) missing.push('a number');
                    if (!/[!"#$%&'()*+,\-./:;<=>?@[\]\\^_`{|}~]/.test(password)) missing.push('a symbol (such as ! or @)');
                    if (/\s/.test(password)) missing.push('no spaces');
                    message.textContent = 'Password needs: ' + missing.join(', ') + '.';
                    return;
                }
                submit.disabled = true;
                try {
                    const user = firebase.auth().currentUser;
                    const email = user && user.email;
                    await auth.recoveryRequest('/api/auth/change-temporary-password', {newPassword: password, confirmPassword: confirmation});
                    clearTimeout(expiryTimer);
                    form.reset();
                    form.hidden = true;
                    // Firebase revoked the old session when its password changed.
                    try {
                        await firebase.auth().signInWithEmailAndPassword(email, password);
                        await firebase.auth().currentUser.getIdToken(true);
                    } catch (error) {
                        message.textContent = 'Password changed successfully. Return to login and sign in with your new password.';
                        return;
                    }
                    auth.updateRecoverySession(false);
                    element.dataset.completed = 'true';
                    modal.hide();
                    if (window.utils) utils.showToast('Password changed successfully', 'success');
                    resolve(true);
                } catch (error) {
                    message.textContent = error.message;
                    submit.disabled = error.code === 'recovery/temporary-password-expired';
                }
            };
        } catch (error) { recoveryError(error, resolve); }
    }

    function notificationDate(event) {
        return event.timestamp?.toDate?.().toLocaleString() || 'Just now';
    }

    function refreshNotificationDetails() {
        if (!notificationModalElement) return;
        const event = notificationEvents.find(item => item.id === selectedNotificationId);
        if (!event) return;
        notificationModalElement.querySelector('#notification-detail-title').textContent = event.title;
        notificationModalElement.querySelector('#notification-detail-body').textContent = event.details || 'No additional details.';
        notificationModalElement.querySelector('#notification-detail-account').textContent = event.user || auth.getSession()?.username || 'Your account';
        notificationModalElement.querySelector('#notification-detail-role').textContent = ({client: 'Field Operator', farm_manager: 'Farm Manager', admin: 'Super Admin'})[event.role] || event.role || '—';
        notificationModalElement.querySelector('#notification-detail-date').textContent = notificationDate(event);
        const status = notificationModalElement.querySelector('#notification-detail-status');
        status.textContent = event.read === true ? 'Read' : 'Unread';
        status.className = event.read === true ? 'badge bg-secondary' : 'badge bg-success';
        const toggle = notificationModalElement.querySelector('#notification-detail-toggle');
        toggle.textContent = event.read === true ? 'Mark as unread' : 'Mark as read';
        toggle.disabled = pendingNotifications.has(event.id);
        toggle.onclick = () => setNotificationRead(event.id, event.read !== true);
    }

    async function setNotificationRead(id, read) {
        if (pendingNotifications.has(id)) return;
        pendingNotifications.add(id);
        renderNotifications();
        const errorElement = notificationModalElement?.querySelector('#notification-detail-error');
        if (errorElement) errorElement.textContent = '';
        const listError = document.getElementById('recovery-event-error');
        if (listError) listError.textContent = '';
        try {
            await auth.recoveryRequest('/api/auth/notifications/' + encodeURIComponent(id) + '/read', {read});
            notificationEvents = notificationEvents.map(event => event.id === id ? {...event, read} : event);
        } catch (error) {
            if (errorElement && notificationModalElement.classList.contains('show') && selectedNotificationId === id) errorElement.textContent = error.message;
            else if (listError) listError.textContent = error.message;
        } finally {
            pendingNotifications.delete(id);
            renderNotifications();
        }
    }

    function showNotificationDetails(event) {
        selectedNotificationId = event.id;
        if (!notificationModalElement) {
            notificationModalElement = document.createElement('div');
            notificationModalElement.className = 'modal fade';
            notificationModalElement.id = 'account-notification-details';
            notificationModalElement.style.zIndex = '1060';
            notificationModalElement.tabIndex = -1;
            notificationModalElement.setAttribute('aria-labelledby', 'notification-detail-title');
            notificationModalElement.setAttribute('aria-describedby', 'notification-detail-body');
            notificationModalElement.innerHTML = '<div class="modal-dialog modal-dialog-centered modal-dialog-scrollable"><div class="modal-content">' +
                '<div class="modal-header"><h2 class="modal-title fs-5" id="notification-detail-title"></h2><button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close notification"></button></div>' +
                '<div class="modal-body"><span id="notification-detail-status"></span><p class="mt-3" id="notification-detail-body" style="white-space:pre-wrap;overflow-wrap:anywhere"></p>' +
                '<dl class="small mb-0"><dt>Account</dt><dd id="notification-detail-account"></dd><dt>Role</dt><dd id="notification-detail-role"></dd><dt>Date and time</dt><dd id="notification-detail-date"></dd></dl>' +
                '<p id="notification-detail-error" class="text-danger small mt-3 mb-0" role="alert"></p></div>' +
                '<div class="modal-footer"><button type="button" class="btn btn-secondary" id="notification-detail-toggle"></button><button type="button" class="btn btn-primary" data-bs-dismiss="modal">Close</button></div></div></div>';
            document.body.appendChild(notificationModalElement);
            notificationModal = new bootstrap.Modal(notificationModalElement);
            notificationModalElement.addEventListener('hidden.bs.modal', () => {
                document.getElementById('recovery-notification-trigger')?.focus();
            });
        }
        notificationModalElement.querySelector('#notification-detail-error').textContent = '';
        refreshNotificationDetails();
        bootstrap.Dropdown.getOrCreateInstance(document.getElementById('recovery-notification-trigger')).hide();
        notificationModal.show();
        if (event.read !== true) setNotificationRead(event.id, true);
    }

    function renderNotifications() {
        const unread = notificationEvents.filter(event => event.read !== true).length;
        const count = document.getElementById('recovery-event-count');
        count.textContent = unread > 99 ? '99+' : String(unread);
        count.hidden = unread === 0;
        document.getElementById('recovery-notification-trigger').setAttribute('aria-label', 'Notifications, ' + unread + ' unread');
        document.getElementById('recovery-unread-summary').textContent = unread + ' unread';
        document.querySelectorAll('[data-recovery-filter]').forEach(button => {
            const selected = button.dataset.recoveryFilter === notificationFilter;
            button.className = 'btn btn-sm ' + (selected ? 'btn-primary' : 'btn-outline-secondary');
            button.setAttribute('aria-pressed', String(selected));
        });
        const events = notificationEvents.filter(event => notificationFilter === 'all' || (event.read === true ? 'read' : 'unread') === notificationFilter);
        const list = document.getElementById('recovery-event-list');
        list.replaceChildren();
        if (!events.length) list.textContent = notificationFilter === 'all' ? 'No account notifications yet.' : 'No ' + notificationFilter + ' notifications.';
        events.forEach(event => {
            const row = document.createElement('div'); row.className = 'border-bottom py-2';
            const open = document.createElement('button');
            open.type = 'button'; open.className = 'btn w-100 text-start d-block border-0 p-2';
            open.style.background = event.read === true ? 'transparent' : 'var(--green-bg)';
            const title = document.createElement('span'); title.className = 'd-block ' + (event.read === true ? 'fw-normal' : 'fw-semibold'); title.textContent = event.title;
            const status = document.createElement('span'); status.className = 'd-block small ' + (event.read === true ? 'text-muted' : 'text-success'); status.textContent = event.read === true ? 'Read' : '● Unread';
            const details = document.createElement('span'); details.className = 'd-block small';
            const text = event.details || ''; details.textContent = text.length > 100 ? text.slice(0, 100) + '…' : text;
            const date = document.createElement('small'); date.className = 'd-block text-muted'; date.textContent = notificationDate(event);
            open.append(title, status, details, date);
            open.onclick = () => showNotificationDetails(event);
            const toggle = document.createElement('button'); toggle.type = 'button'; toggle.className = 'btn btn-sm btn-link px-2 py-1';
            toggle.textContent = event.read === true ? 'Mark as unread' : 'Mark as read';
            toggle.setAttribute('aria-label', toggle.textContent + ': ' + event.title);
            toggle.disabled = pendingNotifications.has(event.id);
            toggle.onclick = () => setNotificationRead(event.id, event.read !== true);
            row.append(open, toggle); list.appendChild(row);
        });
        refreshNotificationDetails();
    }

    function bindNotifications() {
        const session = auth.getSession();
        if (!session || unsubscribeAlerts) return;
        let host = document.getElementById('recovery-notifications');
        if (!host) {
            host = document.createElement('div');
            host.id = 'recovery-notifications';
            host.className = 'dropdown';
            host.innerHTML = '<button id="recovery-notification-trigger" class="btn position-relative d-inline-flex align-items-center justify-content-center rounded-circle p-0" style="width:44px;height:44px;color:var(--color-text-primary);background:var(--surf2)" type="button" data-bs-toggle="dropdown" data-bs-auto-close="outside" aria-expanded="false" aria-label="Notifications" title="Notifications">' +
                '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9"/><path d="M10 21h4"/></svg>' +
                '<span class="badge bg-danger rounded-pill position-absolute top-0 end-0" style="font-size:10px" id="recovery-event-count" aria-hidden="true" hidden>0</span></button>' +
                '<div class="dropdown-menu dropdown-menu-end p-3" style="width:min(360px,calc(100vw - 32px));max-height:420px;overflow:auto"><h3 class="fs-6 mb-1">Notifications</h3><p id="recovery-unread-summary" class="small text-muted" aria-live="polite"></p>' +
                '<div class="d-flex gap-2 mb-2" role="group" aria-label="Filter notifications"><button type="button" data-recovery-filter="all">All</button><button type="button" data-recovery-filter="unread">Unread</button><button type="button" data-recovery-filter="read">Read</button></div>' +
                '<p id="recovery-event-error" class="text-danger small" role="alert"></p><div id="recovery-event-list">Loading…</div></div>';
            const account = document.querySelector('.topbar-account');
            if (account) {
                const controls = document.createElement('div');
                controls.className = 'd-flex align-items-center gap-2 ms-auto flex-shrink-0';
                account.before(controls);
                controls.append(host, account);
            }
            else {
                host.style.cssText = 'position:fixed;top:16px;right:16px;z-index:1030';
                document.body.appendChild(host);
            }
        }
        host.querySelectorAll('[data-recovery-filter]').forEach(button => {
            button.onclick = () => { notificationFilter = button.dataset.recoveryFilter; renderNotifications(); };
        });
        let seen;
        // Match the account itself so old broadcasts cannot appear in another manager's bell.
        unsubscribeAlerts = firebase.firestore().collection('alerts').where('userId', '==', session.uid)
            .onSnapshot(snapshot => {
                const events = snapshot.docs.map(doc => ({...doc.data(), id: doc.id})).filter(event => event.passwordRecoveryEvent === true);
                events.sort((a, b) => (b.timestamp?.toMillis?.() || 0) - (a.timestamp?.toMillis?.() || 0));
                const fresh = seen && events.find(event => !seen.has(event.id));
                if (fresh && window.utils) utils.showToast(fresh.title, 'info');
                seen = new Set(events.map(event => event.id));
                notificationEvents = events;
                renderNotifications();
            }, () => { document.getElementById('recovery-event-list').textContent = 'Password notifications are unavailable. Check your connection and Firebase rules.'; });
        unsubscribeProfile = firebase.firestore().collection('users').doc(session.uid).onSnapshot(snapshot => {
            if (snapshot.exists && snapshot.data().mustChangePassword && !auth.getSession()?.mustChangePassword) {
                window.passwordRecovery.initialize();
            }
        });
    }

    window.passwordRecovery = {
        initialize: function () {
            if (!gate) {
                const restore = blockShell();
                gate = new Promise(resolve => checkState(resolve)).then(allowed => {
                    if (allowed) restore();
                    gate = null;
                    return allowed;
                });
            }
            return gate;
        }
    };
    firebase.auth().onAuthStateChanged(user => {
        if (!user) {
            if (unsubscribeAlerts) unsubscribeAlerts();
            if (unsubscribeProfile) unsubscribeProfile();
            unsubscribeAlerts = unsubscribeProfile = null;
        }
    });
})();
