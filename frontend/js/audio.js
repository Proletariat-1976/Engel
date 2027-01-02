// Tactile Web Audio UI sound effects + HTTP Range speech playback.
// Uses pure Web Audio synthesis for subtle mechanical key & verdict cues (zero external files).

import { api } from "./api.js";
import { esc } from "./catalog.js";

const voiceLabels = { af: '美式女声', am: '美式男声', bf: '英式女声', bm: '英式男声' };
const engineModes = [
  ['auto', '自动选择（默认）'],
  ['kokoro', 'Kokoro 高清语音'],
  ['system', 'Windows 本地语音'],
  ['external', '外部生成器'],
  ['off', '关闭朗读'],
];

// Keep a revealed paradigm in one cancellable clip, including repeated forms.
export function feedbackReading(reveal, wordButton = false) {
  const line = reveal.form_speech || (!wordButton && (reveal.sentence_filled || reveal.sentence));
  return line ? [line, 'sentence'] : [reveal.headword, 'word'];
}

function voiceOptions(voices, selected = 'af_heart') {
  return voices.map(id => {
    const name = id.slice(3).replaceAll('_', ' ').replace(/\b\w/g, c => c.toUpperCase());
    return `<option value="${esc(id)}" ${id === selected ? 'selected' : ''}>${esc(name)} · ${esc(voiceLabels[id.slice(0, 2)])}</option>`;
  }).join('');
}

function engineOptions(selected = 'auto') {
  return engineModes.map(([value, label]) =>
    `<option value="${esc(value)}" ${value === selected ? 'selected' : ''}>${esc(label)}</option>`
  ).join('');
}

export function findLocalSpeechVoice(lang) {
  try {
    const synth = globalThis.window?.speechSynthesis;
    const voices = synth?.getVoices?.() || [];
    return voices.find(v => v.localService && String(v.lang || '').toLowerCase().split(/[-_]/)[0] === lang) || null;
  } catch {
    return null;
  }
}

export function describeVoiceAvailability(lang, mode, status, localVoice = findLocalSpeechVoice(lang)) {
  const effectiveMode = mode || 'auto';
  const hasKokoro = Boolean(status?.capabilities?.kokoro && status?.models?.[lang]?.installed);
  const externalConfigured = Boolean(status?.external?.configured?.includes(lang));
  if (effectiveMode === 'off') {
    return { active: '已关闭', ok: true, needsWindowsVoice: false, needsKokoro: false };
  }
  if (effectiveMode === 'kokoro') {
    return hasKokoro
      ? { active: 'Kokoro 高清语音（已就绪）', ok: true, needsWindowsVoice: false, needsKokoro: false }
      : { active: '暂无可用语音（Kokoro 引擎或模型未就绪）', ok: false, needsWindowsVoice: false, needsKokoro: true };
  }
  if (effectiveMode === 'external') {
    return externalConfigured
      ? { active: '外部生成器（已配置）', ok: true, needsWindowsVoice: false, needsKokoro: false }
      : { active: '暂无可用语音（未配置本语种外部生成器）', ok: false, needsWindowsVoice: false, needsKokoro: false };
  }
  if (effectiveMode === 'system') {
    return localVoice
      ? { active: `Windows 本地语音（${localVoice.name || localVoice.lang}）`, ok: true, needsWindowsVoice: false, needsKokoro: false }
      : { active: '暂无可用语音（未检测到本语种系统本地语音）', ok: false, needsWindowsVoice: true, needsKokoro: false };
  }
  if (hasKokoro) {
    return { active: 'Kokoro 高清语音（已就绪）', ok: true, needsWindowsVoice: false, needsKokoro: false };
  }
  if (externalConfigured) {
    return { active: '外部生成器（已配置）', ok: true, needsWindowsVoice: false, needsKokoro: false };
  }
  if (localVoice) {
    return { active: `Windows 本地语音（${localVoice.name || localVoice.lang}）`, ok: true, needsWindowsVoice: false, needsKokoro: false };
  }
  return { active: '暂无可用语音', ok: false, needsWindowsVoice: true, needsKokoro: true };
}

function renderVoiceStatusHtml(lang, mode, status) {
  const info = describeVoiceAvailability(lang, mode, status);
  const cls = info.ok ? 'book-note' : 'book-note voice-missing';
  const winBtn = info.needsWindowsVoice
    ? ` <button type="button" class="text-btn accent" data-open-speech-settings>打开 Windows 语音设置</button>`
    : '';
  return `<span class="${cls}" data-voice-status="${esc(lang)}">当前朗读：${esc(info.active)}${winBtn}</span>`;
}

