/* 温故 WenGu 本地校对台 —— 无框架、无外部资源，离线可用 */
(function () {
  "use strict";

  const state = {
    meta: null,
    drafts: [],
    currentDraftId: null,
    draftStartedAt: 0,
    classId: null,
    cards: [],
    marks: new Map(),
    tab: "review",
    submitting: false,
    editingCardId: null,
  };

  const $ = (id) => document.getElementById(id);

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function todayIso() {
    const now = new Date();
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, "0");
    const d = String(now.getDate()).padStart(2, "0");
    return `${y}-${m}-${d}`;
  }

  async function api(path, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    if (opts.body !== undefined && typeof opts.body !== "string") {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const response = await fetch(path, opts);
    let data = null;
    try {
      data = await response.json();
    } catch (err) {
      data = null;
    }
    if (!response.ok) {
      const message = (data && data.error) || `请求失败（HTTP ${response.status}）`;
      throw new Error(message);
    }
    return data;
  }

  let toastTimer = null;
  function toast(message) {
    const el = $("toast");
    el.textContent = message;
    el.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2200);
  }

  // ------------------------------------------------------------------
  // 元数据
  // ------------------------------------------------------------------
  function classById(classId) {
    if (!state.meta) return null;
    return state.meta.classes.find((c) => c.id === classId) || null;
  }

  function studentName(classId, studentId) {
    const cls = classById(classId);
    if (!cls) return `学生 #${studentId}`;
    const stu = cls.students.find((s) => s.id === studentId);
    return stu ? stu.name : `学生 #${studentId}`;
  }

  async function refreshMeta() {
    state.meta = await api("/api/meta");
    $("stat-pending").textContent = state.meta.stats.pending_drafts;
    $("stat-cards").textContent = state.meta.stats.active_cards;

    // 批量录入的班级选择
    const classSelect = $("g-class");
    const previous = state.classId;
    classSelect.innerHTML = state.meta.classes
      .map((c) => `<option value="${c.id}">${esc(c.name)}</option>`)
      .join("");
    if (state.meta.classes.length === 0) {
      state.classId = null;
    } else if (previous && state.meta.classes.some((c) => c.id === previous)) {
      state.classId = previous;
      classSelect.value = String(previous);
    } else {
      state.classId = state.meta.classes[0].id;
      classSelect.value = String(state.classId);
    }

    renderCauseOptions();
    renderKnowledgeOptions();

    const lastConfirmed = state.meta.stats.last_confirmed;
    const undoBtn = $("btn-undo-confirm");
    undoBtn.disabled = !lastConfirmed;
    undoBtn.title = lastConfirmed
      ? `撤销最近一次确认：草稿 #${lastConfirmed.draft_id} → 卡片 #${lastConfirmed.card_id}`
      : "暂无可撤销的确认记录";

    const lastBatch = state.meta.stats.last_review_batch;
    const undoGradesBtn = $("btn-undo-grades");
    undoGradesBtn.disabled = !lastBatch;
    undoGradesBtn.title = lastBatch
      ? `撤销最近一次批量录入（批次 #${lastBatch.id}，${lastBatch.entry_count} 张卡，复习日期 ${lastBatch.reviewed_on}）`
      : "暂无可撤销的批量录入提交";
  }

  function renderCauseOptions() {
    const group = $("cause-group");
    group.innerHTML = state.meta.causes
      .map(
        (cause) =>
          `<label title="${esc(cause.description)}"><input type="radio" name="cause" value="${esc(
            cause.value
          )}"><span>${esc(cause.label)}</span></label>`
      )
      .join("");
    $("edit-cause").innerHTML = state.meta.causes
      .map((cause) => `<option value="${esc(cause.value)}">${esc(cause.label)}</option>`)
      .join("");
  }

  function renderKnowledgeOptions() {
    const options = ['<option value="">（暂不标注知识点）</option>'];
    for (const point of state.meta.knowledge_points) {
      options.push(`<option value="${point.id}">${esc(point.path)}</option>`);
    }
    const html = options.join("");
    $("f-point").innerHTML = html;
    $("edit-point").innerHTML = html;
  }

  function renderStudentOptionsInto(select, classId) {
    const cls = classById(classId);
    const students = cls ? cls.students : [];
    select.innerHTML =
      '<option value="">请选择学生</option>' +
      students
        .map((s) => `<option value="${s.id}">${esc(s.name)}${s.student_no ? "（" + esc(s.student_no) + "）" : ""}</option>`)
        .join("");
  }

  function renderStudentOptions(classId) {
    renderStudentOptionsInto($("f-student"), classId);
  }

  // ------------------------------------------------------------------
  // 校对队列
  // ------------------------------------------------------------------
  async function loadDrafts(preferredId) {
    const data = await api("/api/drafts?status=pending");
    state.drafts = data.drafts;
    $("queue-count").textContent = state.drafts.length ? `共 ${state.drafts.length} 题` : "";
    $("stat-pending").textContent = state.drafts.length;

    let targetId = null;
    if (preferredId && state.drafts.some((d) => d.id === preferredId)) {
      targetId = preferredId;
    } else if (state.currentDraftId && state.drafts.some((d) => d.id === state.currentDraftId)) {
      targetId = state.currentDraftId;
    } else if (state.drafts.length) {
      targetId = state.drafts[0].id;
    }
    openDraft(targetId);
  }

  function renderDraftList() {
    const list = $("draft-list");
    list.innerHTML = "";
    if (!state.drafts.length) {
      const tip = document.createElement("div");
      tip.className = "empty-tip";
      tip.textContent = "暂无待校对草稿。";
      list.appendChild(tip);
      return;
    }
    for (const draft of state.drafts) {
      const cls = classById(draft.class_id);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "draft-item" + (draft.id === state.currentDraftId ? " active" : "");
      const idx = document.createElement("span");
      idx.className = "idx";
      idx.textContent = String(draft.region_index + 1);
      const txt = document.createElement("span");
      txt.className = "txt";
      const title = document.createElement("b");
      const preview = (draft.ocr_text || "（无 OCR 文本）").replace(/\s+/g, " ").trim();
      title.textContent = preview ? preview.slice(0, 14) : "（空白初稿）";
      const sub = document.createElement("small");
      sub.textContent = `${cls ? cls.name : "班级 #" + draft.class_id} · 批次 #${draft.batch_id}`;
      txt.appendChild(title);
      txt.appendChild(sub);
      btn.appendChild(idx);
      btn.appendChild(txt);
      btn.addEventListener("click", () => openDraft(draft.id));
      list.appendChild(btn);
    }
  }

  function showEditorEmpty() {
    state.currentDraftId = null;
    $("editor-body").hidden = true;
    $("editor-empty").hidden = false;
    renderDraftList();
  }

  function openDraft(draftId) {
    const draft = state.drafts.find((d) => d.id === draftId);
    if (!draft) {
      showEditorEmpty();
      return;
    }
    state.currentDraftId = draft.id;
    state.draftStartedAt = performance.now();
    $("draft-timer").textContent = "0.0";

    const cls = classById(draft.class_id);
    $("draft-title").textContent = `第 ${draft.region_index + 1} 题`;
    const confidence =
      draft.ocr_confidence == null ? "待人工校对" : `OCR 置信度 ${(draft.ocr_confidence * 100).toFixed(0)}%`;
    $("draft-meta").textContent = `${cls ? cls.name : "班级 #" + draft.class_id} · 批次 #${draft.batch_id} · 引擎 ${
      draft.engine
    } · ${confidence}`;

    const image = $("draft-image");
    image.src = `${draft.image_url}?t=${Date.now()}`;
    image.alt = `第 ${draft.region_index + 1} 题题块预览`;

    $("f-stem").value = draft.ocr_text || "";
    $("f-answer").value = "";
    $("f-analysis").value = "";
    $("f-point").value = "";
    $("f-difficulty").value = "3";
    $("difficulty-value").textContent = "3";
    document.querySelectorAll('input[name="cause"]').forEach((radio) => (radio.checked = false));
    document.querySelector('input[name="scope"][value="common"]').checked = true;
    renderStudentOptions(draft.class_id);
    syncStudentSelect();
    setFormMessage("", "");

    $("editor-empty").hidden = true;
    $("editor-body").hidden = false;
    renderDraftList();
    $("f-stem").focus();
  }

  function nextPendingIdAfter(draftId) {
    const index = state.drafts.findIndex((d) => d.id === draftId);
    if (index < 0) return null;
    return state.drafts[index + 1] ? state.drafts[index + 1].id : null;
  }

  function syncStudentSelect() {
    const personal = document.querySelector('input[name="scope"]:checked').value === "personal";
    const studentSelect = $("f-student");
    studentSelect.disabled = !personal;
    if (!personal) studentSelect.value = "";
  }

  function setFormMessage(message, kind) {
    const el = $("form-msg");
    el.textContent = message || "";
    el.className = "form-msg" + (kind ? " " + kind : "");
  }

  async function onConfirmSubmit(event) {
    event.preventDefault();
    if (state.submitting || !state.currentDraftId) return;
    const draftId = state.currentDraftId;
    const stem = $("f-stem").value.trim();
    const answer = $("f-answer").value.trim();
    const analysis = $("f-analysis").value.trim();
    const causeRadio = document.querySelector('input[name="cause"]:checked');
    const scope = document.querySelector('input[name="scope"]:checked').value;
    const studentValue = $("f-student").value;
    const pointValue = $("f-point").value;
    const difficulty = parseInt($("f-difficulty").value, 10);

    if (!stem) {
      setFormMessage("请先核对题干：题干不能为空。", "error");
      $("f-stem").focus();
      return;
    }
    if (!answer) {
      setFormMessage("请填写答案（会印在答案页，学生不会提前看到）。", "error");
      $("f-answer").focus();
      return;
    }
    if (!causeRadio) {
      setFormMessage("请选择错因（可按 Alt+1 ~ Alt+4 快速选择）。", "error");
      return;
    }
    if (scope === "personal" && !studentValue) {
      setFormMessage("已选“个人错题”，请选择是哪位学生。", "error");
      $("f-student").focus();
      return;
    }

    const payload = {
      stem: stem,
      answer: answer,
      analysis: analysis,
      cause: causeRadio.value,
      knowledge_point_ids: pointValue ? [parseInt(pointValue, 10)] : [],
      difficulty: difficulty,
      student_id: scope === "personal" ? parseInt(studentValue, 10) : null,
    };
    const nextId = nextPendingIdAfter(draftId);
    state.submitting = true;
    $("btn-confirm").disabled = true;
    setFormMessage("正在保存…", "");
    try {
      const result = await api(`/api/drafts/${draftId}/confirm`, { method: "POST", body: payload });
      const elapsed = ((performance.now() - state.draftStartedAt) / 1000).toFixed(1);
      toast(`已入库为错题卡 #${result.card_id}（本题 ${elapsed} 秒）`);
      await refreshMeta();
      state.currentDraftId = null;
      await loadDrafts(nextId);
      await loadCards();
    } catch (err) {
      setFormMessage(err.message, "error");
    } finally {
      state.submitting = false;
      $("btn-confirm").disabled = false;
    }
  }

  async function onRejectClick() {
    if (!state.currentDraftId || state.submitting) return;
    const draftId = state.currentDraftId;
    if (!window.confirm("确定忽略这道题吗？记录会保留但不再进入校对队列。")) return;
    const nextId = nextPendingIdAfter(draftId);
    state.submitting = true;
    try {
      await api(`/api/drafts/${draftId}/reject`, { method: "POST", body: {} });
      toast("已忽略该草稿");
      await refreshMeta();
      state.currentDraftId = null;
      await loadDrafts(nextId);
    } catch (err) {
      setFormMessage(err.message, "error");
    } finally {
      state.submitting = false;
    }
  }

  async function onUndoConfirmClick() {
    if (state.submitting) return;
    const last = state.meta && state.meta.stats.last_confirmed;
    if (!last) {
      toast("没有可撤销的确认记录");
      return;
    }
    if (
      !window.confirm(
        `撤销最近一次确认？卡片 #${last.card_id} 将被删除，草稿 #${last.draft_id} 回到待校对队列。`
      )
    ) {
      return;
    }
    state.submitting = true;
    $("btn-undo-confirm").disabled = true;
    try {
      const result = await api("/api/drafts/undo-last", { method: "POST", body: {} });
      toast(`已撤销确认：卡片 #${result.card_id} 已删除，草稿已回到待校对`);
      state.currentDraftId = null;
      await refreshMeta();
      await loadDrafts(result.draft_id);
      await loadCards();
    } catch (err) {
      toast(`撤销失败：${err.message}`);
      await refreshMeta();
    } finally {
      state.submitting = false;
    }
  }

  // ------------------------------------------------------------------
  // 批量录入对错
  // ------------------------------------------------------------------
  async function loadCards() {
    if (!state.classId) {
      state.cards = [];
      renderCards();
      return;
    }
    const params = new URLSearchParams({ class_id: String(state.classId) });
    const scope = $("g-scope").value;
    if (scope) params.set("scope", scope);
    const data = await api(`/api/cards?${params.toString()}`);
    state.cards = data.cards.slice().sort((a, b) => {
      if (a.due_date !== b.due_date) return a.due_date < b.due_date ? -1 : 1;
      return a.id - b.id;
    });
    for (const cardId of Array.from(state.marks.keys())) {
      if (!state.cards.some((c) => c.id === cardId)) state.marks.delete(cardId);
    }
    renderCards();
  }

  function dueCellText(card) {
    const reviewDate = $("g-date").value || todayIso();
    const due = card.due_date || "—";
    return { due, overdue: due !== "—" && due <= reviewDate };
  }

  function renderCards() {
    const tbody = $("grade-tbody");
    tbody.innerHTML = "";
    const table = document.querySelector(".grade-table");
    const empty = $("grade-empty");
    if (!state.cards.length) {
      table.style.display = "none";
      empty.hidden = false;
    } else {
      table.style.display = "";
      empty.hidden = true;
    }
    for (const card of state.cards) {
      const tr = document.createElement("tr");
      tr.dataset.cardId = String(card.id);
      const due = dueCellText(card);
      const owner =
        card.scope === "common"
          ? '<span class="owner-tag">班级共性</span>'
          : `<span class="owner-tag personal">个人 · ${esc(studentName(card.class_id, card.student_id))}</span>`;
      const masteredTag = card.mastered ? ' <span class="owner-tag mastered">已掌握</span>' : "";
      const pointPath = card.primary_point_path ? esc(card.primary_point_path) : "未标注知识点";
      tr.innerHTML = `
        <td class="col-id">${card.id}</td>
        <td class="stem-cell">
          <div class="stem" title="${esc(card.stem)}">${esc(card.stem)}</div>
          <small>${esc(card.cause_label)} · 难度 ${card.difficulty} · ${pointPath} · 已复习 ${card.total_reviews} 次</small>
        </td>
        <td class="col-owner">${owner}${masteredTag}</td>
        <td class="col-date ${due.overdue ? "due-overdue" : "due-soon"}">${esc(due.due)}${due.overdue ? "（到期）" : ""}</td>
        <td class="col-mastery">
          <div class="mastery-bar">
            <div class="mastery-track"><div class="mastery-fill" style="width:${Math.max(0, Math.min(100, card.mastery))}%"></div></div>
            <span>${card.mastery}</span>
          </div>
        </td>
        <td class="col-mark">
          <div class="mark-group">
            <button type="button" class="mark-btn correct" data-mark="correct">对</button>
            <button type="button" class="mark-btn incorrect" data-mark="incorrect">错</button>
          </div>
          <button type="button" class="edit-card-btn" title="编辑这张卡片的题干、答案、知识点或归属">编辑</button>
        </td>`;
      tr.querySelectorAll(".mark-btn").forEach((btn) => {
        btn.addEventListener("click", () => setMark(card.id, btn.dataset.mark));
      });
      tr.querySelector(".edit-card-btn").addEventListener("click", () => openCardEdit(card));
      tbody.appendChild(tr);
      updateRowMark(card.id);
    }
    updateGradingSummary();
  }

  function setMark(cardId, grade) {
    if (state.marks.get(cardId) === grade) {
      state.marks.delete(cardId); // 再点一次取消
    } else {
      state.marks.set(cardId, grade);
    }
    updateRowMark(cardId);
    updateGradingSummary();
  }

  function updateRowMark(cardId) {
    const tr = $("grade-tbody").querySelector(`tr[data-card-id="${cardId}"]`);
    if (!tr) return;
    const mark = state.marks.get(cardId);
    tr.classList.toggle("marked-correct", mark === "correct");
    tr.classList.toggle("marked-incorrect", mark === "incorrect");
    tr.querySelectorAll(".mark-btn").forEach((btn) => {
      btn.classList.toggle("on", btn.dataset.mark === mark);
    });
  }

  function updateGradingSummary() {
    const count = state.marks.size;
    $("marked-count").textContent = `已标记 ${count} 条`;
    $("grading-count").textContent = state.cards.length
      ? `共 ${state.cards.length} 张卡片 · 到期 ${state.cards.filter((c) => dueCellText(c).overdue).length} 张`
      : "";
    $("btn-submit-grades").disabled = count === 0;
  }

  async function onUndoGradesClick() {
    if (state.submitting) return;
    const last = state.meta && state.meta.stats.last_review_batch;
    if (!last) {
      toast("没有可撤销的批量录入");
      return;
    }
    if (
      !window.confirm(
        `撤销最近一次批量录入（批次 #${last.id}，共 ${last.entry_count} 张卡）？\n该批复习记录会被删除，相关卡片的下次复习日期与掌握度恢复到提交前。`
      )
    ) {
      return;
    }
    state.submitting = true;
    $("btn-undo-grades").disabled = true;
    try {
      const result = await api("/api/reviews/undo-last", { method: "POST", body: {} });
      const box = $("grade-result");
      box.hidden = false;
      box.innerHTML = `<b>已撤销批次 #${result.batch_id} 的批量录入（复习日期 ${esc(
        result.reviewed_on
      )}，共 ${result.restored_count} 张卡）。</b>相关卡片的复习记录已删除，调度状态已恢复到提交前。`;
      toast(`已撤销批量录入：${result.restored_count} 张卡已恢复`);
      await refreshMeta();
      await loadCards();
    } catch (err) {
      const box = $("grade-result");
      box.hidden = false;
      box.innerHTML = `<b>撤销失败：</b>${esc(err.message)}（数据未改变）`;
      await refreshMeta();
    } finally {
      state.submitting = false;
    }
  }

  async function submitGrades() {
    if (!state.marks.size) return;
    const reviewedOn = $("g-date").value || todayIso();
    if (!/^\d{4}-\d{2}-\d{2}$/.test(reviewedOn)) {
      toast("请先选择正确的复习日期");
      return;
    }
    const entries = Array.from(state.marks.entries()).map(([cardId, grade]) => ({
      card_id: Number(cardId),
      grade,
    }));
    const button = $("btn-submit-grades");
    button.disabled = true;
    try {
      const result = await api("/api/reviews/batch", {
        method: "POST",
        body: { reviewed_on: reviewedOn, entries },
      });
      const outcomes = result.outcomes;
      const correct = outcomes.filter((o) => o.grade === "correct").length;
      const incorrect = outcomes.length - correct;
      const details = outcomes
        .map(
          (o) =>
            `<li>卡片 #${o.card_id} · ${o.grade === "correct" ? "答对" : "答错"} → 下次复习 ${esc(
              o.due_after
            )}（间隔 ${o.interval_after} 天，掌握度 ${o.mastery_after}）</li>`
        )
        .join("");
      const box = $("grade-result");
      box.hidden = false;
      box.innerHTML = `<b>已录入 ${outcomes.length} 条结果（答对 ${correct} / 答错 ${incorrect}）。</b>调度引擎已更新下次复习日期：<ul class="result-list">${details}</ul><div class="result-hint">如发现点错，可点上方「撤销上次提交」恢复本批所有卡片状态。</div>`;
      state.marks.clear();
      toast(`批量录入成功：共 ${outcomes.length} 条`);
      await refreshMeta();
      await loadCards();
    } catch (err) {
      const box = $("grade-result");
      box.hidden = false;
      box.innerHTML = `<b>录入失败：</b>${esc(err.message)}（本批未生效，请检查后重试）`;
      button.disabled = false;
    }
  }

  // ------------------------------------------------------------------
  // 编辑错题卡片（弹层）
  // ------------------------------------------------------------------
  function syncEditStudentSelect() {
    const personal = document.querySelector('input[name="edit-scope"]:checked').value === "personal";
    const select = $("edit-student");
    select.disabled = !personal;
    if (!personal) select.value = "";
  }

  function setEditMessage(message, kind) {
    const el = $("edit-msg");
    el.textContent = message || "";
    el.className = "form-msg" + (kind ? " " + kind : "");
  }

  function openCardEdit(card) {
    state.editingCardId = card.id;
    $("edit-card-id").textContent = `#${card.id}`;
    $("edit-stem").value = card.stem || "";
    $("edit-answer").value = card.answer || "";
    $("edit-analysis").value = card.analysis || "";
    $("edit-cause").value = card.cause || "";
    const pointId =
      card.knowledge_points && card.knowledge_points.length
        ? String(card.knowledge_points[0].point_id)
        : "";
    const pointSelect = $("edit-point");
    pointSelect.value = Array.from(pointSelect.options).some((opt) => opt.value === pointId) ? pointId : "";
    const difficulty = card.difficulty || 3;
    $("edit-difficulty").value = String(difficulty);
    $("edit-difficulty-value").textContent = String(difficulty);
    renderStudentOptionsInto($("edit-student"), card.class_id);
    const personal = card.scope === "personal";
    document.querySelector('input[name="edit-scope"][value="personal"]').checked = personal;
    document.querySelector('input[name="edit-scope"][value="common"]').checked = !personal;
    syncEditStudentSelect();
    if (personal && card.student_id != null) $("edit-student").value = String(card.student_id);
    setEditMessage("", "");
    const dialog = $("card-edit-dialog");
    if (typeof dialog.showModal === "function") {
      if (!dialog.open) dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
    $("edit-stem").focus();
  }

  function closeCardEdit() {
    const dialog = $("card-edit-dialog");
    if (typeof dialog.close === "function" && dialog.open) dialog.close();
    else dialog.removeAttribute("open");
    state.editingCardId = null;
  }

  async function onEditSubmit(event) {
    event.preventDefault();
    if (state.editingCardId == null) return;
    const cardId = state.editingCardId;
    const stem = $("edit-stem").value.trim();
    const answer = $("edit-answer").value.trim();
    const analysis = $("edit-analysis").value.trim();
    const cause = $("edit-cause").value;
    const pointValue = $("edit-point").value;
    const difficulty = parseInt($("edit-difficulty").value, 10);
    const scope = document.querySelector('input[name="edit-scope"]:checked').value;
    const studentValue = $("edit-student").value;
    if (!stem) {
      setEditMessage("题干不能为空。", "error");
      $("edit-stem").focus();
      return;
    }
    if (!answer) {
      setEditMessage("答案不能为空。", "error");
      $("edit-answer").focus();
      return;
    }
    if (!cause) {
      setEditMessage("请选择错因。", "error");
      return;
    }
    if (scope === "personal" && !studentValue) {
      setEditMessage("已选“个人错题”，请选择是哪位学生。", "error");
      $("edit-student").focus();
      return;
    }
    const payload = {
      stem: stem,
      answer: answer,
      analysis: analysis,
      cause: cause,
      knowledge_point_ids: pointValue ? [parseInt(pointValue, 10)] : [],
      difficulty: difficulty,
      student_id: scope === "personal" ? parseInt(studentValue, 10) : null,
    };
    const button = $("btn-edit-save");
    button.disabled = true;
    setEditMessage("正在保存…", "");
    try {
      await api(`/api/cards/${cardId}/update`, { method: "POST", body: payload });
      closeCardEdit();
      toast(`卡片 #${cardId} 已更新`);
      await refreshMeta();
      await loadCards();
    } catch (err) {
      setEditMessage(err.message, "error");
    } finally {
      button.disabled = false;
    }
  }

  // ------------------------------------------------------------------
  // 标签页与事件绑定
  // ------------------------------------------------------------------
  function switchTab(tab) {
    state.tab = tab;
    if (window.history && history.replaceState) {
      history.replaceState(null, "", tab === "grading" ? "#grading" : "#review");
    }
    document.querySelectorAll(".tab").forEach((btn) => btn.classList.toggle("active", btn.dataset.tab === tab));
    document.querySelectorAll(".panel").forEach((panel) => panel.classList.toggle("active", panel.id === `panel-${tab}`));
    $("tab-hint").textContent =
      tab === "review"
        ? "快捷键：Ctrl + Enter 确认入库；Alt + 1~4 选择错因；确认后自动跳到下一题"
        : "先选班级与复习日期，逐题点选“对 / 错”，再提交本批；点错可点「撤销上次提交」恢复";
    if (tab === "grading") loadCards().catch((err) => toast(err.message));
  }

  function bindEvents() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });
    $("review-form").addEventListener("submit", onConfirmSubmit);
    $("btn-reject").addEventListener("click", onRejectClick);
    $("btn-undo-confirm").addEventListener("click", onUndoConfirmClick);
    $("card-edit-form").addEventListener("submit", onEditSubmit);
    $("btn-edit-close").addEventListener("click", closeCardEdit);
    $("btn-edit-cancel").addEventListener("click", closeCardEdit);
    const editDialog = $("card-edit-dialog");
    editDialog.addEventListener("close", () => {
      state.editingCardId = null;
    });
    editDialog.addEventListener("click", (event) => {
      if (event.target === editDialog) closeCardEdit();
    });
    document.querySelectorAll('input[name="edit-scope"]').forEach((radio) => {
      radio.addEventListener("change", syncEditStudentSelect);
    });
    $("edit-difficulty").addEventListener("input", () => {
      $("edit-difficulty-value").textContent = $("edit-difficulty").value;
    });
    document.querySelectorAll('input[name="scope"]').forEach((radio) => {
      radio.addEventListener("change", syncStudentSelect);
    });
    document.querySelectorAll('input[name="cause"]').forEach((radio) => {
      radio.addEventListener("change", () => setFormMessage("", ""));
    });
    $("f-difficulty").addEventListener("input", () => {
      $("difficulty-value").textContent = $("f-difficulty").value;
    });
    $("g-class").addEventListener("change", () => {
      state.classId = parseInt($("g-class").value, 10);
      state.marks.clear();
      loadCards().catch((err) => toast(err.message));
    });
    $("g-scope").addEventListener("change", () => {
      state.marks.clear();
      loadCards().catch((err) => toast(err.message));
    });
    $("g-date").addEventListener("change", () => {
      renderCards();
    });
    $("btn-mark-all-correct").addEventListener("click", () => {
      for (const card of state.cards) {
        state.marks.set(card.id, "correct");
        updateRowMark(card.id);
      }
      updateGradingSummary();
    });
    $("btn-clear-marks").addEventListener("click", () => {
      state.marks.clear();
      for (const card of state.cards) updateRowMark(card.id);
      updateGradingSummary();
    });
    $("btn-submit-grades").addEventListener("click", submitGrades);
    $("btn-undo-grades").addEventListener("click", onUndoGradesClick);

    document.addEventListener("keydown", (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        if (state.tab === "review" && state.currentDraftId) {
          event.preventDefault();
          $("review-form").requestSubmit();
        }
      } else if (event.altKey && state.tab === "review" && state.currentDraftId) {
        const index = ["1", "2", "3", "4"].indexOf(event.key);
        if (index >= 0) {
          const radios = document.querySelectorAll('input[name="cause"]');
          if (radios[index]) {
            event.preventDefault();
            radios[index].checked = true;
            setFormMessage("", "");
          }
        }
      }
    });
  }

  function startTimer() {
    setInterval(() => {
      if (state.tab === "review" && state.currentDraftId) {
        const seconds = (performance.now() - state.draftStartedAt) / 1000;
        $("draft-timer").textContent = seconds.toFixed(1);
      }
    }, 100);
  }

  async function init() {
    $("g-date").value = todayIso();
    bindEvents();
    startTimer();
    try {
      await refreshMeta();
      await loadDrafts();
      await loadCards();
      if ((location.hash || "").replace("#", "") === "grading") switchTab("grading");
    } catch (err) {
      toast(`加载失败：${err.message}`);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
