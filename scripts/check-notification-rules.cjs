/* Local Firestore emulator only. No credentials, production writes or deployment. */
const assert = require('node:assert/strict');
const host = process.env.FIRESTORE_EMULATOR_HOST;
const project = 'demo-pinevision-notifications';
if (!host || !/^127\.0\.0\.1:\d+$/.test(host)) throw new Error('Local emulator required');
const base = `http://${host}/v1/projects/${project}/databases/(default)/documents/`;
const b64 = value => Buffer.from(JSON.stringify(value)).toString('base64url');
function emulatorIdentity(uid) {
    const now = Math.floor(Date.now() / 1000);
    return `${b64({alg:'none',typ:'JWT'})}.${b64({iss:`https://securetoken.google.com/${project}`,aud:project,sub:uid,user_id:uid,iat:now,exp:now+3600,auth_time:now,firebase:{sign_in_provider:'password'}})}.`;
}
function field(value) {
    if (typeof value === 'boolean') return {booleanValue:value};
    if (typeof value === 'number') return {integerValue:String(value)};
    if (Array.isArray(value)) return {arrayValue:{values:value.map(field)}};
    return {stringValue:value};
}
async function request(method, path, values, uid = 'owner') {
    return fetch(base + path, {
        method,
        headers:{Authorization:'Bearer ' + (uid === 'owner' ? 'owner' : emulatorIdentity(uid)), 'Content-Type':'application/json'},
        ...(values ? {body:JSON.stringify({fields:Object.fromEntries(Object.entries(values).map(([key,value])=>[key,field(value)]))})} : {})
    });
}
async function expect(status, method, path, values, uid) {
    const response = await request(method,path,values,uid);
    if (response.status !== status) throw new Error(`${method} ${path} as ${uid}: ${response.status}: ${await response.text()}`);
}
(async()=>{
    const users = {
        'manager-a':{role:'farm_manager'}, 'manager-b':{role:'farm_manager'},
        'operator-a':{role:'client',createdBy:'manager-a'},
        'operator-b':{role:'client',createdBy:'manager-b'},
        'legacy-user':{role:'client'}, 'admin':{role:'admin'}
    };
    for (const [uid,profile] of Object.entries(users)) await expect(200,'PATCH','users/'+uid,profile,'owner');
    for (const uid of ['operator-a','operator-b','legacy-user','manager-a','manager-b']) {
        await expect(200,'PATCH','activity_logs/'+uid,{userId:uid,action:'login'},'owner');
    }
    await expect(200,'GET','activity_logs/operator-a',null,'manager-a');
    await expect(403,'GET','activity_logs/operator-b',null,'manager-a');
    await expect(403,'GET','activity_logs/legacy-user',null,'manager-a');
    await expect(200,'GET','activity_logs/manager-a',null,'manager-a');
    await expect(403,'GET','activity_logs/manager-b',null,'manager-a');
    await expect(403,'GET','activity_logs',null,'manager-a');
    await expect(200,'GET','activity_logs/operator-a',null,'operator-a');
    await expect(403,'GET','activity_logs/operator-b',null,'operator-a');
    await expect(200,'GET','activity_logs/operator-b',null,'admin');
    console.log('Checked log ownership, unassigned accounts, broad-query denial and existing Super Admin access.');

    await expect(403,'PATCH','users/manager-a',{...users['manager-a'],role:'admin'},'manager-a');
    await expect(403,'PATCH','users/operator-b',{...users['operator-b'],createdBy:'manager-a'},'operator-b');
    await expect(403,'PATCH','users/forged',{role:'admin'},'manager-a');
    await expect(403,'DELETE','users/operator-b',null,'manager-a');
    console.log('Checked role escalation, ownership changes and raw account creation/deletion are denied.');

    const alert={userId:'operator-a',passwordRecoveryEvent:true,recipientIds:['operator-a','manager-a','manager-b'],resolved:false};
    await expect(200,'PATCH','alerts/old-broadcast',alert,'owner');
    await expect(200,'GET','alerts/old-broadcast',null,'operator-a');
    await expect(403,'GET','alerts/old-broadcast',null,'manager-a');
    await expect(403,'GET','alerts/old-broadcast',null,'manager-b');
    await expect(200,'GET','alerts/old-broadcast',null,'admin');
    await expect(403,'PATCH','alerts/old-broadcast',{...alert,resolved:true},'manager-b');
    await expect(403,'DELETE','alerts/old-broadcast',null,'manager-b');
    await expect(403,'PATCH','alerts/forged',alert,'operator-a');
    await expect(200,'PATCH','alerts/old-broadcast',{...alert,resolved:true},'operator-a');
    await expect(200,'PATCH','password_recovery/operator-a',{mustChangePassword:true,expiresAt:Math.floor(Date.now()/1000)+1200},'owner');
    await expect(200,'GET','alerts/old-broadcast',null,'operator-a');
    await expect(403,'GET','password_recovery/operator-a',null,'operator-a');
    console.log('Checked personal notifications, legacy broadcasts, recipient write isolation and visibility during the password gate.');
    console.log('Firestore emulator checks completed. No live Firebase project accessed.');
})().catch(error=>{console.error(error);process.exitCode=1;});