export function voiceFields(settings, status) {
  const modeEn = settings.audio_engine_en || 'auto';
  const modeDe = settings.audio_engine_de || 'auto';
  const ext = status.external || { configured: [], invalid: [], config_error: false };
  const extNoteParts = [];
  if (ext.configured?.length) extNoteParts.push(`已配置外部生成器：${ext.configured.join('、')}`);
  if (ext.config_error) extNoteParts.push('data/audio.json 格式有误');
  else if (ext.invalid?.length) extNoteParts.push(`外部生成器配置无效：${ext.invalid.join('、')}`);
  const extNote = extNoteParts.length ? `<div class="book-note">${esc(extNoteParts.join(' · '))}</div>` : '';

  const engineGrid = `<div class="form-grid">
    <div class="form-group">
      <label for="set-audio-engine-en">英语朗读方式</label>
      <select id="set-audio-engine-en" class="select">${engineOptions(modeEn)}</select>
      ${renderVoiceStatusHtml('en', modeEn, status)}
    </div>
    <div class="form-group">
      <label for="set-audio-engine-de">德语朗读方式</label>
      <select id="set-audio-engine-de" class="select">${engineOptions(modeDe)}</select>
      ${renderVoiceStatusHtml('de', modeDe, status)}
    </div>
  </div>${extNote}`;

  if (!status.capabilities?.kokoro) {
    return `${engineGrid}<div class="book-note">未安装 Kokoro 引擎。可优先使用已有录音、外部生成器或 Windows 系统本地语音；缺语音时仍可继续离线文字学习，播放失败不会误扣分。</div>`;
  }
  const { en, de } = status.models;
  const options = voiceOptions(en.voices, settings.english_voice);
  const model = (code, info, language) => info.installed
    ? `<span class="book-note">离线模型已就绪${info.size_mb ? `（${esc(info.size_mb)} MB）` : ''}</span>`
    : `<button type="button" class="btn btn-sm" data-dl-model="${code}">下载${language}离线模型</button>`;
  return `${engineGrid}<div class="form-grid">
    <div class="form-group">
      <label for="set-english-voice">英语声线 · Kokoro</label>
      <select id="set-english-voice" class="select">${options}</select>
      ${model('en', en, '英语')}
    </div>
    <div class="form-group">
      <label for="set-german-voice">德语声线 · Kokoro</label>
      <input id="set-german-voice" class="input" value="Martin · 德语男声" readonly>
      ${model('de', de, '德语')}
    </div>
  </div>
  <label class="checkbox-row">
    <input id="set-wikimedia" type="checkbox" ${settings.wikimedia_enabled ? 'checked' : ''}>
    <span>优先使用 Wikimedia 真人单词发音
      <span class="book-note">开启后会将单词发送至 Wikimedia 查询录音。没有录音时使用本地合成，例句始终在本地朗读。</span>
    </span>
  </label>
  <div class="form-group">
    <label for="set-proxy">音频下载 HTTP 代理（可选，保存后生效）</label>
    <input id="set-proxy" class="input" value="${esc(settings.proxy_url)}" placeholder="http://127.0.0.1:7890">
  </div>
  <details id="audio-prewarm-panel" class="sub-block" style="margin-top:10px">
    <summary>提前生成本册语音（可选 · 默认不随导入触发）</summary>
    <div class="prewarm-body book-note" style="margin-top:8px">展开以查看当前语种各词书待生成数量与预计占用…</div>
  </details>`;
}

class SoundAndSpeechController {
  constructor() {
    this._ctx = null;
    this._speechGain = null;
    this.speechVolume = 1;
    this._playSeq = 0;
    this._desiredRate = 1.0;
    this._autoplayTimer = null;
    this._utterance = null;
    this.capabilities = null;
    this.engines = { en: 'auto', de: 'auto' };
    this._readings = new WeakMap();
    this._bufferQueue = [];
    this.muted = false;
    this.sfxEnabled = true;
    this.sfxVolume = 0.35;
    this.autoplay = true;
    this.speed = 1.0;
    this.lastSpoken = null; // { lang, text, kind, url }
    this.onError = null;
    this._initPlayer();
  }

