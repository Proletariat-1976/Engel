// Local HTTP JSON API client with automatic startup token header.

function getSessionToken() {
  const meta = document.querySelector('meta[name="engel-token"]');
  return meta ? meta.getAttribute("content") || "" : "";
}

async function request(path, options = {}) {
  const headers = {
    "Content-Type": "application/json",
    "X-Engel-Token": getSessionToken(),
    ...(options.headers || {}),
  };
  const resp = await fetch(path, { ...options, headers });
  if (resp.ok && options.binary) return resp.blob();
  const text = await resp.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!resp.ok) {
    let msg = `请求失败 (${resp.status})`;
    if (data && data.detail !== undefined && data.detail !== null) {
      if (typeof data.detail === "string") {
        msg = data.detail;
      } else if (Array.isArray(data.detail)) {
        msg = data.detail
          .map((d) => {
            if (typeof d === "string") return d;
            const loc = Array.isArray(d?.loc) ? d.loc.slice(-1)[0] : "";
            const m = d?.msg || JSON.stringify(d);
            return loc ? `${loc}: ${m}` : m;
          })
          .join("；");
      } else {
        msg = JSON.stringify(data.detail);
      }
    }
    throw new Error(msg);
  }
  return data;
}

export const api = {
  getVersion() { return request('/api/health').then(info => info.version); },
  lookup(params, signal) { return request(`/api/lookup?${new URLSearchParams(params)}`, {signal, cache:'no-store'}); },
  profiles() { return request('/api/profiles'); },
  createProfile(profile) { return request('/api/profiles',{method:'POST',body:JSON.stringify(profile)}); },
  switchProfile(id) { return request(`/api/profiles/${encodeURIComponent(id)}/activate`,{method:'POST'}); },
  deleteProfile(id, name) {
    return request(`/api/profiles/${encodeURIComponent(id)}`, {
      method: 'DELETE', body: JSON.stringify({confirm_name: name})});
  },
  profileBackup() { return request('/api/profiles/backup',{binary:true}); },
  restoreProfile(profile,file) {
    return request(`/api/profiles/restore?${new URLSearchParams(profile)}`,{
      method:'POST',headers:{'Content-Type':'application/octet-stream'},body:file});
  },
  getCover(lang) {
    const qs = lang ? `?lang=${encodeURIComponent(lang)}` : "";
    return request(`/api/cover${qs}`);
  },
  placementOverview(lang, countsOnly=false) {
    const params = new URLSearchParams({lang});
    if (countsOnly) params.set('counts_only','true');
    return request(`/api/placement?${params}`);
  },
  placementAction(payload) {
    return request('/api/placement', {method:'POST', body:JSON.stringify(payload)});
  },
  placementAudio(payload) {
    return request('/api/placement/audio', {method:'POST', body:JSON.stringify(payload)});
  },
  placementReset(payload) {
    return request('/api/placement/reset', {method:'POST', body:JSON.stringify(payload)});
  },
  nextQuote(excludeId) {
    const qs = excludeId ? `?exclude_id=${encodeURIComponent(excludeId)}` : "";
    return request(`/api/quote/next${qs}`);
  },
  saveQuotePreferences(patch) {
    return request('/api/quote/preferences', {method:'PATCH', body:JSON.stringify(patch)});
  },
  nextSessionItem(lang, forceBypass = false, studyFilter = 'all') {
    const params = new URLSearchParams();
    if (lang) params.set("lang", lang);
    if (forceBypass) params.set("force_cooldown_bypass", "true");
    params.set('study_filter', studyFilter);
    return request(`/api/session/next?${params.toString()}`);
  },
  recognitionAction({card_id,question_id}, action) {
    return request('/api/session/recognition/action', {method:'POST',body:JSON.stringify({card_id,question_id,action})});
  },
  submitRecognition({card_id,question_id,submission_id}, rating) {
    return request('/api/session/recognition/submit', {method:'POST',body:JSON.stringify({card_id,question_id,submission_id,rating})});
  },
  completeStage0(cardId) {
    return request("/api/session/stage0/complete", {
      method: "POST",
      body: JSON.stringify({ card_id: cardId }),
    });
  },
  getStage0Card(cardId) {
    return request(`/api/session/stage0/card/${encodeURIComponent(cardId)}`);
  },
  requestHint(payload) {
    return request("/api/session/hint", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  recordAid({card_id,question_id},aid) {
    return request('/api/session/aid',{method:'POST',keepalive:true,body:JSON.stringify({card_id,question_id,aid})});
  },
  getQueueSummary(lang, studyFilter = 'all') {
    const params = new URLSearchParams();
    if (lang) params.set("lang", lang);
    params.set('study_filter', studyFilter);
    return request(`/api/session/queue?${params.toString()}`);
  },
  submitAnswer(payload) {
    return request("/api/session/submit", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  overrideRating(logId, newRating) {
    return request("/api/review/override", {
      method: "POST",
      body: JSON.stringify({ log_id: logId, new_rating: newRating }),
    });
  },
  forecast(cardId) { return request(`/api/cards/${encodeURIComponent(cardId)}/forecast`); },
  suspendCard(cardId, suspended) {
    return request(`/api/cards/${encodeURIComponent(cardId)}/suspend`, {
      method: "POST",
      body: JSON.stringify({ suspended }),
    });
  },
  setFamiliarity(cardId, { preset = null, customDays = null }) {
    return request(`/api/cards/${encodeURIComponent(cardId)}/familiarity`, {
      method: "POST",
      body: JSON.stringify({ preset, custom_days: customDays }),
    });
  },
  books(lang) { return request(`/api/books?${new URLSearchParams({lang})}`); },
  updateBookScope(lang, changes) {
    return request('/api/books/scope', {method:'PATCH', body:JSON.stringify({lang, changes})});
  },
  practiceFilters(lang) {
    return request(`/api/practice/filters?${new URLSearchParams({ lang })}`);
  },
  startPractice(data) { return request('/api/practice/start', {method:'POST', body:JSON.stringify(data)}); },
  practiceAction(data) { return request('/api/practice/action', {method:'POST', body:JSON.stringify(data)}); },
  practiceAudio(round_id, index, form_index) {
    return request('/api/practice/audio', {method:'POST', body:JSON.stringify({round_id, index, form_index})});
  },
  saveBook(data) { return request('/api/books', {method:'POST', body: JSON.stringify(data)}); },
  removeBook(id) { return request(`/api/books/${encodeURIComponent(id)}`, {method:'DELETE'}); },
  removeBooks(lang,ids) { return request('/api/books/remove', {method:'POST', body:JSON.stringify({lang,ids})}); },
  editPersonal(id,fields,translations) {
    return request(`/api/entries/personal/${encodeURIComponent(id)}`, {method:'PATCH', body:JSON.stringify({fields,translations})});
  },
  reviseEntry(id, fields) {
    return request(`/api/entries/custom/${encodeURIComponent(id)}`, {method:'PATCH', body:JSON.stringify(fields)});
  },
  reviseContext(id, fields) {
    return request(`/api/contexts/${encodeURIComponent(id)}`, {method:'PATCH', body:JSON.stringify(fields)});
  },
  exportBook(id, format) {
    return request(`/api/books/${encodeURIComponent(id)}/export?${new URLSearchParams({ format })}`);
  },
  bookPrompt(id) { return request(`/api/books/${encodeURIComponent(id)}/prompt`); },
  dictionaries(lang) { return request(`/api/dictionaries?${new URLSearchParams({ lang })}`); },
  installDictionary(payload) {
    return request('/api/dictionaries', { method: 'POST', body: JSON.stringify(payload) });
  },
  removeDictionary(lang, name) {
    return request(`/api/dictionaries?${new URLSearchParams({ lang, name })}`, { method: 'DELETE' });
  },
  membership(id, entry, include) {
    return request(`/api/books/${encodeURIComponent(id)}/member`, {
      method:'PUT', body:JSON.stringify({entry_source:entry.entry_source, entry_id:entry.id, include})
    });
  },
  listEntries({ lang = "", q = "", includeSuspended = true, book = '', level = '', offset = 0, limit = 50, lemma = '', sense = '', installedOnly = false } = {}) {
    const params = new URLSearchParams();
    if (sense) params.set('sense_uid',sense);
    if (installedOnly) params.set('installed_only','true');
    if (lemma) params.set('lemma_uid',lemma);
    params.set('book_id',book);
    params.set('level',level);
    params.set('offset',String(offset));
    params.set('limit',String(limit));
    if (lang) params.set("lang", lang);
    if (q) params.set("q", q);
    params.set("include_suspended", String(includeSuspended));
    return request(`/api/entries?${params.toString()}`);
  },
  entryRelations(source,id,dictionary=false) {
    return request(`/api/entries/${encodeURIComponent(source)}/${encodeURIComponent(id)}/relations?${new URLSearchParams({dictionary})}`);
  },
  roots(params) {
    return request(`/api/roots?${new URLSearchParams(params)}`);
  },
  rootFamily(rootId, lang='en') {
    return request(`/api/roots/${encodeURIComponent(rootId)}?${new URLSearchParams({lang})}`);
  },
  createEntry(payload) {
    return request("/api/entries", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  deleteEntry(entryId) {
    return request(`/api/entries/${encodeURIComponent(entryId)}`, {
      method: "DELETE",
    });
  },
  addContext(entrySource, entryId, ctx) {
    return request(`/api/entries/${encodeURIComponent(entrySource)}/${encodeURIComponent(entryId)}/contexts`, {
      method: "POST",
      body: JSON.stringify(ctx),
    });
  },
  getStats(lang = "") {
    const qs = lang ? `?lang=${encodeURIComponent(lang)}` : "";
    return request(`/api/stats/summary${qs}`);
  },
  getSettings() {
    return request("/api/settings");
  },
  saveSettings(settings) {
    return request("/api/settings", {
      method: "PUT",
      body: JSON.stringify(settings),
    });
  },
  exportBackup() {
    return request("/api/backup/export");
  },
  getLearningAudit(lang = "all", days = 30) {
    const params = new URLSearchParams({ lang: lang || "all", days: String(days) });
    return request(`/api/stats/audit?${params.toString()}`);
  },
  getStorageStatus() {
    return request("/api/maintenance/storage");
  },
  pruneBackups(scope = "profile", keep_latest = 2) {
    return request("/api/maintenance/backups/prune", {
      method: "POST",
      body: JSON.stringify({ scope, keep_latest }),
    });
  },
  vacuumDatabases() {
    return request("/api/maintenance/vacuum", {
      method: "POST",
    });
  },
  getImportPrompt(lang, wordsText = "") {
    return request("/api/import/prompt", {
      method: "POST",
      body: JSON.stringify({ lang, words_text: wordsText }),
    });
  },
  previewBatchImport(payload) {
    return request("/api/import/preview", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  commitBatchImport(payload) {
    return request("/api/import/commit", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  getOfficialWordbooks() {
    return request("/api/wordbooks/official");
  },
  previewBatchWordbooks(payload) {
    return request("/api/wordbooks/batch/preview", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  applyBatchWordbooks(payload) {
    return request("/api/wordbooks/batch/apply", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  startBatchWordbooks(payload) {
    return request("/api/wordbooks/batch/start", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  getBatchWordbooksStatus() {
    return request("/api/wordbooks/batch/status");
  },
  rollbackWordbookUpgrade(payload) {
    return request("/api/wordbooks/upgrade/rollback", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  dismissWordbookUpgrade() {
    return request("/api/wordbooks/upgrade/dismiss", {
      method: "POST",
    });
  },
  prepareAudio(lang, text, kind = "sentence", localOnly = false) {
    return request("/api/audio/prepare", {
      method: "POST",
      body: JSON.stringify({ lang, text, kind, local_only: localOnly }),
    });
  },
  prepareCardCueAudio(cardId, contextId = null, target = "word", form_index) {
    return request("/api/audio/card-cue", {
      method: "POST",
      body: JSON.stringify({ card_id: cardId, context_id: contextId, target, form_index }),
    });
  },
  getAudioStatus() {
    return request("/api/audio/status");
  },
  clearAudioCache(keepHuman = true) {
    return request("/api/audio/cache/clear", {
      method: "POST",
      body: JSON.stringify({ keep_human: keepHuman }),
    });
  },
  downloadAudioModel(lang) {
    return request("/api/audio/models/download", {
      method: "POST",
      body: JSON.stringify({ lang }),
    });
  },
  getAudioPrewarmBooks(lang) {
    return request(`/api/audio/prewarm/books?${new URLSearchParams({ lang })}`);
  },
  startAudioPrewarm(bookId) {
    return request("/api/audio/prewarm/start", {
      method: "POST",
      body: JSON.stringify({ book_id: bookId }),
    });
  },
  pauseAudioPrewarm() {
    return request("/api/audio/prewarm/pause", { method: "POST" });
  },
  resumeAudioPrewarm() {
    return request("/api/audio/prewarm/resume", { method: "POST" });
  },
  cancelAudioPrewarm() {
    return request("/api/audio/prewarm/cancel", { method: "POST" });
  },
  getAudioPrewarmStatus() {
    return request("/api/audio/prewarm/status");
  },
  openWindowsSpeechSettings() {
    return request("/api/system/open-speech-settings", { method: "POST" });
  },
  getComponents() {
    return request("/api/components");
  },
  getComponentJob() {
    return request("/api/components/job");
  },
  installComponent(componentId, confirmed = false) {
    return request(`/api/components/${encodeURIComponent(componentId)}/install`, {
      method: "POST",
      body: JSON.stringify({ confirmed: Boolean(confirmed) }),
    });
  },
  uploadComponentFile(componentId, filename, file) {
    return request(`/api/components/${encodeURIComponent(componentId)}/upload?${new URLSearchParams({ filename })}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
  },
  cancelComponentJob() {
    return request("/api/components/job/cancel", { method: "POST" });
  },
  verifyComponent(componentId) {
    return request(`/api/components/${encodeURIComponent(componentId)}/verify`, { method: "POST" });
  },
  uninstallComponent(componentId) {
    return request(`/api/components/${encodeURIComponent(componentId)}`, { method: "DELETE" });
  },
  installWikdictSqlite(params, file) {
    return request(`/api/dictionaries/wikdict?${new URLSearchParams(params)}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
  },
  getOnboardingState() {
    return request("/api/onboarding/state");
  },
  startFreshOnboarding(payload) {
    return request("/api/onboarding/start-fresh", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  startCustomOnboarding(payload) {
    return request("/api/onboarding/start-custom", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  restoreOnboardingProfile(profile, file, activate = true) {
    const params = new URLSearchParams({ ...profile, activate: String(Boolean(activate)) });
    return request(`/api/onboarding/restore?${params.toString()}`, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: file,
    });
  },
  cleanupInterruptedRestores() {
    return request("/api/onboarding/cleanup-interrupted", { method: "POST" });
  },
  dismissOnboarding() {
    return request("/api/onboarding/dismiss", { method: "POST" });
  },
  inspectLegacyFolder(source_path) {
    return request("/api/legacy-migration/inspect", {
      method: "POST",
      body: JSON.stringify({ source_path }),
    });
  },
  applyLegacyMigration(payload) {
    return request("/api/legacy-migration/apply", {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },
  getPendingAudioConfig() {
    return request("/api/legacy-migration/pending-audio-config");
  },
  confirmPendingAudioConfig(expected_sha256, activate) {
    return request("/api/legacy-migration/confirm-audio-config", {
      method: "POST",
      body: JSON.stringify({ expected_sha256, activate: Boolean(activate) }),
    });
  },
  openDataDir() {
    return request("/api/system/open-data-dir", { method: "POST" });
  },
  pickFolder() {
    return request("/api/system/pick-folder", { method: "POST" });
  },
};
