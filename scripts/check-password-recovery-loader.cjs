/* Offline regression check for the dynamically loaded password-recovery gate. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../frontend/js/auth.js'), 'utf8');

function environment(role) {
    const shell = {tagName: 'MAIN', inert: false};
    const body = {children: [shell], appendChild(element) { this.children.push(element); }};
    const createElement = tag => ({
        tagName: tag.toUpperCase(), children: [], setAttribute() {},
        appendChild(element) { this.children.push(element); }
    });
    const session = JSON.stringify({uid: 'offline-loader-check', role});
    const firebaseAuth = {};
    const context = {
        window: {location: {pathname: '/' + role + '/dashboard.html'}},
        document: {body, createElement},
        sessionStorage: {getItem: () => session}, localStorage: {getItem: () => null},
        firebase: {apps: [{}], auth: () => firebaseAuth, firestore: () => ({})}, console
    };
    vm.createContext(context);
    vm.runInContext(source, context);
    return {context, shell, body, firebaseAuth};
}

async function check() {
    for (const role of ['client', 'farm_manager']) {
        const {context, shell, body} = environment(role);
        const pending = context.auth.enforcePasswordRecovery();
        await Promise.resolve();
        assert.equal(shell.inert, true, 'page must lock while the script is loading');
        assert.equal(body.children.some(el => el.className === 'modal d-block'), false,
            'delayed script loading must not trigger the failure fallback');
        let releaseGate;
        context.window.passwordRecovery = {
            initialize: () => new Promise(resolve => { releaseGate = resolve; })
        };
        body.children.find(el => el.tagName === 'SCRIPT').onload();
        await Promise.resolve();
        assert.equal(typeof releaseGate, 'function', 'initialize only after script onload');
        assert.equal(shell.inert, true, 'page must stay locked until the gate allows access');
        releaseGate(true);
        assert.equal(await pending, true);
        assert.equal(shell.inert, false, 'completed gate must restore the page');
        context.window.passwordRecovery.initialize = async () => true;
        assert.equal(await context.auth.enforcePasswordRecovery(), true);
        assert.equal(body.children.filter(el => el.tagName === 'SCRIPT').length, 1,
            'subsequent calls must reuse the loaded script');
        console.log('Checked delayed loading and gate completion for:', role);
    }
    const failed = environment('farm_manager');
    const pendingFailure = failed.context.auth.enforcePasswordRecovery();
    failed.body.children.find(el => el.tagName === 'SCRIPT').onerror();
    assert.equal(await pendingFailure, false);
    assert.equal(failed.shell.inert, true, 'a failed script must not unlock transactions');
    assert.equal(failed.body.children.some(el => el.className === 'modal d-block'), true);
    console.log('Checked failed loading remains blocked with the reload fallback');
    const admin = environment('admin');
    assert.equal(await admin.context.auth.enforcePasswordRecovery(), true);
    assert.equal(admin.body.children.length, 1);
    console.log('Checked existing Super Admin initialization is unchanged');
    const managed = environment('farm_manager');
    managed.context.window.PINEVISION_API_BASE = '';
    managed.firebaseAuth.currentUser = {getIdToken: async () => 'offline-token'};
    managed.firebaseAuth.onAuthStateChanged = callback => {
        queueMicrotask(() => callback(managed.firebaseAuth.currentUser));
        return () => {};
    };
    let requested;
    managed.context.fetch = async (url, options) => {
        requested = {url, options};
        return {ok: true, json: async () => ({logs: [{id: 'own-log', userId: 'created-account', timestamp: '2026-12-10T12:00:00+00:00'}]})};
    };
    const snapshot = await managed.context.auth.getManagedActivitySnapshot(50, true);
    assert.equal(requested.url, '/api/fm/activity-logs?limit=50&sessions=1');
    assert.equal(requested.options.method, 'GET');
    assert.equal(requested.options.headers.Authorization, 'Bearer offline-token');
    assert.equal(snapshot.docs[0].data().timestamp.toDate().toISOString(), '2026-12-10T12:00:00.000Z');
    let rows = 0; snapshot.forEach(() => rows++);
    assert.equal(rows, 1);
    console.log('Checked authenticated managed-history requests and timestamp compatibility with all existing log views');
    console.log('Recovery loader checks completed without accounts, credentials or network requests.');
}

check().catch(error => { console.error(error); process.exitCode = 1; });
