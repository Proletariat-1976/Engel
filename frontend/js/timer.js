// Anti-idle Time-to-First-Keystroke (TTFK) and active typing duration tracker.
// Automatically pauses on window blur, visibilitychange, or idle timeout.
// Slowness or idling NEVER downgrades a correct recall!

export class AntiIdleTimer {
  constructor(idleTimeoutSec = 15, onStateChange = null) {
    this.idleTimeoutMs = Math.max(5, idleTimeoutSec) * 1000;
    this.onStateChange = onStateChange;
    this._running = false;
    this._paused = false;
    this._wasIdle = false;
    this._activeAccumMs = 0;
    this._segmentStart = 0;
    this._ttfkMs = null;
    this._idleHandle = null;

    this._onBlur = () => this.pause(true);
    this._onFocus = () => this.resume();
    this._onVisChange = () => {
      if (document.hidden) this.pause(true);
      else if (document.hasFocus()) this.resume();
    };
  }

  start(idleTimeoutSec = null) {
    this.stop();
    if (idleTimeoutSec) {
      this.idleTimeoutMs = Math.max(5, idleTimeoutSec) * 1000;
    }
    this._running = true;
    this._paused = document.hidden || !document.hasFocus();
    this._wasIdle = this._paused;
    this._activeAccumMs = 0;
    this._ttfkMs = null;
    this._segmentStart = performance.now();

    window.addEventListener("blur", this._onBlur);
    window.addEventListener("focus", this._onFocus);
    document.addEventListener("visibilitychange", this._onVisChange);

    if (!this._paused) {
      this._armIdleWatch();
    }
    this._emit();
  }

  _armIdleWatch() {
    if (this._idleHandle) clearTimeout(this._idleHandle);
    this._idleHandle = setTimeout(() => {
      if (this._running && !this._paused) {
        this.pause(true);
      }
    }, this.idleTimeoutMs);
  }

  recordKeystroke() {
    if (!this._running) return;
    if (this._paused) {
      this.resume();
    }
    const elapsed = this.getActiveDurationMs();
    if (this._ttfkMs === null) {
      this._ttfkMs = elapsed;
    }
    this._armIdleWatch();
  }

  pause(markIdle = true) {
    if (!this._running || this._paused) return;
    this._activeAccumMs += Math.max(0, performance.now() - this._segmentStart);
    this._paused = true;
    if (markIdle) this._wasIdle = true;
    if (this._idleHandle) {
      clearTimeout(this._idleHandle);
      this._idleHandle = null;
    }
    this._emit();
  }

  resume() {
    if (!this._running || !this._paused) return;
    this._paused = false;
    this._segmentStart = performance.now();
    this._armIdleWatch();
    this._emit();
  }

  getActiveDurationMs() {
    if (!this._running) return Math.round(this._activeAccumMs);
    if (this._paused) return Math.round(this._activeAccumMs);
    return Math.round(this._activeAccumMs + Math.max(0, performance.now() - this._segmentStart));
  }

  snapshot() {
    return {
      ttfk_ms: this._ttfkMs !== null ? Math.round(this._ttfkMs) : null,
      active_duration_ms: this.getActiveDurationMs(),
      was_idle: this._wasIdle,
      paused: this._paused,
    };
  }

  stop() {
    if (this._running && !this._paused) {
      this._activeAccumMs += Math.max(0, performance.now() - this._segmentStart);
    }
    this._running = false;
    this._paused = false;
    if (this._idleHandle) {
      clearTimeout(this._idleHandle);
      this._idleHandle = null;
    }
    window.removeEventListener("blur", this._onBlur);
    window.removeEventListener("focus", this._onFocus);
    document.removeEventListener("visibilitychange", this._onVisChange);
  }

  _emit() {
    if (this.onStateChange) {
      this.onStateChange({ paused: this._paused, wasIdle: this._wasIdle });
    }
  }
}