  _initPlayer() {
    this._player = new Audio();
    this._player.preload = 'auto';
    this._currentUrl = '';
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
    // A blind cue only retains its stream URL. Never replay the old source
    // (or accept an outstanding preparation) after changing voice settings.
    const nextEn = settings.audio_engine_en || 'auto';
    const nextDe = settings.audio_engine_de || 'auto';
    const enginesChanged = this.engines.en !== nextEn || this.engines.de !== nextDe;
    if (this.englishVoice !== settings.english_voice || this.wikimediaEnabled !== settings.wikimedia_enabled || enginesChanged) {
      if (!this._savingVoice) this.stopSpeech(); // Inline picker already stopped the previous voice.
      this.lastSpoken = null;
      this._currentUrl = '';
      this.englishVoice = settings.english_voice;
      this.wikimediaEnabled = settings.wikimedia_enabled;
      this.engines = { en: nextEn, de: nextDe };
    }
    this.autoplay = settings.audio_autoplay ?? true;
    this.speed = Number(settings.audio_speed) || 1.0;
    this.speechVolume = Math.max(0, Math.min(3, Number(settings.audio_volume ?? 1)));
    this._applySpeechVolume();
    this.sfxEnabled = settings.sfx_enabled ?? true;
    this.sfxVolume = Math.max(0, Math.min(1, Number(settings.sfx_volume ?? 0.35)));
    this._desiredRate = this.speed;
    this._player.defaultPlaybackRate = this.speed;
    this._player.playbackRate = this.speed;
  }

  setStatus(status) {
    this.capabilities = status?.capabilities;
    this.models = status?.models;
  }

  engineFor(lang) {
    return this.engines?.[lang] || 'auto';
  }

  voicePicker(lang) {
    const mode = this.engineFor(lang);
    if (!this.capabilities?.kokoro || (mode !== 'auto' && mode !== 'kokoro')) return '';
    const model = this.models?.[lang];
    if (!model?.installed) return '<span class="book-note">请在设置中下载语音模型</span>';
    if (lang === 'de') return '<span class="reading-voice">Martin · 德语男声（仅此声线）</span>';
    return `<label class="reading-voice" title="同步到当前档案的英语朗读设置">声线
      <select class="inline-select" data-reading-voice aria-label="英语朗读声线" ${this._savingVoice ? 'disabled' : ''}>
        ${voiceOptions(model.voices, this.englishVoice)}</select></label>`;
  }

  initReadingControls(saveVoice) {
    // Unlock Web Audio during the gesture, before the asynchronous audio request.
    const unlock = () => {
      if (this.speechVolume > 1 && this._ctx?.state !== 'running') {
        try { this._ensureCtx(); } catch { /* native playback remains available */ }
      }
    };
    document.addEventListener('pointerdown', unlock, {capture:true, passive:true});
    document.addEventListener('keydown', unlock, true);
    document.addEventListener('change', async event => {
      const select = event.target;
      if (!select.matches('[data-reading-voice]') || this._savingVoice) return;
      this.stopSpeech();
      this.cancelReadings();
      const sync = (value, disabled) => document.querySelectorAll('[data-reading-voice]').forEach(el => {
        el.value = value;
        el.disabled = disabled;
      });
      sync(select.value, true);
      this._savingVoice = saveVoice(select.value).catch(err => this.onError?.(err.message));
      await this._savingVoice;
      this._savingVoice = null;
      sync(this.englishVoice, false);
      document.querySelectorAll('[data-reading]').forEach(button => {
        const reading = this._readings.get(button);
        if (reading?.lang === 'en' && reading.voice !== this.englishVoice) this._markBuffer(button, null);
      });
      this.bufferReadings();
    });
    document.addEventListener('scroll', event => {
      if (event.target === document || event.target.matches?.('#lib-list-slot, #lib-reader, dialog')) this.bufferReadings(100);
    }, true);
    window.addEventListener('resize', () => this.bufferReadings(100));
  }

  _markBuffer(button, state) {
    const hint = state === 'ready' ? '已缓冲' : state === 'pending' ? '正在缓冲，可直接点击' : '';
    button.title = [this._readings.get(button).title, hint].filter(Boolean).join(' · ');
    if (state) button.dataset.buffer = state;
    else delete button.dataset.buffer;
  }

