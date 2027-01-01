import { api } from "./api.js";
import { esc } from "./catalog.js";

const pct = (val) => (val === null || val === undefined || Number.isNaN(val) ? "—" : `${(val * 100).toFixed(1)}%`);
const pp = (val) => (val === null || val === undefined || Number.isNaN(val) ? "—" : `${val * 100 >= 0 ? "+" : ""}${(val * 100).toFixed(1)} pp`);
const num = (val, suffix = "") => (val === null || val === undefined || Number.isNaN(val) ? "—" : `${val}${suffix}`);

const AID_LABELS = {
  audio: "听音",
  zh: "中文桥接",
  bridge: "桥接辅助",
  text: "文字提示",
  letters: "字母提示",
  paste: "粘贴",
  reveal: "揭晓",
};

function renderDueChart(fc) {
  const daily = fc?.daily_scope || [];
  if (!daily.length) return "";
  const maxVal = Math.max(1, ...daily.map((d) => d.due || 0));
  const peakDate = fc.peak_date || "";
  const peakDue = fc.peak_due_scope || 0;
  const bars = daily
    .map((d) => {
      const due = d.due || 0;
      const h = due > 0 ? Math.max(8, Math.round((due / maxVal) * 100)) : 2;
      const cls = [
        "audit-bar",
        due === 0 ? "is-empty" : "",
        due > 0 && peakDue > 0 && d.date === peakDate ? "is-peak" : "",
      ].filter(Boolean).join(" ");
      return `<div class="${cls}" style="height:${h}%" title="${esc(d.date)}：${due} 张" aria-label="${esc(d.date)} ${due} 张"></div>`;
    })
    .join("");
  const firstLabel = daily[0]?.date?.slice(5) || "今日";
  const lastLabel = daily[daily.length - 1]?.date?.slice(5) || "";
  return `
    <div class="audit-section">
      <div class="audit-section-head">
        <span>未来 ${fc.days || 30} 天到期负荷（启用范围）</span>
        <span class="audit-meta">逾期 <b>${fc.overdue_scope || 0}</b> · 今日 <b>${fc.today_scope || 0}</b> · 7 天 <b>${fc.next_7d_scope || 0}</b> · ${fc.days || 30} 天 <b>${fc.next_nd_scope || 0}</b>${peakDue > 0 ? ` · 峰值 ${esc(peakDate.slice(5))}（${peakDue}）` : ""}</span>
      </div>
      <div class="audit-chart" role="img" aria-label="未来到期负荷柱状图">${bars}</div>
      <div class="audit-chart-axis"><span>${esc(firstLabel)}</span><span>日均 ${num(fc.daily_avg_scope)} 张</span><span>${esc(lastLabel)}</span></div>
      ${fc.overdue_all !== fc.overdue_scope || fc.next_nd_all !== fc.next_nd_scope
        ? `<div class="audit-sub">含未启用词书全量活跃卡：逾期 ${fc.overdue_all || 0} · 未来 ${fc.days || 30} 天 ${fc.next_nd_all || 0}</div>`
        : ""}
    </div>
  `;
}

