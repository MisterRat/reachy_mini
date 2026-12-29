/**
 * Local mode: the SDK talks to the robot's own GStreamer signalling server
 * over one WebSocket (no central relay, no token, no fetch).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { LocalSignaling, isLocalSignalingUrl, localSignalingUrl } from './local-signaling.js';
import { ReachyMini } from './reachy-mini.js';

/** Minimal in-memory stand-in for the GStreamer signalling server. */
class FakeServerSocket {
    static instances: FakeServerSocket[] = [];
    readyState = 0;
    sent: Array<Record<string, unknown>> = [];
    onmessage: ((ev: { data: string }) => void) | null = null;
    onerror: (() => void) | null = null;
    onclose: ((ev: { code: number; reason: string }) => void) | null = null;
    producers = [{ id: 'robot-1', meta: { name: 'reachymini' } }];

    constructor(public url: string) {
        FakeServerSocket.instances.push(this);
        setTimeout(() => {
            this.readyState = 1;
            this.push({ type: 'welcome', peerId: 'me' });
        }, 0);
    }

    push(msg: Record<string, unknown>): void {
        this.onmessage?.({ data: JSON.stringify(msg) });
    }

    send(raw: string): void {
        const msg = JSON.parse(raw) as Record<string, unknown>;
        this.sent.push(msg);
        setTimeout(() => {
            if (msg.type === 'list') this.push({ type: 'list', producers: this.producers });
            if (msg.type === 'startSession') {
                if (msg.peerId === 'missing') this.push({ type: 'error', details: 'No producer with ID missing' });
                else this.push({ type: 'sessionStarted', peerId: msg.peerId, sessionId: 'session-1' });
            }
        }, 0);
    }

    close(code = 1000, reason = ''): void {
        if (this.readyState === 3) return;
        this.readyState = 3;
        this.onclose?.({ code, reason });
    }
}

beforeEach(() => {
    FakeServerSocket.instances = [];
    vi.stubGlobal('WebSocket', FakeServerSocket);
    vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('local mode must not use fetch'); }));
});

afterEach(() => {
    vi.unstubAllGlobals();
});

describe('url helpers', () => {
    it('detects local urls', () => {
        expect(isLocalSignalingUrl('ws://192.168.1.50:8443')).toBe(true);
        expect(isLocalSignalingUrl('wss://robot.local')).toBe(true);
        expect(isLocalSignalingUrl('https://pollen-robotics-reachy-mini-central.hf.space')).toBe(false);
        expect(isLocalSignalingUrl(undefined)).toBe(false);
    });

    it('builds local urls from a host', () => {
        expect(localSignalingUrl('192.168.1.50')).toBe('ws://192.168.1.50:8443');
        expect(localSignalingUrl('reachy-mini.local:9000')).toBe('ws://reachy-mini.local:9000');
        expect(localSignalingUrl('http://10.0.0.5/')).toBe('ws://10.0.0.5:8443');
    });
});

describe('LocalSignaling', () => {
    it('resolves list and startSession with their replies', async () => {
        const seen: string[] = [];
        const sig = new LocalSignaling('ws://x:8443', (m) => seen.push(String(m.type)), () => {});
        expect(await sig.open(1000)).toBe('me');
        const list = await sig.send({ type: 'list' });
        expect(list?.producers).toEqual([{ id: 'robot-1', meta: { name: 'reachymini' } }]);
        const started = await sig.send({ type: 'startSession', peerId: 'robot-1' });
        expect(started?.sessionId).toBe('session-1');
        const err = await sig.send({ type: 'startSession', peerId: 'missing' });
        expect(err?.type).toBe('error');
        expect(err?.message).toBe('No producer with ID missing');
        expect(seen).toEqual(['welcome', 'list', 'sessionStarted', 'error']);
    });

    it('strips the central-only reason from endSession', async () => {
        const sig = new LocalSignaling('ws://x:8443', () => {}, () => {});
        await sig.open(1000);
        await sig.send({ type: 'endSession', sessionId: 's', reason: 'client_stop' });
        expect(FakeServerSocket.instances[0]!.sent.at(-1)).toEqual({ type: 'endSession', sessionId: 's' });
    });

    it('returns null when not open and when the socket closes mid-request', async () => {
        const sig = new LocalSignaling('ws://x:8443', () => {}, () => {});
        expect(await sig.send({ type: 'list' })).toBeNull();
        await sig.open(1000);
        const sock = FakeServerSocket.instances[0]!;
        sock.send = () => {}; // server never answers
        const pending = sig.send({ type: 'list' });
        sock.close(1006, 'gone');
        expect(await pending).toBeNull();
    });

    it('reports an unexpected close, but not its own', async () => {
        const onClose = vi.fn();
        const a = new LocalSignaling('ws://x:8443', () => {}, onClose);
        await a.open(1000);
        FakeServerSocket.instances[0]!.close(1006, 'robot rebooted');
        expect(onClose).toHaveBeenCalledWith('robot rebooted');

        const onClose2 = vi.fn();
        const b = new LocalSignaling('ws://x:8443', () => {}, onClose2);
        await b.open(1000);
        b.close();
        expect(onClose2).not.toHaveBeenCalled();
    });

    it('rejects when no welcome arrives', async () => {
        class Silent extends FakeServerSocket {
            constructor(url: string) {
                super(url);
                this.push = () => {};
            }
        }
        const sig = new LocalSignaling('ws://x:8443', () => {}, () => {}, Silent as unknown as typeof WebSocket);
        await expect(sig.open(20)).rejects.toThrow(/no welcome/);
    });
});

