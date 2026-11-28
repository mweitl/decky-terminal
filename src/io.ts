import { call } from "@decky/api";

// Terminal input/output bypasses Decky: Decky logs every call() argument and
// every event verbatim into Steam's log files. The backend runs a WebSocket
// server on 127.0.0.1; its secret travels as the WebSocket subprotocol.

interface Endpoint {
  port: number;
  protocol: string;
}

const CLOSE_NOT_FOUND = 4404;
const MAX_QUEUE = 1000;

let endpointPromise: Promise<Endpoint | null> | null = null;

function getEndpoint(refresh: boolean): Promise<Endpoint | null> {
  if (!endpointPromise || refresh) {
    endpointPromise = call<[], Endpoint | null>("get_io_endpoint").catch(() => null);
  }
  return endpointPromise;
}

export type SocketStatus = "open" | "reconnecting" | "gone";

export class TerminalSocket {
  private ws: WebSocket | null = null;
  private queue: (string | Uint8Array)[] = [];
  private size: [number, number] | null = null;
  private disposed = false;
  private retries = 0;
  private timer: ReturnType<typeof setTimeout> | null = null;

  constructor(
    private readonly id: string,
    private readonly onOutput: (data: string) => void,
    private readonly onStatus: (status: SocketStatus) => void = () => {},
  ) {}

  async connect(refresh = false) {
    if (this.disposed) return;
    const endpoint = await getEndpoint(refresh);
    if (this.disposed) return;
    if (!endpoint?.port) {
      this.scheduleReconnect();
      return;
    }

    const ws = new WebSocket(
      `ws://127.0.0.1:${endpoint.port}/terminal/${encodeURIComponent(this.id)}`,
      [endpoint.protocol],
    );
    ws.binaryType = "arraybuffer";
    this.ws = ws;

    ws.onopen = () => {
      if (this.ws !== ws) return;
      this.retries = 0;
      if (this.size) ws.send(JSON.stringify({ r: this.size }));
      ws.send(JSON.stringify({ refresh: true }));
      for (const message of this.queue) ws.send(message);
      this.queue = [];
      this.onStatus("open");
    };
    ws.onmessage = (ev) => {
      if (typeof ev.data === "string") this.onOutput(ev.data);
    };
    ws.onclose = (ev) => {
      if (this.ws !== ws) return;
      this.ws = null;
      if (this.disposed) return;
      if (ev.code === CLOSE_NOT_FOUND) {
        this.onStatus("gone");
        return;
      }
      // plugin restarted (new port/secret) or connection lost
      this.onStatus("reconnecting");
      this.scheduleReconnect();
    };
  }

  private scheduleReconnect() {
    if (this.disposed || this.timer) return;
    const delay = Math.min(5000, 300 * 2 ** this.retries++);
    this.timer = setTimeout(() => {
      this.timer = null;
      this.connect(true);
    }, delay);
  }

  private send(message: string | Uint8Array) {
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(message);
    } else if (this.queue.length < MAX_QUEUE) {
      this.queue.push(message);
    }
  }

  input(data: string) {
    this.send(JSON.stringify({ i: data }));
  }

  // xterm's onBinary: one char per byte (e.g. X10 mouse reports)
  binary(data: string) {
    this.send(Uint8Array.from(data, (c) => c.charCodeAt(0) & 0xff));
  }

  resize(rows: number, cols: number) {
    this.size = [rows, cols];
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ r: this.size }));
    }
  }

  dispose() {
    this.disposed = true;
    if (this.timer) clearTimeout(this.timer);
    this.ws?.close();
    this.ws = null;
    this.queue = [];
  }
}
