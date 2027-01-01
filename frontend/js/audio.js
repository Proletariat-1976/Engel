// Tactile Web Audio UI sound effects + zero-lag HTTP Range speech playback.
// Uses pure Web Audio synthesis for subtle mechanical key & verdict cues (zero external files).

import { api } from "./api.js";

// Keep a revealed paradigm in one cancellable clip, including repeated forms.
export function feedbackReading(reveal, wordButton = false) {
  const line = reveal.form_speech || (!wordButton && (reveal.sentence_filled || reveal.sentence));
  return line ? [line, 'sentence'] : [reveal.headword, 'word'];
}

export const audioGuide = 'docs/外部音频生成器下载与导入教程.md';

class SoundAndSpeechController {
  constructor() {
    this._ctx = null;
    this._player = new Audio();
    this._player.preload = "auto";
    this._playSeq = 0;
    this._currentUrl = "";
    this._desiredRate = 1.0;
    this._autoplayTimer = null;
    this.muted = false;
    this.sfxEnabled = true;
    this.sfxVolume = 0.35;
    this.autoplay = true;
    this.speed = 1.0;
    this.lastSpoken = null; // Only remember a URL after playback starts.
    this.onError = null;

    // Re-apply desired playbackRate after Chromium/WebView2 finishes loading a new src
    this._player.addEventListener("loadedmetadata", () => {
      try {
        this._player.defaultPlaybackRate = this._desiredRate;
        this._player.playbackRate = this._desiredRate;
      } catch {
        // ignore
      }
    });
  }

  configure(settings) {
    if (!settings) return;
    this.autoplay = settings.audio_autoplay ?? true;
    this.speed = Number(settings.audio_speed) || 1.0;
    this.sfxEnabled = settings.sfx_enabled ?? true;
    this.sfxVolume = Math.max(0, Math.min(1, Number(settings.sfx_volume ?? 0.35)));
    this._desiredRate = this.speed;
    this._player.defaultPlaybackRate = this.speed;
    this._player.playbackRate = this.speed;
  }

  setStatus() {}

  voicePicker() {
    return "";
  }

  initReadingControls() {}

  bindRead(button, lang, text, kind = "sentence") {
    if (!button) return;
    if (!text || !text.trim()) {
      button.disabled = true;
      return;
    }
    button.disabled = false;
    button.onclick = () => this.speak(lang, text, kind, { force: true });
  }

  cancelReadings() {}

  bufferReadings() {}

