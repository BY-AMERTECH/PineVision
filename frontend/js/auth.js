/**
 * Authentication module - Firebase-connected version
 */
var auth = (function () {
    "use strict";

    const SESSION_KEY = "pinevision_session";
    const REMEMBER_KEY = "pinevision_remember";

    // Firebase configuration
    const firebaseConfig = {
        apiKey: "AIzaSyBQT2B0OHvBeoDgEWGt9dnMfpeu_D1T34c",
        authDomain: "pinevision-632aa.firebaseapp.com",
        projectId: "pinevision-632aa",
        storageBucket: "pinevision-632aa.firebasestorage.app",
        messagingSenderId: "409081336673",
        appId: "1:409081336673:web:bf1ae3924437753f60eb20",
        measurementId: "G-QYX398ZYRZ"
    };

    // Initialize Firebase (only if not already initialized)
    if (!firebase.apps.length) {
        firebase.initializeApp(firebaseConfig);
    }

    const firebaseAuth = firebase.auth();
    const db = firebase.firestore();

    /**
     * Show error message in the UI
     */
    function showError(message) {
        const errorDiv = document.getElementById("error-message");
        const errorText = document.getElementById("error-text");
        if (errorDiv && errorText) {
            errorText.textContent = message;
            errorDiv.style.display = "flex";
            setTimeout(function () {
                errorDiv.style.display = "none";
            }, 5000);
        }
    }

    /**
     * Show loading state on login button
     */
    function setLoading(loading) {
        const btn = document.getElementById("login-btn");
        if (!btn) return;

        const btnText = btn.querySelector(".btn-text");
        const btnLoader = btn.querySelector(".btn-loader");

        if (loading) {
            btn.disabled = true;
            if (btnText) btnText.style.display = "none";
            if (btnLoader) btnLoader.style.display = "flex";
        } else {
            btn.disabled = false;
            if (btnText) btnText.style.display = "block";
            if (btnLoader) btnLoader.style.display = "none";
        }
    }

    /**
     * Save session data
     */
    function saveSession(user, remember) {
        const sessionData = {
            uid: user.uid,
            email: user.email,
            role: user.role,
            fullName: user.fullName,
            username: user.username,
            mustChangePassword: !!user.mustChangePassword,
            loginTime: new Date().toISOString(),
        };

        sessionStorage.setItem(SESSION_KEY, JSON.stringify(sessionData));

        if (remember) {
            localStorage.setItem(REMEMBER_KEY, JSON.stringify(sessionData));
        } else {
            localStorage.removeItem(REMEMBER_KEY);
        }
    }

    /**
     * Get current session
     */
    function getSession() {
        const session = sessionStorage.getItem(SESSION_KEY);
        if (session) return JSON.parse(session);

        const remembered = localStorage.getItem(REMEMBER_KEY);
        if (remembered) {
            const data = JSON.parse(remembered);
            sessionStorage.setItem(SESSION_KEY, remembered);
            return data;
        }

        return null;
    }

    /**
     * Check if user is logged in and redirect if on login page
     */
    function checkExistingSession() {
        const session = getSession();
        if (session && window.location.pathname.includes("index.html")) {
            redirectToDashboard(session.role);
        }
    }

    /**
     * Redirect to appropriate dashboard based on role
     */
    function redirectToDashboard(role) {
        if (role === "admin") {
            window.location.href = "/admin/dashboard.html";
        } else if (role === "farm_manager") {
            window.location.href = "/farm-manager/dashboard.html";
        } else {
            window.location.href = "/client/dashboard.html";
        }
    }

    /**
     * Require authentication - redirect to login if not logged in
     */
    function requireAuth() {
        const session = getSession();
        if (!session) {
            window.location.href = "/index.html";
            return false;
        }
        if (session.mustChangePassword && !window.location.pathname.endsWith('/dashboard.html')) {
            redirectToDashboard(session.role);
            return false;
        }
        return true;
    }

    /**
     * Require Super Admin role (admin) - redirect if not super admin
     */
    function requireSuperAdmin() {
        if (!requireAuth()) return false;
        const session = getSession();
        if (session.role !== "admin") {
            redirectToDashboard(session.role);
            return false;
        }
        return true;
    }

    /**
     * Require Farm Manager role - redirect if not farm_manager
     */
    function requireFarmManager() {
        if (!requireAuth()) return false;
        const session = getSession();
        if (session.role !== "farm_manager") {
            redirectToDashboard(session.role);
            return false;
        }
        return true;
    }

    /**
     * Require admin role - redirect if not admin (kept for compatibility; same as requireSuperAdmin)
     */
    function requireAdmin() {
        return requireSuperAdmin();
    }

    /**
     * Record an authenticated user's activity in Firestore.
     */
    async function logActivity(action, extra) {
        const user = getSession();
        if (!user) return;

        await db.collection('activity_logs').add(Object.assign({
            userId: user.uid,
            user: user.username,
            action: action,
            timestamp: firebase.firestore.FieldValue.serverTimestamp(),
            status: 'success',
            email: user.email,
            role: user.role
        }, extra || {}));
    }

    /**
     * Login function - connects to Firebase
     * Accepts username OR email
     */
    async function login(usernameOrEmail, password, remember, expectedRole) {
        setLoading(true);

        try {
            let email = usernameOrEmail;

            // Check if input is a username (no @ sign)
            if (usernameOrEmail.indexOf('@') === -1) {
                console.log('Username detected, looking up email...');

                const usersSnapshot = await db.collection('users')
                    .where('username', '==', usernameOrEmail)
                    .limit(1)
                    .get();

                if (usersSnapshot.empty) {
                    throw new Error('Invalid username or password');
                }

                const userData = usersSnapshot.docs[0].data();
                email = userData.email;
                console.log('Found email:', email);
            }

            // Match Firebase's persistence to the Remember me choice.
            await firebaseAuth.setPersistence(
                remember
                    ? firebase.auth.Auth.Persistence.LOCAL
                    : firebase.auth.Auth.Persistence.SESSION
            );

            // Now sign in with email and password
            const userCredential = await firebaseAuth.signInWithEmailAndPassword(email, password);
            const firebaseUser = userCredential.user;

            // Get user data from Firestore
            const userDoc = await db.collection("users").doc(firebaseUser.uid).get();

            if (!userDoc.exists) {
                throw new Error("User data not found in database");
            }

            const userData = userDoc.data();

            // Reject accounts that do not match the selected login role.
            if (userData.role !== expectedRole) {
                sessionStorage.removeItem(SESSION_KEY);
                localStorage.removeItem(REMEMBER_KEY);

                try {
                    await firebaseAuth.signOut();
                } catch (signOutError) {
                    console.error("Could not sign out after role mismatch:", signOutError);
                }

                const roleError = new Error("Invalid credentials for this login type");
                roleError.code = "auth/role-mismatch";
                throw roleError;
            }

            // Check if account is disabled
            if (userData.status === "disabled") {
                await firebaseAuth.signOut();
                throw new Error("Your account has been disabled. Please contact an administrator.");
            }

            // Prepare user data for session
            const user = {
                uid: firebaseUser.uid,
                email: userData.email,
                fullName: userData.fullName,
                username: userData.username,
                role: userData.role,
                permissions: userData.permissions || []
            };

            // Save session
            if (user.role === 'client' || user.role === 'farm_manager') {
                const recovery = await recoveryRequest('/api/auth/password-recovery/session', {}, 'POST');
                user.mustChangePassword = recovery.mustChangePassword;
            }
            saveSession(user, remember);

            if (user.mustChangePassword) {
                redirectToDashboard(user.role);
                return;
            }

            // Managed-role sign-ins are logged and notified once by the authenticated backend.
            if (user.role === 'admin') try {
                await Promise.all([
                    db.collection("users").doc(firebaseUser.uid).update({
                        lastLogin: firebase.firestore.FieldValue.serverTimestamp()
                    }),
                    db.collection('activity_logs').add({
                        userId: user.uid,
                        user: user.username,
                        action: 'login',
                        timestamp: firebase.firestore.FieldValue.serverTimestamp(),
                        status: 'success',
                        email: user.email,
                        role: user.role
                    }),
                ]);
                console.log('✅ Login activity logged to Firestore');
            } catch (logError) {
                console.error('Failed to log activity:', logError);
            }

            // Redirect based on role
            setTimeout(function () {
                redirectToDashboard(user.role);
            }, 500);

        } catch (error) {
            setLoading(false);

            if (error.code && error.code.startsWith('recovery/')) {
                await firebaseAuth.signOut();
                sessionStorage.removeItem(SESSION_KEY);
                localStorage.removeItem(REMEMBER_KEY);
                showError(error.message);
                return;
            }

            // ⭐ LOG FAILED LOGIN ATTEMPT ⭐
            // Track attempts in sessionStorage — no Firestore read needed
            var attemptKey = 'failed_attempts_' + usernameOrEmail;
            var attempts = parseInt(sessionStorage.getItem(attemptKey) || '0') + 1;
            sessionStorage.setItem(attemptKey, attempts);
            console.log('Failed attempts for ' + usernameOrEmail + ':', attempts);

            // Activity log and alert write are independent — run in parallel
            try {
                await Promise.all([
                    db.collection('activity_logs').add({
                        user: usernameOrEmail,
                        action: 'login_failed',
                        timestamp: firebase.firestore.FieldValue.serverTimestamp(),
                        status: 'error',
                        email: usernameOrEmail,
                        role: 'unknown',
                        details: 'Failed login attempt — ' + (error.code || 'unknown'),
                        device: navigator.userAgent || 'Unknown device',
                        errorCode: error.code || 'unknown'
                    }),
                    db.collection('alerts').add({
                        alertId: 'alert_' + Date.now(),
                        severity: attempts >= 3 ? 'critical' : 'warning',
                        type: 'Failed Login',
                        title: attempts >= 3 ? 'Multiple Failed Login Attempts' : 'Failed Login Attempt',
                        user: usernameOrEmail,
                        timestamp: firebase.firestore.FieldValue.serverTimestamp(),
                        resolved: false,
                        details: attempts >= 3
                            ? attempts + ' failed login attempts detected'
                            : 'Invalid login credentials provided',
                        device: navigator.userAgent
                    }),
                ]);
                console.log('❌ Failed login attempt logged');
            } catch (logError) {
                console.error('Could not log failed attempt:', logError);
            }

            // Handle specific Firebase errors
            let errorMessage = "Login failed. Please try again.";

            if (error.code === "auth/role-mismatch") {
                errorMessage = "Invalid credentials for this login type";
            } else if (error.code === "auth/user-not-found" ||
                error.code === "auth/wrong-password" ||
                error.code === "auth/invalid-login-credentials") {
                errorMessage = "Invalid username or password. Please try again.";
            } else if (error.code === "auth/too-many-requests") {
                errorMessage = "Too many failed attempts. Please try again later.";
            } else if (error.code === "auth/network-request-failed") {
                errorMessage = "Network error. Please check your connection";
            } else if (error.message) {
                errorMessage = error.message;
            }

            showError(errorMessage);
            console.error("Login error:", error);
        }
    }

    async function requestPasswordReset(email) {
        return (await recoveryRequest('/api/auth/password-reset', {email: email})).message;
    }

    function firebaseUserReady() {
        return new Promise(function (resolve) {
            const stop = firebaseAuth.onAuthStateChanged(function (user) { stop(); resolve(user); });
        });
    }

    let configReady;
    async function recoveryRequest(path, body, method) {
        if (window.PINEVISION_API_BASE === undefined) {
            if (!configReady) configReady = new Promise(function (resolve, reject) {
                const script = document.createElement('script');
                script.src = '/js/backend-config.js';
                script.onload = resolve;
                script.onerror = () => reject(new Error('Could not load backend configuration.'));
                document.head.appendChild(script);
            });
            try { await configReady; }
            catch (error) { error.code = 'recovery/configuration'; throw error; }
        }
        const headers = {'Content-Type': 'application/json'};
        if (path !== '/api/auth/password-reset') {
            const user = await firebaseUserReady();
            if (!user) {
                const error = new Error('Please sign in again.'); error.code = 'recovery/unauthenticated'; throw error;
            }
            headers.Authorization = 'Bearer ' + await user.getIdToken();
        }
        let response;
        try {
            response = await fetch((window.PINEVISION_API_BASE || '') + path, {
                method: method || 'POST', headers, body: body == null ? undefined : JSON.stringify(body)
            });
        } catch (cause) {
            const error = new Error('Cannot reach the backend. For local testing, start Flask and open http://localhost:5000.');
            error.code = 'recovery/unreachable'; throw error;
        }
        const result = await response.json().catch(() => ({error: 'The password recovery API is unavailable. Restart the updated Flask backend.'}));
        if (!response.ok) {
            const error = new Error(result.error || 'Password recovery is temporarily unavailable.');
            error.code = 'recovery/' + (result.code || response.status); throw error;
        }
        return result;
    }

    function updateRecoverySession(required) {
        const session = getSession();
        if (session) saveSession(Object.assign(session, {mustChangePassword: required}), !!localStorage.getItem(REMEMBER_KEY));
    }

    let recoveryUiReady;
    async function enforcePasswordRecovery() {
        const session = getSession();
        if (!session || !['client', 'farm_manager'].includes(session.role)) return true;
        const shell = Array.from(document.body.children).filter(el => el.tagName !== 'SCRIPT');
        const inertValues = shell.map(el => el.inert);
        shell.forEach(el => { el.inert = true; });
        let allowed = false;
        try {
            if (!recoveryUiReady) recoveryUiReady = new Promise(function (resolve, reject) {
                const script = document.createElement('script');
                script.src = '/js/password-recovery.js';
                script.onload = resolve;
                script.onerror = () => reject(new Error('Could not load password recovery. Please reload.'));
                document.body.appendChild(script);
            });
            await recoveryUiReady;
            allowed = await window.passwordRecovery.initialize();
            return allowed;
        } catch (error) {
            const panel = document.createElement('div');
            panel.className = 'modal d-block';
            panel.setAttribute('role', 'alert');
            const content = document.createElement('div'); content.className = 'modal-dialog modal-dialog-centered';
            const message = document.createElement('div'); message.className = 'modal-content p-4';
            message.textContent = 'Could not load password recovery. Reload the page before continuing.';
            const retry = document.createElement('button'); retry.className = 'btn btn-primary mt-3';
            retry.textContent = 'Reload'; retry.onclick = () => location.reload();
            message.appendChild(retry); content.appendChild(message); panel.appendChild(content); document.body.appendChild(panel);
            return false;
        } finally {
            if (allowed) shell.forEach((el, i) => { el.inert = inertValues[i]; });
        }
    }

    async function authenticatedFetch(url, options) {
        const user = await firebaseUserReady();
        if (!user) throw new Error('Please sign in again.');
        const headers = new Headers(options && options.headers);
        headers.set('Authorization', 'Bearer ' + await user.getIdToken());
        return fetch(url, Object.assign({}, options, {headers}));
    }

    /**
     * Logout function
     */
    async function logout() {
        // Clear cached Firestore data before signing out so a subsequent
        // login as a different user never sees the previous user's data.
        if (window.pvCache) window.pvCache.invalidateAll();
        try {
            try {
                await logActivity('logout');
                console.log('Logout activity logged to Firestore');
            } catch (logError) {
                console.error('Failed to log logout activity:', logError);
            }

            await firebaseAuth.signOut();
            sessionStorage.removeItem(SESSION_KEY);
            localStorage.removeItem(REMEMBER_KEY);
            window.location.href = "/index.html";
        } catch (error) {
            console.error("Logout error:", error);
            // Force logout even if Firebase fails
            sessionStorage.removeItem(SESSION_KEY);
            localStorage.removeItem(REMEMBER_KEY);
            window.location.href = "/index.html";
        }
    }

    /**
     * Get current user info
     */
    function getCurrentUser() {
        return getSession();
    }

    function confirmLogout() {
        const MODAL_ID = 'pv-logout-modal';
        if (!document.getElementById(MODAL_ID)) {
            const modal = document.createElement('div');
            modal.id = MODAL_ID;
            modal.style.cssText = 'display:none;position:fixed;inset:0;z-index:9999;align-items:center;justify-content:center;';
            modal.innerHTML =
                '<div onclick="auth.closeLogoutModal()" style="position:absolute;inset:0;background:rgba(0,0,0,0.45);backdrop-filter:blur(2px);"></div>' +
                '<div style="position:relative;background:var(--color-background-primary);border:1px solid var(--color-border-secondary);border-radius:var(--radius-lg);padding:var(--space-2xl);width:360px;max-width:90vw;box-shadow:var(--shadow-md);text-align:center;">' +
                    '<div style="width:48px;height:48px;border-radius:50%;background:var(--red-bg);display:flex;align-items:center;justify-content:center;margin:0 auto var(--space-lg);">' +
                        '<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="var(--red)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>' +
                    '</div>' +
                    '<h3 style="font-size:var(--font-size-lg);font-weight:var(--font-weight-semibold);color:var(--color-text-primary);margin-bottom:var(--space-sm);">Confirm Logout</h3>' +
                    '<p style="font-size:var(--font-size-sm);color:var(--color-text-secondary);margin-bottom:var(--space-xl);">Are you sure you want to log out of your session?</p>' +
                    '<div style="display:flex;gap:var(--space-md);justify-content:center;">' +
                        '<button onclick="auth.closeLogoutModal()" class="btn btn-secondary" style="flex:1;"><svg class="btn-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="m18 6-12 12M6 6l12 12"/></svg> Cancel</button>' +
                        '<button onclick="auth.logout()" class="btn btn-danger" style="flex:1;background:var(--red-mid);color:#fff;border-color:var(--red-mid);"><svg class="btn-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="m20 6-11 11-5-5"/></svg> Yes, Logout</button>' +
                    '</div>' +
                '</div>';
            document.body.appendChild(modal);
        }
        const modal = document.getElementById(MODAL_ID);
        modal.style.display = 'flex';
        document.body.style.overflow = 'hidden';
    }

    function closeLogoutModal() {
        const modal = document.getElementById('pv-logout-modal');
        if (modal) {
            modal.style.display = 'none';
            document.body.style.overflow = '';
        }
    }

    async function getManagedActivitySnapshot(limit, sessions = false) {
        const response = await recoveryRequest('/api/fm/activity-logs?limit=' + limit + (sessions ? '&sessions=1' : ''), null, 'GET');
        const docs = response.logs.map(entry => ({
            id: entry.id,
            data: () => ({...entry, timestamp: entry.timestamp ? {toDate: () => new Date(entry.timestamp)} : null})
        }));
        return {docs, empty: docs.length === 0, size: docs.length, forEach: callback => docs.forEach(callback)};
    }

    // Public API
    return {
        login: login,
        requestPasswordReset: requestPasswordReset,
        recoveryRequest: recoveryRequest,
        getManagedActivitySnapshot: getManagedActivitySnapshot,
        enforcePasswordRecovery: enforcePasswordRecovery,
        updateRecoverySession: updateRecoverySession,
        authenticatedFetch: authenticatedFetch,
        logout: logout,
        confirmLogout: confirmLogout,
        closeLogoutModal: closeLogoutModal,
        requireAuth: requireAuth,
        requireAdmin: requireAdmin,
        requireSuperAdmin: requireSuperAdmin,
        requireFarmManager: requireFarmManager,
        checkExistingSession: checkExistingSession,
        getCurrentUser: getCurrentUser,
        getSession: getSession,
        checkAuth: requireAuth,
    };
})();
