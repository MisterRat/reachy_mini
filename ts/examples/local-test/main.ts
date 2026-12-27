/**
 * Local connection test page: connects straight to a robot (or the sim) on
 * your network through its own signalling server — no account, no cloud.
 * Build: see README.md in this folder.
 */
import { ReachyMini, localSignalingUrl } from '../../reachy-mini-sdk.js';

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const logEl = $('log');
const log = (msg: string) => {
    logEl.textContent = `${new Date().toLocaleTimeString()}  ${msg}\n` + logEl.textContent;
};

let robot: ReachyMini | null = null;

function setStatus(text: string, ok = false) {
    const el = $('status');
    el.textContent = text;
    el.className = ok ? 'ok' : '';
}

async function connect() {
    const host = ($('host') as HTMLInputElement).value.trim() || 'localhost';
    localStorage.setItem('reachy-host', host);
    robot?.disconnect();
    robot = new ReachyMini({ signalingUrl: localSignalingUrl(host), appName: 'local-test' });
    robot.attachVideo($('video'));
    robot.addEventListener('state', () => {
        const s = robot!.robotState;
        $('state').textContent = JSON.stringify(
            { motor_mode: s.motor_mode, antennas: s.antennas, body_yaw: s.body_yaw }, null, 1);
    });
    robot.addEventListener('disconnected', () => setStatus('Disconnected'));
    robot.addEventListener('sessionStopped', () => setStatus('Session stopped'));
    setStatus(`Connecting to ${localSignalingUrl(host)} …`);
    try {
        const r = await robot.autoConnect();
        setStatus(`Connected to ${r.robotName ?? r.robotId} — daemon ${await robot.getVersion() ?? '?'}`, true);
        log('streaming');
    } catch (e) {
        setStatus(`Failed: ${(e as Error).message}`);
        log(String(e));
    }
}

function sendPose() {
    if (!robot) return;
    const v = (id: string) => Number(($(id) as HTMLInputElement).value);
    robot.setHeadRpyDeg(v('roll'), v('pitch'), v('yaw'));
    robot.setAntennasDeg(v('antR'), v('antL'));
    robot.setBodyYawDeg(v('body'));
}

($('host') as HTMLInputElement).value = localStorage.getItem('reachy-host') || 'localhost';
$('connect').addEventListener('click', () => void connect());
$('disconnect').addEventListener('click', () => { robot?.disconnect(); setStatus('Disconnected'); });
$('wake').addEventListener('click', () => void robot?.wakeUp().then(() => log('awake'), (e) => log(String(e))));
$('sleep').addEventListener('click', () => void robot?.gotoSleep().then(() => log('asleep'), (e) => log(String(e))));
$('center').addEventListener('click', () => {
    for (const id of ['roll', 'pitch', 'yaw', 'antR', 'antL', 'body']) ($(id) as HTMLInputElement).value = '0';
    sendPose();
});
for (const id of ['roll', 'pitch', 'yaw', 'antR', 'antL', 'body']) $(id).addEventListener('input', sendPose);