function renderLangBlock(code, lang, settings) {
  const c = lang.cards || {};
  const rl = lang.review_logs || {};
  const fa = lang.first_attempts || {};
  const cr = fa.concept_recall || {};
  const hd = fa.holdout || {};
  const fd = fa.form_drill || {};
  const fc = lang.due_forecast || {};
  const wl = lang.workload || {};
  const ra = lang.retention_assessment || {};

  const conceptActive = c.inventory?.concept_recall?.active || 0;
  const conceptNew = c.inventory?.concept_recall?.new || 0;
  const stages = Object.entries(c.active_concept_stages || {})
    .map(([k, v]) => `S${k}:${v}`)
    .join(" / ") || "—";

  const gapCls = cr.gap_fsrs !== null && cr.gap_fsrs < -0.05 ? "is-warn" : cr.gap_fsrs !== null && cr.gap_fsrs >= -0.03 ? "is-ok" : "";
  const comps = (ra.theoretical_comparisons || [])
    .map((x) => `${x.from} → ${x.to}：间隔约 <b>${x.interval_ratio}×</b>，稳态负荷约 <b>${x.load_change_pct >= 0 ? "+" : ""}${x.load_change_pct}%</b>`)
    .join("　|　");

  const bucketRows = (fa.calibration_buckets || [])
    .map((b) => `<tr><td>${esc(b.bucket)}</td><td>${b.count}</td><td>${pct(b.predicted_mean)}</td><td>${pct(b.fsrs_retention)}</td><td>${pct(b.independent_rate)}</td></tr>`)
    .join("");
  const stageRows = Object.entries(fa.by_stage || {})
    .map(([sk, sv]) => `<tr><td>Stage ${esc(sk)}</td><td>${sv.total}</td><td>${pct(sv.independent_rate)}</td><td>${pct(sv.fsrs_retention_rate)}</td><td>${pct(sv.assisted_rate)}</td><td>${pct(sv.revealed_rate)}</td></tr>`)
    .join("");
  const aidText = Object.entries(fa.aid_breakdown || {})
    .map(([k, v]) => `${esc(AID_LABELS[k] || k)} ${v.count}（${pct(v.rate)}）`)
    .join(" · ") || "无辅助记录";
  const ratings = rl.ratings || {};
  const ratingText = ["Again", "Hard", "Good", "Easy"].map((k) => `${k} ${ratings[k] || 0}`).join(" · ");

  return `
    <section class="audit-lang">
      <div class="audit-lang-head">
        <h4>${esc(code.toUpperCase())}</h4>
        <span class="audit-meta">目标留存 ${esc(settings.desired_retention)} · 每日新词 ${esc(settings.daily_new_limit)} · 复习 ${esc(settings.daily_review_mode)}${settings.daily_review_mode === "due" ? "" : `(${esc(settings.daily_review_limit)})`}</span>
      </div>

      <div class="audit-kpis">
        <div class="audit-kpi">
          <div class="audit-kpi-label">活跃词卡</div>
          <div class="audit-kpi-value">${conceptActive}<small> / 新 ${conceptNew}</small></div>
          <div class="audit-kpi-sub">${esc(stages)} · 高失误 ${c.high_lapse_cards_ge3 || 0}</div>
        </div>
        <div class="audit-kpi">
          <div class="audit-kpi-label">FSRS 实测 vs 预测</div>
          <div class="audit-kpi-value ${gapCls}">${pct(cr.cal_fsrs_retention)}<small> vs ${pct(cr.predicted_mean)}</small></div>
          <div class="audit-kpi-sub">差 ${pp(cr.gap_fsrs)} · 独立 ${pct(cr.cal_independent_rate)}（n=${cr.calibrated_count || 0}）</div>
        </div>
        <div class="audit-kpi">
          <div class="audit-kpi-label">辅助与改判</div>
          <div class="audit-kpi-value">${pct(cr.assisted_rate)}<small> 辅助</small></div>
          <div class="audit-kpi-sub">揭晓 ${pct(cr.revealed_rate)} · 改判 ${pct(rl.override_rate)}（${rl.overridden || 0}/${rl.total || 0}）</div>
        </div>
        <div class="audit-kpi">
          <div class="audit-kpi-label">学习负荷</div>
          <div class="audit-kpi-value">${num(wl.active_minutes_per_day_mean, "<small> 分/天</small>")}</div>
          <div class="audit-kpi-sub">${wl.active_days || 0} 天 · 中位 ${num(wl.active_minutes_per_day_median, " 分")} · 首键 ${num(wl.median_ttfk_ms, " ms")}</div>
        </div>
      </div>

      <div class="audit-verdict">
        <div class="audit-verdict-title">目标留存率评估：<b>${esc(ra.verdict || "—")}</b></div>
        ${(ra.reasons || []).map((r) => `<div class="audit-sub">· ${esc(r)}</div>`).join("")}
        ${comps ? `<div class="audit-sub">理论折算（FSRS-6）：${comps}</div>` : ""}
      </div>

      ${renderDueChart(fc)}

      <details class="audit-details">
        <summary>查看分桶校准、阶段与辅助明细</summary>
        <div class="audit-details-body">
          <div class="audit-sub"><b>历史评级分布</b>（共 ${rl.total || 0} 条，认读 ${rl.recognition_logs || 0} 条）：${ratingText}</div>
          <div class="audit-sub"><b>首答辅助分布</b>：${aidText}</div>
          ${hd.total ? `<div class="audit-sub"><b>独立留出题（holdout）</b>：n=${hd.total} · 独立 ${pct(hd.independent_rate)} · rating≥2 ${pct(hd.fsrs_retention_rate)}</div>` : ""}
          ${fd.total ? `<div class="audit-sub"><b>形态专项（form_drill）</b>：n=${fd.total} · 独立 ${pct(fd.independent_rate)} · rating≥2 ${pct(fd.fsrs_retention_rate)}</div>` : ""}
          ${bucketRows ? `
            <table class="audit-table">
              <thead><tr><th>预测分桶</th><th>n</th><th>预测均值</th><th>rating≥2</th><th>严格独立</th></tr></thead>
              <tbody>${bucketRows}</tbody>
            </table>` : ""}
          ${stageRows ? `
            <table class="audit-table">
              <thead><tr><th>阶段</th><th>n</th><th>严格独立</th><th>rating≥2</th><th>辅助率</th><th>揭晓率</th></tr></thead>
              <tbody>${stageRows}</tbody>
            </table>` : ""}
        </div>
      </details>
    </section>
  `;
}