  bindRead(button, lang, text, kind) {
    if (!button || !text) return;
    const reading = {lang, text, kind, title:button.title};
    this._readings.set(button, reading);
    button.dataset.reading = kind;
    button.onclick = async () => {
      button.setAttribute('aria-busy', 'true');
      try {
        const voice = lang === 'en' ? this.englishVoice : 'martin';
        const local = !(kind === 'word' && this.wikimediaEnabled);
        const prepared = local && reading.voice === voice ? reading.prepared : null;
        const result = await this.speak(lang, text, kind, {force:true, prepared});
        if (result?.source === 'kokoro' && !this._savingVoice && (lang !== 'en' || voice === this.englishVoice)) {
          reading.voice = voice;
          reading.prepared = result;
          this._markBuffer(button, 'ready');
        }
      } finally { button.removeAttribute('aria-busy'); }
    };
  }

  cancelReadings() {
    clearTimeout(this._bufferTimer);
    for (const {button} of this._bufferQueue) {
      if (button.dataset.buffer === 'pending') this._markBuffer(button, null);
    }
    this._bufferQueue = [];
  }

  // One speculative request at a time. Each render/scroll replaces the waiting
  // window, without displacing the learning queue or starting audio playback.
  bufferReadings(delay = 0) {
    this.cancelReadings();
    if (!this.capabilities?.kokoro || this._savingVoice) return;
    this._bufferTimer = setTimeout(() => {
      const dialog = document.querySelector('dialog[open]');
      const root = dialog || document;
      const reader = dialog || document.querySelector('#lib-reader');
      const visible = (element, container) => {
        const rect = element.getBoundingClientRect();
        const bounds = container?.getBoundingClientRect();
        return rect.height && rect.bottom > Math.max(0, bounds?.top ?? 0) &&
          rect.top < Math.min(innerHeight, bounds?.bottom ?? innerHeight);
      };
      const card = [...root.querySelectorAll('[data-reading]:not([data-lib-play])')].filter(b => b.getClientRects().length);
      const words = card.filter(b => b.dataset.reading === 'word');
      const examples = card.filter(b => b.dataset.reading === 'sentence');
      const index = root.querySelector('#lib-list-slot');
      const nearby = [...root.querySelectorAll('[data-lib-play]')].filter(b => visible(b.closest('.entry-item'), index));
      const ordered = new Set([...words, ...examples.filter(b => visible(b, reader)), ...examples.slice(0, 8), ...nearby]);
      for (const button of ordered) {
        const reading = this._readings.get(button);
        if (!reading || !this.models?.[reading.lang]?.installed) continue;
        const mode = this.engineFor(reading.lang);
        if (mode !== 'auto' && mode !== 'kokoro') continue;
        const voice = reading.lang === 'en' ? this.englishVoice : 'martin';
        if (reading.voice === voice && reading.prepared) {
          this._markBuffer(button, reading.prepared instanceof Promise ? 'pending' : 'ready');
          continue;
        }
        this._markBuffer(button, 'pending');
        this._bufferQueue.push({button, reading, voice});
      }
      this._drainReadings();
    }, delay);
  }

  async _drainReadings() {
    if (this._buffering) return;
    this._buffering = true;
    try {
      while (this._bufferQueue.length && !this._savingVoice) {
        const {button, reading, voice} = this._bufferQueue.shift();
        const {lang, text, kind} = reading;
        if (!button.isConnected || (reading.voice === voice && reading.prepared) || (lang === 'en' && voice !== this.englishVoice)) continue;
        try {
          // A click during synthesis can join this request rather than queue a second one.
          reading.voice = voice;
          reading.prepared = api.prepareAudio(lang, text, kind, true);
          const result = await reading.prepared;
          if (reading.voice !== voice) continue;
          reading.prepared = result;
          if (lang !== 'en' || voice === this.englishVoice) this._markBuffer(button, 'ready');
        } catch {
          // A failed prediction must not block manual playback or the next word.
          if (reading.voice === voice) {
            reading.prepared = null;
            this._markBuffer(button, null);
          }
        }
      }
    } finally { this._buffering = false; }
  }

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

  _applySpeechVolume() {
    // Keep native playback at and below 100%. Web Audio is only needed for boost.
    this._player.volume = Math.min(1, this.speechVolume);
    if (this._speechGain) this._speechGain.gain.value = Math.max(1, this.speechVolume);
  }