  _ensureCtx() {
    if (!this._ctx) {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) this._ctx = new AC();
    }
    if (!this._ctx) return null;
    if (this._ctx.state === "suspended") {
      this._ctx.resume().catch(() => {});
      return null;
    }
    return this._ctx.state === "running" ? this._ctx : null;
  }

  // Subtle mechanical key thock (inspired by Monkeytype / TypeWords, ultra-restrained)
  playKey() {
    if (this.muted || !this.sfxEnabled || this.sfxVolume <= 0) return;
    const ctx = this._ensureCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    const vol = Math.max(0.002, Math.min(0.16, this.sfxVolume * 0.28));

    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "triangle";
    // Tiny pitch jitter makes rapid typing feel organic instead of robotic
    const baseFreq = 260 + Math.random() * 45;
    osc.frequency.setValueAtTime(baseFreq, now);
    osc.frequency.exponentialRampToValueAtTime(85, now + 0.022);

    gain.gain.setValueAtTime(vol, now);
    gain.gain.exponentialRampToValueAtTime(0.0008, now + 0.024);

    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + 0.028);
  }

  // Soft two-note warm chime for exact recall
  playExact() {
    if (this.muted || !this.sfxEnabled || this.sfxVolume <= 0) return;
    const ctx = this._ensureCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    const vol = Math.max(0.002, Math.min(0.22, this.sfxVolume * 0.42));
    const notes = [523.25, 659.25]; // C5 -> E5, warm & crisp

    notes.forEach((freq, idx) => {
      const t0 = now + idx * 0.055;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, t0);
      gain.gain.setValueAtTime(0.0001, t0);
      gain.gain.linearRampToValueAtTime(vol, t0 + 0.01);
      gain.gain.exponentialRampToValueAtTime(0.0008, t0 + 0.16);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t0);
      osc.stop(t0 + 0.18);
    });
  }

  // Gentle neutral double-tap for typo / form_slip / valid_synonym
  playSlip() {
    if (this.muted || !this.sfxEnabled || this.sfxVolume <= 0) return;
    const ctx = this._ensureCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    const vol = Math.max(0.002, Math.min(0.18, this.sfxVolume * 0.36));

    [340, 290].forEach((freq, idx) => {
      const t0 = now + idx * 0.075;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(freq, t0);
      gain.gain.setValueAtTime(vol, t0);
      gain.gain.exponentialRampToValueAtTime(0.0008, t0 + 0.09);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t0);
      osc.stop(t0 + 0.11);
    });
  }

  // Quiet muted low tone for miss / reveal
  playMiss() {
    if (this.muted || !this.sfxEnabled || this.sfxVolume <= 0) return;
    const ctx = this._ensureCtx();
    if (!ctx) return;
    const now = ctx.currentTime;
    const vol = Math.max(0.002, Math.min(0.18, this.sfxVolume * 0.35));

    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    osc.frequency.setValueAtTime(220, now);
    osc.frequency.exponentialRampToValueAtTime(165, now + 0.14);
    gain.gain.setValueAtTime(vol, now);
    gain.gain.exponentialRampToValueAtTime(0.0008, now + 0.16);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(now);
    osc.stop(now + 0.18);
  }

  cancelPendingAutoplay() {
    if (this._autoplayTimer) {
      clearTimeout(this._autoplayTimer);
      this._autoplayTimer = null;
    }
  }

  scheduleAutoplay(delayMs, fn) {
    this.cancelPendingAutoplay();
    const seq = this._playSeq;
    this._autoplayTimer = setTimeout(() => {
      this._autoplayTimer = null;
      if (seq === this._playSeq) {
        fn();
      }
    }, delayMs);
  }

  stopSpeech() {
    this.cancelPendingAutoplay();
    this._playSeq += 1;
    try {
      this._player.pause();
      this._player.currentTime = 0;
    } catch {
      // ignore
    }
  }

  async _playPreparedUrl(url, seq, speedOverride = null) {
    if (seq !== this._playSeq) return false;
    if (typeof url !== 'string' || !url.trim()) throw new Error('缺少音频地址');
    const rate = Math.max(0.5, Math.min(2.0, Number(speedOverride || this.speed || 1.0)));
    this._desiredRate = rate;
    this._player.pause();
    this._player.defaultPlaybackRate = rate;
    if (this._currentUrl === url && !this._player.error) {
      this._player.currentTime = 0;
    } else {
      this._currentUrl = url;
      this._player.src = url;
    }
    this._player.playbackRate = rate;
    await this._player.play();
    if (seq !== this._playSeq) return false;
    this._player.playbackRate = rate;
    return true;
  }

  async speak(lang, text, kind = "sentence", options = {}) {
    if (!text || !text.trim()) return null;
    return this._speakCue(() => api.prepareAudio(lang, text, kind), { force: false, ...options });
  }

  speakCardCue(cardId, contextId = null, target = "word", options = {}) {
    return this._speakCue(() => api.prepareCardCueAudio(cardId, contextId, target), options);
  }

  speakPracticeCue(roundId, index) {
    return this._speakCue(() => api.practiceAudio(roundId, index));
  }

  speakPlacementCue(ref) {
    return this._speakCue(() => api.placementAudio(ref));
  }

  async _speakCue(prepare, { speedOverride = null, force = true } = {}) {
    if (this.muted && !force) return null;
    this.stopSpeech();
    this.lastSpoken = null;
    const seq = this._playSeq;
    try {
      const res = await prepare();
      if (seq !== this._playSeq) return null;
      if (!await this._playPreparedUrl(res.url, seq, speedOverride) || seq !== this._playSeq) return null;
      this.lastSpoken = res;
      return res;
    } catch (err) {
      if (seq !== this._playSeq) return null;
      if (err?.name !== "AbortError" && force && this.onError) {
        this.onError(`音频不可用。可继续学习，配置方法见 ${audioGuide}`);
      }
      return null;
    }
  }

  async replay(speedOverride = null) {
    const previous = this.lastSpoken;
    if (previous) return this._speakCue(() => previous, { speedOverride });
  }
}

export const sound = new SoundAndSpeechController();