export function auditPanelHtml(report, { activeLang = "en", viewScope = activeLang } = {}) {
  const entries = Object.entries(report?.languages || {});
  const settings = report?.settings || {};
  const prof = report?.profile || {};
  const body = entries.length
    ? entries.map(([code, lang]) => renderLangBlock(code, lang, settings)).join("")
    : `<div class="audit-empty">当前档案暂无卡片或复习记录，先学几张再回来看校准与负荷吧。</div>`;
  return `
    <div class="audit-panel">
      <div class="audit-toolbar">
        <div class="audit-scope" role="group" aria-label="诊断范围">
          <button type="button" class="btn btn-sm ${viewScope !== "all" ? "active" : ""}" data-audit-scope="${esc(activeLang)}">当前语种 (${esc(activeLang.toUpperCase())})</button>
          <button type="button" class="btn btn-sm ${viewScope === "all" ? "active" : ""}" data-audit-scope="all">全部语种</button>
        </div>
        <div class="audit-actions">
          <span class="audit-meta">只读统计 · ${esc(prof.name || "当前档案")}</span>
          <button type="button" class="btn btn-sm" id="audit-copy-btn">复制报告</button>
        </div>
      </div>
      ${body}
    </div>
  `;
}

export function openLearningAudit({ lang = "en", openModal, showToast, copyTextToClipboard }) {
  const activeLang = lang || "en";
  let currentScope = activeLang;
  let currentReport = null;

  openModal("学习诊断（只读）", `<div class="audit-panel"><div class="audit-empty">正在读取学习记录…</div></div>`, (body) => {
    async function load(scope) {
      currentScope = scope;
      body.innerHTML = `<div class="audit-panel"><div class="audit-empty">正在读取学习记录…</div></div>`;
      try {
        const report = await api.getLearningAudit(scope, 30);
        if (!body.isConnected) return;
        currentReport = report;
        body.innerHTML = auditPanelHtml(report, { activeLang, viewScope: currentScope });
        body.querySelectorAll("[data-audit-scope]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const next = btn.dataset.auditScope;
            if (next !== currentScope) load(next);
          });
        });
        const copyBtn = body.querySelector("#audit-copy-btn");
        if (copyBtn) {
          copyBtn.addEventListener("click", async () => {
            if (!currentReport?.markdown) return;
            try {
              await copyTextToClipboard(currentReport.markdown);
              showToast("已复制诊断报告（Markdown）");
            } catch (err) {
              showToast(err.message || "复制失败");
            }
          });
        }
      } catch (err) {
        if (!body.isConnected) return;
        body.innerHTML = `<div class="audit-panel"><div class="audit-empty" style="color:var(--err)">加载诊断失败：${esc(err.message)}</div></div>`;
      }
    }
    load(activeLang);
  });
}