  _prepareSpeechOutput() {
    if (!this._speechGain && this.speechVolume <= 1) return;
    try {
      const ctx = this.speechVolume > 1 && this._ensureCtx();
      if (ctx && !this._speechGain) {
        // Only the speech element is routed here. Key and grading sounds bypass it.
        const gain = ctx.createGain();
        const limiter = ctx.createDynamicsCompressor();
        limiter.threshold.value = -4;
        limiter.knee.value = 3;
        limiter.ratio.value = 20;
        limiter.attack.value = 0.002;
        limiter.release.value = 0.1;
        gain.connect(limiter);
        limiter.connect(ctx.destination);
        this._speechSource = ctx.createMediaElementSource(this._player);
        this._speechSource.connect(gain);
        this._speechGain = gain;
        this._applySpeechVolume();
      }
      if (ctx) return;
    } catch {
      // A restricted WebView may not expose media-element processing.
    }
    // A routed element can't return to direct output. Replace it when leaving
    // boost mode or when the context is suspended, so playback stays audible.
    if (this._speechSource) {
      this._speechSource.disconnect();
      this._speechSource = this._speechGain = null;
      this._initPlayer();
      this._applySpeechVolume();
    }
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
    if (this._utterance) {
      this._utterance = null;
      window.speechSynthesis.cancel();
    }
    try {
      this._player.pause();
      this._player.currentTime = 0;
    } catch {
      // ignore
    }
  }

  // Never leave voice selection to a platform default: it may be a cloud voice.
  // Blind cues only speak in memory and never render spelling into the DOM.
  _speakLocal(lang, text, speedOverride, force) {
    const synth = globalThis.window?.speechSynthesis;
    const voice = findLocalSpeechVoice(lang);
    if (!voice || !globalThis.window?.SpeechSynthesisUtterance) return false;
    const utterance = new window.SpeechSynthesisUtterance(text);
    utterance.voice = voice;
    utterance.lang = voice.lang;
    utterance.volume = Math.min(1, this.speechVolume);
    utterance.rate = Math.max(0.5, Math.min(2, Number(speedOverride || this.speed)));
    utterance.onend = utterance.onerror = event => {
      if (this._utterance !== utterance) return;
      this._utterance = null;
      if (force && event.error) this.onError?.('系统本地语音播放失败');
    };
    this._utterance = utterance;
    synth.speak(utterance);
    return true;
  }