describe('ReachyMini in local mode', () => {
    it('connects without a token, registers as listener and lists robots', async () => {
        const robot = new ReachyMini({ signalingUrl: 'ws://robot:8443', appName: 'test' });
        expect(robot.isLocal).toBe(true);
        expect(robot.isAuthenticated).toBe(true);
        const connected = vi.fn();
        robot.addEventListener('connected', connected);

        await robot.connect();

        const sock = FakeServerSocket.instances[0]!;
        expect(sock.url).toBe('ws://robot:8443');
        expect(sock.sent.map((m) => m.type)).toEqual(['setPeerStatus', 'list']);
        expect(sock.sent[0]).toMatchObject({ roles: ['listener'], meta: { name: 'test' } });
        expect(robot.robots).toEqual([{ id: 'robot-1', meta: { name: 'reachymini' } }]);
        expect(connected).toHaveBeenCalledTimes(1);
        expect(fetch).not.toHaveBeenCalled();

        robot.disconnect();
        expect(sock.readyState).toBe(3);
    });

    it('re-lists when a producer appears', async () => {
        const robot = new ReachyMini({ signalingUrl: 'ws://robot:8443' });
        await robot.connect();
        const sock = FakeServerSocket.instances[0]!;
        sock.producers = [...sock.producers, { id: 'robot-2', meta: { name: 'reachymini' } }];
        sock.push({ type: 'peerStatusChanged', peerId: 'robot-2', roles: ['producer'], meta: { name: 'reachymini' } });
        await vi.waitFor(() => expect(robot.robots).toHaveLength(2));
        robot.disconnect();
    });

    it('uses no public STUN server by default', () => {
        const robot = new ReachyMini({ signalingUrl: 'ws://robot:8443' }) as unknown as { _iceServers: unknown[] };
        expect(robot._iceServers).toEqual([]);
        const cloud = new ReachyMini() as unknown as { _iceServers: unknown[] };
        expect(cloud._iceServers).toEqual([{ urls: 'stun:stun.l.google.com:19302' }]);
    });

    it('reports disconnected when the robot drops the socket while idle', async () => {
        const robot = new ReachyMini({ signalingUrl: 'ws://robot:8443' });
        await robot.connect();
        const disconnected = vi.fn();
        robot.addEventListener('disconnected', disconnected);
        FakeServerSocket.instances[0]!.close(1006, 'robot rebooted');
        expect(disconnected).toHaveBeenCalledTimes(1);
        expect(robot.state).toBe('disconnected');
    });
});

describe('access token', () => {
    it('adds the token to the signalling url', async () => {
        const robot = new ReachyMini({ signalingUrl: 'ws://robot:8443', token: 'abc/+=' });
        await robot.connect();
        const url = new URL(FakeServerSocket.instances[0]!.url);
        expect(url.searchParams.get('token')).toBe('abc/+=');
        expect(url.host).toBe('robot:8443');
        robot.disconnect();
    });

    it('is ignored for the hosted relay', () => {
        const robot = new ReachyMini({ token: 'abc' }) as unknown as { _signalingUrl: string };
        expect(robot._signalingUrl).not.toContain('token');
    });

    it('withAccessToken replaces an existing token', async () => {
        const { withAccessToken } = await import('./local-signaling.js');
        expect(withAccessToken('ws://r:8443/?token=old', 'new')).toBe('ws://r:8443/?token=new');
    });
});
