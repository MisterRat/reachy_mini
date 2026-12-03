/**
 * Local (LAN-only) signaling: talk straight to the GStreamer WebRTC
 * signalling server that the robot's daemon runs on port 8443
 * (`webrtcsink` with `run-signalling-server`), instead of the hosted
 * central relay. No account, no token, no internet.
 *
 * The central relay forwards the GStreamer signalling protocol almost
 * verbatim (welcome / setPeerStatus / list / startSession / sessionStarted /
 * peer / endSession), so the SDK's message handling is unchanged. What
 * differs is the transport: one WebSocket, and replies arrive as ordinary
 * messages rather than as the HTTP response to `/send`. `send()` papers
 * over that by awaiting the matching reply for the two request types the
 * SDK reads a reply from (`list`, `startSession`).
 */

/** Shape of a signaling frame (structurally the same as the SDK's own). */
export interface SignalingMessage {
    type?: string;
    peerId?: string;
    sessionId?: string;
    message?: unknown;
    [key: string]: unknown;
}

/** `ws://` / `wss://` signaling URLs select local mode. */
export function isLocalSignalingUrl(url: string | undefined | null): boolean {
    return typeof url === 'string' && /^wss?:\/\//i.test(url.trim());
}

/** Default local signaling URL for a robot host (`robot.local`, an IP, ...). */
export function localSignalingUrl(host: string, port = 8443): string {
    const h = host.trim().replace(/^wss?:\/\//i, '').replace(/^https?:\/\//i, '').replace(/\/+$/, '');
    return /:\d+$/.test(h) && !h.endsWith(']') ? `ws://${h}` : `ws://${h}:${port}`;
}

/** `url` with the robot's access token added as `?token=` (replacing any existing one). */
export function withAccessToken(url: string, token: string): string {
    const u = new URL(url);
    u.searchParams.set('token', token);
    return u.toString();
}

/** `url` with any access token masked, for messages and logs. */
export function redactToken(url: string): string {
    try {
        const u = new URL(url);
        if (u.searchParams.has('token')) u.searchParams.set('token', '***');
        return u.toString();
    } catch {
        return url;
    }
}

/** Request type → reply types that settle it. */
const REPLIES: Record<string, string[]> = {
    list: ['list'],
    startSession: ['sessionStarted', 'error'],
};

const REPLY_TIMEOUT_MS = 8000;

interface Waiter {
    types: string[];
    resolve: (msg: SignalingMessage | null) => void;
    timer: ReturnType<typeof setTimeout>;
}

type WebSocketCtor = new (url: string) => WebSocket;

export class LocalSignaling {
    private _ws: WebSocket | null = null;
    private _waiters: Waiter[] = [];
    private _closed = false;

    constructor(
        private readonly _url: string,
        private readonly _onMessage: (msg: SignalingMessage) => void,
        private readonly _onClose: (reason: string) => void,
        private readonly _WebSocket: WebSocketCtor = globalThis.WebSocket,
    ) {}

    get isOpen(): boolean {
        return !!this._ws && this._ws.readyState === 1 /* OPEN */;
    }

    /** Connect and resolve with our peer id once the server's `welcome` arrives. */
    open(timeoutMs: number, signal?: AbortSignal): Promise<string> {
        return new Promise<string>((resolve, reject) => {
            let settled = false;
            const fail = (err: Error): void => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                this.close();
                reject(err);
            };
            const timer = setTimeout(
                () => fail(new Error(`signaling: no welcome from ${redactToken(this._url)}`)),
                timeoutMs,
            );
            if (signal) {
                if (signal.aborted) { fail(new DOMException('Aborted', 'AbortError')); return; }
                signal.addEventListener('abort', () => {
                    fail(new DOMException('Aborted', 'AbortError'));
                    this.close();
                }, { once: true });
            }

            let ws: WebSocket;
            try {
                ws = new this._WebSocket(this._url);
            } catch (e) {
                fail(e as Error);
                return;
            }
            this._ws = ws;

            ws.onmessage = (ev: MessageEvent) => {
                let msg: SignalingMessage;
                try {
                    msg = JSON.parse(typeof ev.data === 'string' ? ev.data : String(ev.data));
                } catch {
                    return; // malformed frame
                }
                if (!msg || typeof msg !== 'object') return;
                if (msg.type === 'error' && (msg as { details?: string }).details && !msg.message) {
                    msg.message = (msg as { details?: string }).details;
                }
                if (!settled && msg.type === 'welcome' && msg.peerId) {
                    settled = true;
                    clearTimeout(timer);
                    resolve(msg.peerId);
                }
                this._settleWaiters(msg);
                this._onMessage(msg);
            };
            ws.onerror = () => {
                if (!settled) {
                    const hasToken = new URL(this._url).searchParams.has('token');
                    fail(new Error(`signaling: cannot connect to ${redactToken(this._url)} `
                        + `(is the robot on and reachable?${hasToken
                            ? ' Is the access token right?'
                            : ' If it requires an access token, pass `token`.'})`));
                }
            };
            ws.onclose = (ev: CloseEvent) => {
                const wasOpen = settled;
                this._ws = null;
                this._flushWaiters();
                if (!settled) {
                    fail(new Error(`signaling: ${redactToken(this._url)} closed before welcome`));
                    return;
                }
                if (wasOpen && !this._closed) this._onClose(ev.reason || `closed (${ev.code})`);
            };
        });
    }

    /**
     * Send one signaling message. Resolves with the reply for `list` /
     * `startSession`, `{}` for fire-and-forget messages, and `null` when the
     * socket is not open (mirrors the central `/send` contract: never throws).
     */
    send(message: Record<string, unknown>): Promise<SignalingMessage | null> {
        if (!this.isOpen) return Promise.resolve(null);
        const type = String(message.type ?? '');
        // `reason` is a central-relay extension; the GStreamer server only
        // knows the session id.
        const wire = type === 'endSession'
            ? { type, sessionId: message.sessionId }
            : message;
        const replyTypes = REPLIES[type];
        const reply = replyTypes
            ? new Promise<SignalingMessage | null>((resolve) => {
                const timer = setTimeout(() => {
                    this._waiters = this._waiters.filter((w) => w.resolve !== resolve);
                    resolve(null);
                }, REPLY_TIMEOUT_MS);
                this._waiters.push({ types: replyTypes, resolve, timer });
            })
            : Promise.resolve({} as SignalingMessage);
        try {
            this._ws!.send(JSON.stringify(wire));
        } catch {
            this._flushWaiters();
            return Promise.resolve(null);
        }
        return reply;
    }

    close(): void {
        this._closed = true;
        this._flushWaiters();
        const ws = this._ws;
        this._ws = null;
        if (ws && (ws.readyState === 0 || ws.readyState === 1)) {
            try { ws.close(1000, 'client closing'); } catch { /* ignore */ }
        }
    }

    private _settleWaiters(msg: SignalingMessage): void {
        const type = msg.type ?? '';
        const idx = this._waiters.findIndex((w) => w.types.includes(type));
        if (idx < 0) return;
        const [w] = this._waiters.splice(idx, 1);
        clearTimeout(w!.timer);
        w!.resolve(msg);
    }

    private _flushWaiters(): void {
        const waiters = this._waiters;
        this._waiters = [];
        for (const w of waiters) {
            clearTimeout(w.timer);
            w.resolve(null);
        }
    }
}