  _speakLocalVerified(lang, text, speedOverride, force) {
    const synth = globalThis.window?.speechSynthesis;
    const voice = findLocalSpeechVoice(lang);
    if (!voice || !globalThis.window?.SpeechSynthesisUtterance) {
      if (force) this.onError?.('暂无可用的系统本地语音，请前往设置查看');
      return Promise.resolve(false);
    }
    return new Promise(resolve => {
      let settled = false;
      const done = ok => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        resolve(ok);
      };
      const utterance = new window.SpeechSynthesisUtterance(text);
      utterance.voice = voice;
      utterance.lang = voice.lang;
      utterance.volume = Math.min(1, this.speechVolume);
      utterance.rate = Math.max(0.5, Math.min(2, Number(speedOverride || this.speed)));
      utterance.onstart = () => done(true);
      utterance.onend = () => {
        if (this._utterance === utterance) this._utterance = null;
        done(true);
      };
      utterance.onerror = event => {
        if (this._utterance === utterance) this._utterance = null;
        if (force && event?.error) this.onError?.('系统本地语音播放失败');
        done(false);
      };
      const timer = setTimeout(() => done(this._utterance === utterance), 150);
      this._utterance = utterance;
      try {
        synth.speak(utterance);
      } catch {
        if (this._utterance === utterance) this._utterance = null;
        if (force) this.onError?.('系统本地语音播放失败');
        done(false);
      }
    });
  }

  async _playPreparedUrl(url, seq, speedOverride = null) {
    if (seq !== this._playSeq) return false;
    const rate = Math.max(0.5, Math.min(2.0, Number(speedOverride || this.speed || 1.0)));
    this._desiredRate = rate;
    this._player.pause();
    this._prepareSpeechOutput();
    this._player.defaultPlaybackRate = rate;
    if (this._currentUrl === url) {
      this._player.currentTime = 0;
    } else {
      this._currentUrl = url;
      this._player.src = url;
    }
    this._player.playbackRate = rate;
    await this._player.play();
    this._player.playbackRate = rate;
    return true;
  }

  async speak(lang, text, kind = "sentence", { speedOverride = null, force = false, prepared = null } = {}) {
    if (!text || !text.trim()) return null;
    if (this.muted && !force) return null;
    const mode = this.engineFor(lang);
    if (mode === 'off') return null;
    this.stopSpeech();
    const seq = this._playSeq;
    if (mode === 'system') {
      try {
        if (this._speakLocal(lang, text, speedOverride, force)) {
          this.lastSpoken = { lang, text, kind, url: null, source: 'system' };
          return { source: 'system', lang };
        }
      } catch { this._utterance = null; }
      if (force) this.onError?.('暂无可用的系统本地语音，请前往设置查看');
      return null;
    }
    if (this._savingVoice) {
      await this._savingVoice;
      if (this._playSeq !== seq) return null;
      prepared = null;
    }
    this.lastSpoken = { lang, text, kind, url: null };

    try {
      const res = await (prepared || api.prepareAudio(lang, text, kind));
      if (seq !== this._playSeq) return null;
      if (res?.source === 'system' && res.speech_text) {
        try {
          if (this._speakLocal(lang, res.speech_text, speedOverride, force)) {
            this.lastSpoken = { lang, text, kind, url: null, source: 'system' };
            return { source: 'system', lang };
          }
        } catch { this._utterance = null; }
        if (force) this.onError?.('没有可用的缓存或对应语种的系统本地语音');
        return null;
      }
      this.lastSpoken = { lang, text, kind, url: res.url };
      await this._playPreparedUrl(res.url, seq, speedOverride);
      return seq === this._playSeq ? res : null;
    } catch (err) {
      if (seq !== this._playSeq) return null;
      if (prepared && err?.name !== 'AbortError') {
        // The cache may have been cleared since this sheet was rendered.
        this._currentUrl = '';
        return this.speak(lang, text, kind, {force, speedOverride});
      }
      if (this.capabilities?.kokoro === false) {
        try {
          if (this._speakLocal(lang, text, speedOverride, force)) return { source: 'local', lang };
        } catch { this._utterance = null; }
        if (force) this.onError?.('没有可用的缓存或对应语种的系统本地语音');
        return null;
      }
      if (err?.name !== "AbortError" && force && this.onError) {
        this.onError(err?.message || "语音播放失败");
      }
      return null;
    }
  }

  speakCardCue(cardId, contextId = null, target = "word", options = {}) {
    return this._speakCue(() => api.prepareCardCueAudio(cardId, contextId, target, options.formIndex), target, options);
  }

  speakPracticeCue(roundId, index, formIndex) {
    return this._speakCue(() => api.practiceAudio(roundId, index, formIndex), 'word');
  }

  speakPlacementCue(ref) {
    return this._speakCue(() => api.placementAudio(ref), 'word');
  }

  async _speakCue(prepare, target, { speedOverride = null, force = true } = {}) {
    if (this.muted && !force) return null;
    this.stopSpeech();
    const seq = this._playSeq;
    try {
      const res = await prepare();
      if (seq !== this._playSeq) return null;
      if (res?.source === 'system' && res.speech_text) {
        const ok = await this._speakLocalVerified(res.lang, res.speech_text, speedOverride, force);
        if (!ok || seq !== this._playSeq) return null;
        this.lastSpoken = { lang: res.lang, text: null, blindText: res.speech_text, kind: target, url: null, source: 'system' };
        return res;
      }
      this.lastSpoken = { lang: res.lang, text: null, kind: target, url: res.url };
      await this._playPreparedUrl(res.url, seq, speedOverride);
      return res;
    } catch (err) {
      if (seq !== this._playSeq) return null;
      if (err?.name !== "AbortError" && force && this.onError) {
        this.onError(err?.message || "语音播放失败");
      }
      return null;
    }
  }

  async replay(speedOverride = null) {
    if (!this.lastSpoken) return;
    if (this.lastSpoken.text) {
      const { lang, text, kind } = this.lastSpoken;
      await this.speak(lang, text, kind, { speedOverride, force: true });
    } else if (this.lastSpoken.blindText && this.lastSpoken.source === 'system') {
      this.cancelPendingAutoplay();
      const seq = ++this._playSeq;
      if (this._utterance) {
        this._utterance = null;
        window.speechSynthesis?.cancel();
      }
      const ok = await this._speakLocalVerified(this.lastSpoken.lang, this.lastSpoken.blindText, speedOverride, true);
      if (!ok || seq !== this._playSeq) return;
    } else if (this.lastSpoken.url) {
      this.cancelPendingAutoplay();
      const seq = ++this._playSeq;
      try {
        await this._playPreparedUrl(this.lastSpoken.url, seq, speedOverride);
      } catch (err) {
        if (err?.name !== "AbortError" && this.onError) {
          this.onError(err?.message || "语音重放失败");
        }
      }
    }
  }
}

export const sound = new SoundAndSpeechController();
