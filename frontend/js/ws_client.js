/**
 * Client WebSocket léger avec reconnexion automatique vers /ws/live.
 */
class OsuCoachSocket {
  constructor({ onLive, onReport, onConnectionChange }) {
    this.onLive = onLive || (() => {});
    this.onReport = onReport || (() => {});
    this.onConnectionChange = onConnectionChange || (() => {});
    this.ws = null;
    this.retryMs = 800;
    this._closed = false;
    this.connect();
  }

  connect() {
    if (this._closed) return;
    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const url = `${proto}//${window.location.host}/ws/live`;

    try {
      this.ws = new WebSocket(url);
    } catch {
      this._scheduleReconnect();
      return;
    }

    this.ws.onopen = () => {
      this.retryMs = 800;
      this.onConnectionChange(true);
    };

    this.ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "live") {
          this.onLive(msg.data);
        } else if (msg.type === "report") {
          this.onReport(msg.data);
        }
      } catch {
        // Ignore malformed frame
      }
    };

    this.ws.onclose = () => {
      this.onConnectionChange(false);
      this._scheduleReconnect();
    };

    this.ws.onerror = () => {
      try { this.ws.close(); } catch {}
    };
  }

  _scheduleReconnect() {
    if (this._closed) return;
    setTimeout(() => this.connect(), this.retryMs);
    this.retryMs = Math.min(4000, Math.round(this.retryMs * 1.4));
  }
}

window.OsuCoachSocket = OsuCoachSocket;
