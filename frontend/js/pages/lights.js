/* 色牢度染厂台 · lights（f08：已判切流锁 + 读引用拆板 + 改测写口） */
(function () {
  const esc = DF.esc;
  let session = null;
  let listData = null;
  let boardData = null;
  const entryById = new Map();

  function lampHtml(entry) {
    const lamp = (entry && entry.lamp) || { tone: "amber", label: "未知" };
    return `<span class="df-lamp df-lamp-${esc(lamp.tone || "amber")}"><i class="dot"></i>${esc(lamp.label || "")}</span>`;
  }

  function statusHtml(v) {
    return `<span class="${DF.STATUS_CLASS[v] || ""}">${esc(v == null ? "" : v)}</span>`;
  }

  function rejectCell(reason) {
    if (!reason) return '<span class="muted">—</span>';
    return esc(reason);
  }

  function renderFullTable() {
    const host = document.getElementById("data-table");
    const items = (listData && listData.items) || [];
    if (!host) return;
    if (!items.length) { host.innerHTML = "<p class='muted'>暂无数据</p>"; return; }
    const heads = ["id", "检测号", "坯布批号", "日晒小时", "等级", "状态", "齐套灯/锁态", "拒因（写在日晒条）", "拒次", "操作"];
    let html = '<table class="data"><thead><tr>' + heads.map((h) => `<th>${h}</th>`).join("") + "</tr></thead><tbody>";
    for (const r of items) {
      const e = entryById.get(r.id);
      const frozen = !!(e && e.frozen);
      const reason = r.reject_reason || (e && e.reject_reason) || "";
      const rc = Number(r.reject_count || (e && e.reject_count) || 0);
      const action = frozen
        ? `<button type="button" class="mini" disabled title="${esc(reason || "色差已判，日晒测值冻结，禁止改测")}">🔒 已判冻结</button>`
        : `<button type="button" class="mini js-amend-pick" data-id="${r.id}">改测</button>`;
      html += `<tr class="${frozen ? "row-frozen" : ""}">
        <td>${esc(r.id)}</td>
        <td>${esc(r.test_no)}</td>
        <td>${esc(r.lot_no)}</td>
        <td>${esc(r.hours)}</td>
        <td>${esc(r.grade)}</td>
        <td>${statusHtml(r.status)}</td>
        <td>${lampHtml(e)}</td>
        <td class="reject-cell" title="${esc(reason)}">${rejectCell(reason)}</td>
        <td>${rc ? `<span class="reject-count">${rc}</span>` : '<span class="muted">0</span>'}</td>
        <td>${action}</td>
      </tr>`;
    }
    html += "</tbody></table>";
    host.innerHTML = html;
    host.querySelectorAll(".js-amend-pick").forEach((btn) => {
      btn.addEventListener("click", () => pickRow(Number(btn.dataset.id)));
    });
  }

  function boardTable(entries) {
    if (!entries || !entries.length) return "<p class='muted'>无</p>";
    let html = '<table class="data"><thead><tr><th>检测号</th><th>批号</th><th>小时</th><th>等级</th><th>状态</th><th>灯</th><th>拒因</th></tr></thead><tbody>';
    for (const e of entries) {
      const l = e.light || {};
      html += `<tr class="${e.frozen ? "row-frozen" : ""}">
        <td>${esc(l.test_no)}</td>
        <td>${esc(l.lot_no)}</td>
        <td>${esc(l.hours)}</td>
        <td>${esc(l.grade)}</td>
        <td>${statusHtml(l.status)}</td>
        <td>${lampHtml(e)}</td>
        <td class="reject-cell" title="${esc(e.reject_reason || "")}">${rejectCell(e.reject_reason)}</td>
      </tr>`;
    }
    return html + "</tbody></table>";
  }

  function renderBoards() {
    document.getElementById("board-frozen").innerHTML = boardTable(boardData && boardData.frozen);
    document.getElementById("board-editable").innerHTML = boardTable(boardData && boardData.editable);
    document.getElementById("count-frozen").textContent = String((boardData && boardData.counts.frozen) || 0);
    document.getElementById("count-editable").textContent = String((boardData && boardData.counts.editable) || 0);
  }

  function syncAmendInputs() {
    const sel = document.getElementById("amend-item");
    const opt = sel && sel.selectedOptions && sel.selectedOptions[0];
    if (!opt) return;
    document.getElementById("amend-hours").value = opt.dataset.hours || "";
    document.getElementById("amend-grade").value = opt.dataset.grade || "";
    const hint = document.getElementById("amend-hint");
    const e = entryById.get(Number(sel.value));
    if (hint) {
      hint.textContent = e && e.frozen
        ? (e.reject_reason || "该批色差已判，提交改测将被切流锁拒回刷，拒因写入日晒条。")
        : "选择一条可改测日晒记录后填入现行测值；提交后写口更新正式集合本行。";
    }
  }

  function renderAmendOptions() {
    const sel = document.getElementById("amend-item");
    const items = (listData && listData.items) || [];
    if (!sel) return;
    sel.innerHTML = items.map((r) => {
      const e = entryById.get(r.id);
      const frozen = !!(e && e.frozen);
      const label = `${r.test_no} · ${r.lot_no} · ${r.hours}h/${r.grade}（${r.status}）${frozen ? " · 已判冻结" : ""}`;
      return `<option value="${r.id}" data-hours="${esc(r.hours)}" data-grade="${esc(r.grade)}"${frozen ? " disabled" : ""}>${esc(label)}</option>`;
    }).join("");
    syncAmendInputs();
  }

  function pickRow(id) {
    const sel = document.getElementById("amend-item");
    if (!sel) return;
    sel.value = String(id);
    syncAmendInputs();
    const gradeInput = document.getElementById("amend-grade");
    if (gradeInput) gradeInput.focus();
    document.getElementById("amend-form")?.scrollIntoView({ behavior: "smooth", block: "center" });
  }

  async function refresh() {
    try {
      const [ld, bd] = await Promise.all([
        DF.api("GET", "/api/lights"),
        DF.api("GET", "/api/dye/light-board"),
      ]);
      listData = ld;
      boardData = bd;
      entryById.clear();
      for (const e of [...(bd.frozen || []), ...(bd.editable || [])]) {
        const id = e.light_id != null ? e.light_id : (e.light && e.light.id);
        if (id != null) entryById.set(Number(id), e);
      }
      renderFullTable();
      renderBoards();
      renderAmendOptions();
      const box = document.getElementById("summary-box");
      if (box) {
        box.textContent = JSON.stringify(
          { summary: ld.summary, page: ld.page, board_counts: bd.counts },
          null, 2,
        );
      }
      await DF.loadTriageHint("triage-hint");
    } catch (ex) {
      DF.flash(String(ex.message || ex), true);
    }
  }

  async function onAmendSubmit(e) {
    e.preventDefault();
    const form = e.target;
    const fd = new FormData(form);
    const id = String(fd.get("item_id") || "");
    if (!id) { DF.flash("请选择日晒记录", true); return; }
    const body = { hours: Number(fd.get("hours")), grade: Number(fd.get("grade")) };
    try {
      const data = await DF.api("POST", `/api/lights/${encodeURIComponent(id)}/amend`, body);
      DF.flash(`改测成功：${data.item.test_no} 现行测值已更新为 hours=${data.item.hours} grade=${data.item.grade}`, false);
      form.reset();
      await refresh();
    } catch (ex) {
      // 409 拒因即日晒条上的拒因；刷新后表格/拆板显示最新拒因与拒次
      DF.flash(`改测被拒：${ex.message || ex}`, true);
      await refresh();
    }
  }

  async function onCreateSubmit(e) {
    e.preventDefault();
    const form = e.target;
    const fd = new FormData(form);
    const body = {};
    for (const [k, v] of fd.entries()) {
      body[k] = (k === "hours" || k === "grade") ? Number(v) : v;
    }
    try {
      await DF.api("POST", "/api/lights", body);
      DF.flash("日晒记录写入成功", false);
      form.reset();
      await refresh();
    } catch (ex) {
      DF.flash(String(ex.message || ex), true);
      await refresh();
    }
  }

  async function onCross() {
    const lot = document.getElementById("cross-lot")?.value?.trim();
    if (!lot) { DF.flash("请填写坯布批号", true); return; }
    try {
      const cross = await DF.api("GET", `/api/lot/${encodeURIComponent(lot)}/cross`);
      const report = await DF.api("GET", `/api/dye/report/${encodeURIComponent(lot)}`);
      const out = document.getElementById("cross-out");
      if (out) out.textContent = JSON.stringify({ cross, report }, null, 2);
    } catch (ex) {
      DF.flash(String(ex.message || ex), true);
    }
  }

  async function run() {
    session = await DF.loadSession("lights");
    if (!session) return;
    if (!session.can_write) {
      const sel = document.getElementById("amend-item");
      if (sel) sel.disabled = true;
    }
    document.getElementById("btn-refresh")?.addEventListener("click", refresh);
    document.getElementById("amend-item")?.addEventListener("change", syncAmendInputs);
    document.getElementById("amend-form")?.addEventListener("submit", onAmendSubmit);
    document.getElementById("action-form")?.addEventListener("submit", onCreateSubmit);
    document.getElementById("btn-cross")?.addEventListener("click", onCross);
    await refresh();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", run);
  else run();
})();
