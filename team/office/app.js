const STORAGE_KEY = "wasitx-office-board-v1";
const REPORT_VIEW_KEY = "wasitx-office-last-report-view-v1";
const EMAIL_SEND_CARD_HIDDEN_KEY = "wasitx-office-email-send-card-hidden-v1";
const EMAIL_HISTORY_HIDDEN_KEY = "wasitx-office-email-history-hidden-v1";
const HIRE_CARD_HIDDEN_KEY = "wasitx-office-hire-card-hidden-v1";
const ADMIN_CARD_HIDDEN_PREFIX = "wasitx-office-admin-card-hidden-v1:";
const SEED_BOARD = {
  version: 1, updated_at: "",
  staff: [
    { id: "ceo", name: "Sam", department: "المدير التنفيذي", status: "مفعّل", session_status: "هذه المحادثة", employment_status: "مفعّل", current_task: "إدارة الشركة ومراجعة تقارير الأقسام", jd_file: "ceo.md", updated_at: "" },
    { id: "hr", name: "Nina", department: "الموارد البشرية", status: "مُعيّنة — الجلسة لم تبدأ", session_status: "لم تبدأ", employment_status: "مُعيّنة", current_task: "مراجعة الأوصاف الوظيفية وتعيين الأدوار الأربعة", jd_file: "hr.md", updated_at: "" },
    { id: "research", name: "Noortje", department: "الباحثة", status: "شاغر", session_status: "غير مفعّل", employment_status: "شاغر", current_task: "", jd_file: "research.md", updated_at: "" },
    { id: "suppliers", name: "Jalal", department: "باحث الموردين", status: "شاغر", session_status: "غير مفعّل", employment_status: "شاغر", current_task: "", jd_file: "suppliers.md", updated_at: "" },
    { id: "customers", name: "Yahay", department: "باحث الشراء", status: "شاغر", session_status: "غير مفعّل", employment_status: "شاغر", current_task: "", jd_file: "customers.md", updated_at: "" },
    { id: "deals", name: "Maria", department: "منسقة الصفقات", status: "شاغر", session_status: "غير مفعّل", employment_status: "شاغر", current_task: "", jd_file: "deals.md", updated_at: "" },
  ],
  events: [],
  tasks: [{ id: "onboarding-team", title: "مراجعة الأوصاف الوظيفية وتعيين الأدوار الأربعة", assignee: "hr", status: "جاهزة", priority: "عالية", created_at: "2026-11-27", updated_at: "", deliverable: "اعتماد وصف كل وظيفة وتجهيز ملفات انضمامها", blocked_reason: "جلسة مديرة الموارد البشرية لم تبدأ بعد" }],
  needs: [{ id: "business-focus", task_id: "onboarding-team", question: "ما أول منتج أو خدمة وسوق تريد أن تبدأ بهما الوساطة؟ وهل لديك طلب أو عرض حقيقي نبدأ منه؟", context: "يساعد ذلك على تخصيص الأوصاف وخطة التعيين وبدء البحث على نطاق محدد.", options: [], status: "open", requested_at: "2026-11-27", decision: "", decided_at: "" }],
  recent: [],
};
const ROLE_META = {
  ceo: { icon: "♔", label: "المدير التنفيذي" },
  hr: { icon: "♙", label: "مديرة الموارد البشرية" },
  research: { icon: "⌕", label: "الباحثة" },
  suppliers: { icon: "◈", label: "باحث الموردين" },
  customers: { icon: "◎", label: "باحث الشراء" },
  deals: { icon: "⇄", label: "منسقة الصفقات" },
};
let board = null;
let toastTimer;
let gmailConfigured = false;
let gmailAccount = "libyason76@gmail.com";
let selectedEmailReportTaskId = null;
let emailRecipientTaskId = null;

const ROOM_BASE_IMAGE = "assets/office-team-room.png";
const ROOM_POSES = { ceo:"assets/office-sam-standing.png", hr:"assets/office-noortje-standing.png", research:"assets/office-nina-standing.png", suppliers:"assets/office-jalal-standing.png", customers:"assets/office-yahay-standing.png", deals:"assets/office-maria-standing.png" };
let selectedEmployeeId = "ceo";
let selectedEmployeeStanding = false;
let selectedTaskDetailId = null;
let activeRunSnapshot = null;
let selectedReportId = null;
let renderedReportId = null;
let transientReportEntries = [];
let renderedNeedsSignature = null;
const NEED_DRAFTS = new Map();
let activeRoomLayer = "a";
let currentRoomImage = ROOM_BASE_IMAGE;
const $ = (selector) => document.querySelector(selector);
const escapeHtml = (value = "") => String(value).replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
const dateNow = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};
const timeNow = () => {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: "Europe/Berlin", hour: "numeric", minute: "2-digit", hour12: true }).formatToParts(new Date());
  const get = (type) => parts.find((part) => part.type === type)?.value || "";
  return `${dateNow()} ${get("hour")}:${get("minute")} ${get("dayPeriod") === "AM" ? "ص" : "م"}`;
};

function showToast(message) {
  const el = $("#toast");
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2800);
}

function employeeName(id) {
  return board?.staff.find((person) => person.id === id)?.name || ROLE_META[id]?.label || "غير محدد";
}

function statusClass(person) {
  if (person.employment_status === "شاغر") return "vacant";
  if (person.id === "hr") return "first";
  if (person.session_status === "مفعّل") return "active";
  if (person.employment_status === "مُعيّن") return "assigned";
  return "";
}

function renderStats() {
  const staff = board.staff || [];
  const roles = staff.filter((p) => !["ceo", "hr"].includes(p.id));
  const active = staff.filter((p) => p.session_status === "مفعّل").length;
  const vacancies = roles.filter((p) => p.employment_status === "شاغر").length;
  const needs = (board.needs || []).filter((n) => n.status === "open");
  $("#stat-approved").textContent = `${roles.length + 1}`;
  $("#stat-active").textContent = `${active}`;
  $("#stat-vacancies").textContent = `${vacancies}`;
  $("#stat-needs").textContent = `${needs.length}`;
  const approvalLink=$("#office-approval-link"); if(approvalLink){approvalLink.hidden=!needs.length; $("#office-approval-count").textContent=String(needs.length);}
  $("#nav-staff-count").textContent = `${staff.length - 1}`;
  $("#nav-task-count").textContent = `${(board.tasks || []).filter((t) => !["مكتملة", "ملغاة"].includes(t.status)).length}`;
  $("#nav-needs-count").textContent = `${needs.length}`;
  $("#needs-badge").textContent = `${needs.length}`;
  $("#footer-version").textContent = `النسخة ${board.version ?? "—"}`;
  const updated = board.updated_at ? `آخر تحديث ${board.updated_at}` : "متصل باللوحة المحلية";
  $("#last-updated").innerHTML = `<span class="pulse"></span>${escapeHtml(updated)}`;
}

function renderStaff() {
  const staff = board.staff || [];
  $("#staff-grid").innerHTML = staff.filter((p) => p.id !== "ceo").map((person) => {
    const meta = ROLE_META[person.id] || { icon: "♙" };
    const stateClass = statusClass(person);
    const isHr = person.id === "hr";
    const status = person.employment_status === "شاغر" ? "وظيفة شاغرة" : person.status;
    const task = person.current_task || (person.employment_status === "شاغر" ? "بانتظار التعيين وبدء الجلسة" : "لا توجد مهمة مسجلة");
    return `<article class="staff-card ${isHr ? "hr-card" : ""}">
      <div class="desk-strip"></div><div class="staff-avatar ${person.employment_status === "شاغر" ? "vacant" : ""}">${meta.icon}</div>
      <div class="staff-body"><div class="staff-top"><div><div class="staff-name">${escapeHtml(person.name)}</div><div class="staff-dept">${escapeHtml(person.department)}</div></div><span class="staff-status ${stateClass}"><i class="mini-dot"></i>${escapeHtml(status)}</span></div>
      <div class="staff-task">${escapeHtml(task)}</div><div class="staff-actions"><button class="tiny-link" data-jd="${escapeHtml(person.jd_file || `${person.id}.md`)}">الوصف الوظيفي ←</button></div></div>
    </article>`;
  }).join("");
}

function renderTasks() {
  const tasks = board.tasks || [];
  const groups = {
    ready: tasks.filter((t) => ["جاهزة", "جاهزة للتعيين"].includes(t.status)),
    doing: tasks.filter((t) => t.status === "شغّالة"),
    blocked: tasks.filter((t) => ["تنتظر المالك", "تنتظر قسمًا", "متوقفة"].includes(t.status)),
  };
  const ids = { ready: "#tasks-ready", doing: "#tasks-doing", blocked: "#tasks-blocked" };
  const countIds = { ready: "#count-ready", doing: "#count-doing", blocked: "#count-blocked" };
  Object.entries(groups).forEach(([key, list]) => {
    $(countIds[key]).textContent = `${list.length}`;
    $(ids[key]).innerHTML = list.length ? list.map((task) => {
      const stopped = task.status === "متوقفة";
      const state = task.status === "تنتظر المالك" ? "بانتظار قرارك" : task.status === "تنتظر قسمًا" ? "بانتظار القسم" : stopped ? "متوقفة" : "";
      const rawReason = String(task.blocked_reason || "");
      const reason = stopped && /Access is denied|stale arg0|PATH aliases/i.test(rawReason)
        ? "تعذر تشغيل جلسة الموظف بسبب صلاحية الوصول إلى ملفات التشغيل المؤقتة."
        : stopped ? rawReason : "";
      return `<article class="task-card ${stopped ? "task-card-stopped" : ""} ${key === "ready" ? "task-draggable" : ""}" data-task-id="${escapeHtml(task.id)}" tabindex="0" aria-label="عرض تفاصيل المهمة: ${escapeHtml(task.title)}" ${key === "ready" ? "draggable=\"true\"" : ""}><strong>${escapeHtml(task.title)}</strong><div class="task-meta"><span>${escapeHtml(employeeName(task.assignee))}</span><span class="priority">${escapeHtml(task.priority || "متوسطة")}</span></div>${key === "ready" ? `<small class="drag-hint">اسحب المهمة إلى مكتب الموظف لإسنادها</small>` : ""}<small class="task-open-hint">اضغط لعرض تفاصيل المهمة والملفات</small>${state ? `<span class="task-state ${stopped ? "task-state-stopped" : ""}">${escapeHtml(state)}</span>` : ""}${reason ? `<p class="task-explain">${escapeHtml(reason)}</p>` : ""}${stopped ? `<button type="button" class="retry-task" data-retry-task="${escapeHtml(task.id)}">أعد المحاولة</button>` : ""}</article>`;
    }).join("") : `<div class="empty-small">لا توجد مهام هنا</div>`;
  });
  document.querySelectorAll("[data-retry-task]").forEach((button) => button.addEventListener("click", () => retryStoppedTask(button.dataset.retryTask)));
  document.querySelectorAll(".task-draggable").forEach((card) => card.addEventListener("dragstart", (event) => { event.dataTransfer.setData("text/plain", card.dataset.taskId); event.dataTransfer.effectAllowed = "move"; }));
  document.querySelectorAll(".task-card[data-task-id]").forEach((card) => {
    card.addEventListener("click", (event) => { if (event.target.closest("button")) return; openTaskDetails(card.dataset.taskId); });
    card.addEventListener("keydown", (event) => { if ((event.key === "Enter" || event.key === " ") && event.target === card) { event.preventDefault(); openTaskDetails(card.dataset.taskId); } });
  });
  renderTaskDetailPanel();
}
function openTaskDetails(taskId){
  selectedTaskDetailId=taskId;renderTaskDetailPanel();
  const panel=$("#task-detail-panel");if(panel){panel.scrollIntoView({behavior:"smooth",block:"nearest"});}
  document.querySelectorAll(".task-card[data-task-id]").forEach(card=>card.classList.toggle("task-card-selected",card.dataset.taskId===taskId));
}
function renderTaskDetailPanel(){
  const panel=$("#task-detail-panel");if(!panel)return;
  const task=(board?.tasks||[]).find(item=>item.id===selectedTaskDetailId);
  if(!task){panel.hidden=true;panel.innerHTML="";return;}
  panel.hidden=false;
  const recent=[...(board.recent||[])].reverse().find(item=>item.task_id===task.id&&(item.files||[]).some(file=>/^office-[\w.-]+\.md$/i.test(String(file).split("/").pop())));
  const run=activeRunSnapshot?.task_id===task.id?activeRunSnapshot:null;
  const runFiles=(run?.steps||[]).map(step=>step.file).filter(Boolean);
  const files=[...new Set([...(recent?.files||[]),...runFiles].filter(file=>/^office-[\w.-]+\.md$/i.test(String(file).split("/").pop())))];
  const steps=run?.steps?.length?`<ol class="task-progress-list">${run.steps.map(step=>`<li><b>${escapeHtml(step.employee||"الموظف")}</b><span>${escapeHtml(step.status||"قيد العمل")}</span>${step.summary?`<small>${escapeHtml(step.summary)}</small>`:""}</li>`).join("")}</ol>`:"";
  const fileSection=files.length?`<div class="task-files-heading">ملفات العمل والتسليم <span>${files.length}</span></div><ul class="task-file-list">${files.map(file=>{const name=String(file).split("/").pop(),employee=name.match(/-([a-z]+)\.md$/i)?.[1]||"الموظف";return `<li><span>${escapeHtml(employeeName(employee))}</span><code>${escapeHtml(name)}</code></li>`;}).join("")}</ul><button type="button" class="task-report-open" id="task-open-reports">افتح التقرير في الأرشيف</button>`:`<div class="task-no-files"><b>${task.status==="جاهزة"||task.status==="جاهزة للتعيين"?"لا يوجد ملف عمل بعد":"لم يُسلّم ملف بعد"}</b><span>${task.status==="جاهزة"||task.status==="جاهزة للتعيين"?"المهمة جاهزة ولم يبدأ تنفيذها. سيظهر التقرير هنا بعد تشغيلها.":"سيظهر الملف هنا فور تسليمه."}</span></div>`;
  const canStart=["جاهزة","جاهزة للتعيين"].includes(task.status)&&!run;
  panel.innerHTML=`<div class="task-detail-head"><div><span class="task-detail-kicker">تفاصيل المهمة · ${escapeHtml(run?.status||task.status)}</span><h3>${escapeHtml(task.title)}</h3></div><button type="button" class="task-detail-close" aria-label="إغلاق التفاصيل">×</button></div><div class="task-detail-meta"><span>المسؤول <b>${escapeHtml(employeeName(task.assignee))}</b></span><span>الأولوية <b>${escapeHtml(task.priority||"متوسطة")}</b></span>${run?.current?`<span>يعمل الآن <b>${escapeHtml(run.current)}</b></span>`:""}</div>${task.deliverable?`<div class="task-detail-block"><b>التسليم المطلوب</b><p>${escapeHtml(task.deliverable)}</p></div>`:""}${run?`<div class="task-detail-block"><b>تقدم العمل</b>${steps||`<p>${escapeHtml(run.current||"بدأ التنفيذ؛ لم يسلّم الموظف مرحلة بعد.")}</p>`}</div>`:""}${task.blocked_reason&&["متوقفة","تنتظر المالك","تنتظر قسمًا"].includes(task.status)?`<div class="task-detail-block task-detail-warning"><b>ما يوقف المهمة</b><p>${escapeHtml(task.blocked_reason)}</p></div>`:""}<div class="task-detail-block"><b>ملف العمل</b>${fileSection}</div><div class="task-detail-actions">${canStart?`<button type="button" class="primary-btn" id="task-start-now">ابدأ تنفيذ المهمة</button>`:""}<small>فتح تفاصيل المهمة لا يغيّر الموظف ولا ينقلك إلى مشهد المكتب.</small></div>`;
  panel.querySelector(".task-detail-close")?.addEventListener("click",()=>{selectedTaskDetailId=null;renderTaskDetailPanel();document.querySelectorAll(".task-card-selected").forEach(card=>card.classList.remove("task-card-selected"));});
  panel.querySelector("#task-open-reports")?.addEventListener("click",()=>openReportArchiveFiles(files,task.title));
  panel.querySelector("#task-start-now")?.addEventListener("click",()=>startTaskFromDetails(task.id));
}
async function startTaskFromDetails(taskId){
  const task=(board?.tasks||[]).find(item=>item.id===taskId);if(!task)return;
  const button=$("#task-start-now");if(button){button.disabled=true;button.textContent="جارٍ بدء المهمة…";}
  try{const result=await postOffice("/api/company-task",{prompt:`${task.title}\n\nالتسليم المطلوب: ${task.deliverable||"تقرير واضح وملفات التسليم"}`,task_id:task.id,web_search:task.web_search===true});activeRunSnapshot={run_id:result.run_id,task_id:task.id,title:task.title,status:"بالانتظار",current:"المدير التنفيذي",steps:[]};renderTaskDetailPanel();showToast("بدأ تنفيذ المهمة بعد ضغطك");await watchOfficeRun(result.run_id);}
  catch(error){if(button){button.disabled=false;button.textContent="ابدأ تنفيذ المهمة";}showToast("تعذر بدء المهمة: "+error.message);}
}
async function assignTaskToEmployee(taskId, employeeId) {
  const task = (board.tasks || []).find((item) => item.id === taskId && ["جاهزة", "جاهزة للتعيين"].includes(item.status));
  const person = (board.staff || []).find((item) => item.id === employeeId);
  if (!task || !person) return;
  const next = structuredClone(board);
  const target = next.tasks.find((item) => item.id === taskId);
  target.assignee = employeeId;
  target.updated_at = timeNow();
  next.events.push({ id: `E-${Date.now()}`, type: "assignment", actor: "owner", task_id: taskId, summary: `أسند المالك «${target.title}» إلى ${person.name}`, occurred_at: timeNow() });
  try { await persist(next); showToast(`أُسندت المهمة إلى ${person.name}؛ لم يبدأ التنفيذ بعد`); }
  catch (error) { showToast(error.message); }
}
function renderNeeds() {
  const needs = (board.needs || []).filter((n) => n.status === 'open');
  const host=$('#needs-list');if(!host)return;
  const signature=JSON.stringify(needs);
  if(signature===renderedNeedsSignature)return;
  const activeForm=document.activeElement?.closest?.('[data-need-form]');
  const activeNeedId=activeForm?.dataset.needForm||'';
  const activeTextarea=activeForm?.querySelector('textarea[name="decision"]');
  const selection=activeTextarea?{start:activeTextarea.selectionStart,end:activeTextarea.selectionEnd}:null;
  document.querySelectorAll('[data-need-form]').forEach(form=>{const field=form.querySelector('textarea[name="decision"]');if(field)NEED_DRAFTS.set(form.dataset.needForm,field.value);});
  renderedNeedsSignature=signature;
  if (!needs.length) { host.innerHTML='<div class="empty-needs"><span>✓</span><b>لا توجد قرارات معلقة</b><p>عند حاجة الفريق لقرار، سيظهر هنا في مكان واحد.</p></div>'; return; }
  host.innerHTML=needs.map(need=>{
    const buttons=need.kind==='approval'
      ? '<div class="owner-decision-actions"><button type="button" class="approve-decision" data-need-choice="approved" data-need-id="'+escapeHtml(need.id)+'">موافقة على المتابعة</button><button type="button" class="reject-decision" data-need-choice="rejected" data-need-id="'+escapeHtml(need.id)+'">رفض / إيقاف</button></div>'
      : '<form class="need-form" data-need-form="'+escapeHtml(need.id)+'"><textarea name="decision" required placeholder="اكتب ردك هنا…"></textarea><button type="submit">'+(need.kind==='employee_clarification'?'إرسال الرد إلى الموظف':'حفظ رد المالك')+'</button></form>';
    const heading=need.kind==='employee_clarification'?`سؤال توضيحي من ${escapeHtml(need.employee_name||'الموظف')}`:need.kind==='approval'?'موافقتك مطلوبة':'قرار مطلوب';
    return '<article class="need-card '+(need.kind==='approval'?'approval-need':'')+'" data-need="'+escapeHtml(need.id)+'"><div class="need-top"><b>'+heading+'</b><span class="need-id">'+escapeHtml(need.id)+'</span></div><div class="need-question">'+escapeHtml(need.question)+'</div><p class="need-context">'+escapeHtml(need.context||'')+'</p>'+buttons+'</article>';
  }).join('');
  document.querySelectorAll('[data-need-form]').forEach(form=>{
    const field=form.querySelector('textarea[name="decision"]');
    if(field){field.value=NEED_DRAFTS.get(form.dataset.needForm)||'';field.addEventListener('input',()=>NEED_DRAFTS.set(form.dataset.needForm,field.value));}
    form.addEventListener('submit',answerNeed);
  });
  if(activeNeedId){const field=host.querySelector(`[data-need-form="${CSS.escape(activeNeedId)}"] textarea[name="decision"]`);if(field){field.focus({preventScroll:true});if(selection)field.setSelectionRange(selection.start,selection.end);}}
  document.querySelectorAll('[data-need-choice]').forEach(button=>button.addEventListener('click',()=>answerApproval(button.dataset.needId,button.dataset.needChoice)));
}

function renderActivity() {
  const events = [...(board.events || [])].slice(-8).reverse();
  const recent = [...(board.recent || [])].slice(-8).reverse();
  const reports = recent.filter((item) => (item.files || []).some((file) => /^office-[\w.-]+\.md$/i.test(String(file).split("/").pop())));
  const rows = [
    ...events.map((e) => {
      const linked = e.task_id ? reports.find((item) => item.task_id === e.task_id) : null;
      const runId = String(e.id || "").replace(/^E-/, "");
      const questionReport = e.type === "report" && /^[\w.-]+$/.test(runId) && /^[a-z]+$/i.test(String(e.actor || ""))
        ? [`team/reports/office-${runId}-${e.actor}.md`] : [];
      return { icon: e.type === "report" ? "✓" : "•", title: e.summary, time: e.occurred_at, files: linked?.files || questionReport };
    }),
    ...reports.map((r) => ({ icon: "✓", title: `اكتمل: ${r.title}`, time: r.completed_at, files: r.files })),
  ].slice(0, 5);
  $("#activity-list").innerHTML = rows.length ? rows.map((row) => {
    const files = (row.files || []).filter((file) => /^office-[\w.-]+\.md$/i.test(String(file).split("/").pop()));
    const tag = files.length ? "button" : "div";
    const action = files.length ? ` type="button" class="activity-item activity-report-link" data-report-files="${escapeHtml(JSON.stringify(files))}" data-report-title="${escapeHtml(row.title || "تقرير المكتب")}" aria-label="افتح التقرير: ${escapeHtml(row.title || "تقرير المكتب")}"` : ` class="activity-item"`;
    return `<${tag}${action}><span class="activity-icon">${escapeHtml(row.icon)}</span><div><b>${escapeHtml(row.title || "تحديث")}</b><small>${escapeHtml(row.time || "")}${files.length ? `<span class="activity-open-hint"> · اضغط لفتح التقرير</span>` : ""}</small></div></${tag}>`;
  }).join("") : `<div class="empty-activity"><span>◷</span><p>سيظهر هنا سجل العمل والتسليمات بعد بدء المهام.</p></div>`;
  document.querySelectorAll("[data-report-files]").forEach((button) => button.addEventListener("click", () => {
    let files = []; try { files = JSON.parse(button.dataset.reportFiles || "[]"); } catch {}
    openReportArchiveFiles(files, button.dataset.reportTitle || "تقرير المكتب");
  }));
}

function reportTimestamp(value){
  const text=String(value||"").replace(/[\u200e\u200f\u061c]/g,"").replace(/،/g," ").trim();
  let match=text.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4}).*?(\d{1,2}):(\d{2})\s*([صم])$/);
  if(match){let hour=Number(match[4])%12;if(match[6]==="م")hour+=12;return new Date(Number(match[3]),Number(match[2])-1,Number(match[1]),hour,Number(match[5])).getTime();}
  match=text.match(/^(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}):(\d{2})\s*([صم])$/);
  if(match){let hour=Number(match[4])%12;if(match[6]==="م")hour+=12;return new Date(Number(match[1]),Number(match[2])-1,Number(match[3]),hour,Number(match[5])).getTime();}
  const parsed=Date.parse(text);return Number.isNaN(parsed)?0:parsed;
}
function getReportEntries(){
  const entries=[],seen=new Set();
  const validFiles=(files)=>[...new Set((files||[]).map(file=>String(file).split("/").pop()).filter(name=>/^office-[\w.-]+\.md$/i.test(name)).map(name=>`team/reports/${name}`))];
  (board?.recent||[]).forEach((item,index)=>{const files=validFiles(item.files);if(!files.length)return;const id=`delivery:${files.slice().sort().join("|")}`;seen.add(id);entries.push({id,title:item.title||"تسليم مهمة",time:item.completed_at||"",type:"task",files,index});});
  (board?.events||[]).forEach((event,index)=>{
    if(event.type!=="report"||event.task_id)return;
    const runId=String(event.id||"").replace(/^E-/,"");if(!/^[\w.-]+$/.test(runId)||!/^[a-z]+$/i.test(String(event.actor||"")))return;
    const file=`team/reports/office-${runId}-${event.actor}.md`,id=`question:${file}`;if(seen.has(id))return;seen.add(id);entries.push({id,title:event.summary||`إجابة ${employeeName(event.actor)}`,time:event.occurred_at||"",type:"question",files:[file],index});
  });
  transientReportEntries.forEach(entry=>{if(!entries.some(item=>item.id===entry.id))entries.push(entry);});
  return entries.sort((a,b)=>reportTimestamp(b.time)-reportTimestamp(a.time)||b.index-a.index);
}
function renderReports(){
  const entries=getReportEntries(),search=( $("#report-search")?.value||"" ).trim().toLocaleLowerCase("ar"),type=$("#report-type-filter")?.value||"all";
  const count=$("#reports-count");if(count)count.textContent=`${entries.length} تقرير`;
  const navCount=$("#nav-report-count");if(navCount)navCount.textContent=String(entries.length);
  const filtered=entries.filter((entry)=>(type==="all"||entry.type===type)&&`${entry.title} ${entry.time} ${entry.files.map(file=>employeeName(file.split("-").pop().replace(/\.md$/i,""))).join(" ")}`.toLocaleLowerCase("ar").includes(search));
  if(!filtered.some(entry=>entry.id===selectedReportId)){selectedReportId=filtered[0]?.id||null;renderedReportId=null;}
  const list=$("#reports-list");
  list.innerHTML=filtered.length?filtered.map(entry=>`<button type="button" class="report-list-item ${entry.id===selectedReportId?"selected":""}" data-report-id="${escapeHtml(entry.id)}"><span class="report-list-type">${entry.type==="question"?"إجابة موظف":"تسليم مهمة"}</span><b>${escapeHtml(entry.title)}</b><small>${escapeHtml(entry.time||"وقت غير محدد")}</small><span class="report-list-files">${entry.files.length} ${entry.files.length===1?"ملف":"ملفات"}</span></button>`).join(""):`<div class="reports-empty">${entries.length?"لا توجد تقارير تطابق البحث.":"لم تُحفظ تقارير بعد. ستظهر هنا تسليمات المهام وإجابات الموظفين."}</div>`;
  list.querySelectorAll("[data-report-id]").forEach(button=>button.addEventListener("click",()=>openReportEntry(button.dataset.reportId)));
  if(!filtered.length){$("#report-reader").innerHTML='<div class="report-reader-empty"><span>▤</span><b>لا يوجد تقرير محدد</b><p>غيّر البحث أو المرشح لعرض التقارير.</p></div>';return;}
  const selected=filtered.find(entry=>entry.id===selectedReportId);
  if(selected&&renderedReportId!==selected.id){renderedReportId=selected.id;void renderReportEntry(selected,openFileReportOnSelect);openFileReportOnSelect=false;}
}
async function endOfficeShift({quiet=false}={}){
  const button=$('#end-shift-btn'),status=$('#shift-routine-status');if(button)button.disabled=true;
  try{
    const data=await postOffice('/api/office/end-shift',{});
    if(status)status.textContent=data.already_complete?'تقرير إقفال اليوم محفوظ في أرشيف التقارير.':'يجري المدير التنفيذي الاجتماع الختامي؛ سيُحفظ التقرير في الأرشيف.';
    if(data.run_id)void watchOfficeRun(data.run_id).then(()=>{if(status)status.textContent='اكتمل اجتماع الإقفال وحُفظ التقرير في الأرشيف.';void refreshDailyShiftPanel();}).catch(()=>{});
    if(!quiet&&!data.already_complete)showToast('بدأ اجتماع الإقفال؛ يُحفظ التقرير داخل المكتب');
  }catch(error){if(status)status.textContent='تعذر بدء الإقفال: '+(error.message||'خطأ غير معروف');if(!quiet)showToast(error.message||'تعذر بدء اجتماع الإقفال');}
  finally{if(button)button.disabled=false;}
}
async function startOfficeShift(){
  const button=$('#start-shift-btn'),status=$('#shift-routine-status');if(button)button.disabled=true;
  try{const data=await postOffice('/api/office/start-shift',{});if(data.already_complete){await refreshDailyShiftPanel();return;}if(data.run_id){if(status)status.textContent='بدأ الاجتماع الآن؛ تُعرض إفادات الموظفين تباعًا في مساحة العمل.';showOfficeOutput('اجتماع بداية الدوام','يجمع المدير إفادات الفريق ويعدّ ملخص الأمس وخطة اليوم.');await watchOfficeRun(data.run_id);await refreshDailyShiftPanel();}}
  catch(error){if(status)status.textContent='تعذر بدء الاجتماع: '+(error.message||'خطأ غير معروف');showOfficeOutput('تعذر بدء اجتماع اليوم',error.message||'تعذر الاتصال بالمكتب.','error');}
  finally{if(button)button.disabled=false;}
}
async function refreshDailyShiftPanel(){
  const status=$('#shift-routine-status'),panel=$('#daily-shift-report'),title=$('#daily-shift-report-title'),date=$('#daily-shift-report-date'),content=$('#daily-shift-report-content'),start=$('#start-shift-btn');if(!status||!panel)return;
  try{
    const response=await fetch('/api/office/shift-status'),data=await response.json();if(!response.ok)throw Error(data.error||'تعذر قراءة حالة الاجتماع');
    const morning=data.morning||{},closing=data.closing||{},recovery=data.recovery;
    const active=['شغّالة','شغالة','قيد العمل','جاهزة'].includes(morning.status);
    if(recovery&&!['مكتملة','مكتمل'].includes(recovery.status))status.textContent='يستكمل المكتب تقرير إقفال اليوم السابق أولًا؛ وبعده يبدأ اجتماع اليوم تلقائيًا.';
    else if(active)status.textContent='اجتماع بداية الدوام جارٍ؛ تظهر إفادات الموظفين تباعًا في مساحة العمل.';
    else if(morning.status==='مكتملة'||morning.status==='مكتمل')status.textContent='اكتمل اجتماع بداية الدوام؛ ملخص الأمس وخطة اليوم محفوظان أدناه وفي الأرشيف.';
    else if(morning.status==='متوقفة')status.textContent='تعثر اجتماع الصباح: '+(morning.blocked_reason||'اضغط «ابدأ اجتماع اليوم» لإعادة المحاولة.');
    else if(closing.status==='مكتملة'||closing.status==='مكتمل')status.textContent='اكتمل اجتماع نهاية الدوام؛ تقرير المنجز والمتبقي محفوظ أدناه.';
    else status.textContent='لم يبدأ اجتماع اليوم بعد. يمكنك تشغيله الآن من الزر؛ وسيبدأ تلقائيًا عند تشغيل خادم المكتب.';
    if(start)start.hidden=morning.status==='مكتملة'||morning.status==='مكتمل';
    const chosen=(morning.report?morning:(recovery?.report?recovery:closing.report?closing:null));
    if(chosen?.report){title.textContent=chosen===closing?'تقرير نهاية الدوام — خلاصة المدير التنفيذي':chosen===recovery?'تقرير إقفال اليوم السابق — خلاصة المدير التنفيذي':'اجتماع الصباح — خلاصة المدير التنفيذي';date.textContent=chosen.title||'';content.innerHTML=renderOfficeMarkdown(chosen.report);panel.hidden=false;}
    else panel.hidden=true;
  }catch(error){status.textContent='تعذر جلب حالة الاجتماع من خادم المكتب؛ أغلقه وافتحه مجددًا لتحديث النسخة.';if(start)start.hidden=false;}
}
let openFileReportOnSelect=false;
function openReportEntry(id){
  selectedReportId=id;renderedReportId=null;openFileReportOnSelect=location.protocol==="file:";const search=$("#report-search"),filter=$("#report-type-filter");if(search)search.value="";if(filter)filter.value="all";document.body.classList.add("dashboard-open");
  if(location.hash!=="#reports")location.hash="#reports";
  renderReports();requestAnimationFrame(()=>$("#reports")?.scrollIntoView({behavior:"smooth",block:"start"}));
}
function openReportArchiveFiles(files,title){
  const wanted=new Set((files||[]).map(file=>String(file).split("/").pop()));
  const entry=getReportEntries().find(item=>item.files.some(file=>wanted.has(file.split("/").pop())));
  if(entry){openReportEntry(entry.id);return;}
  const ephemeral={id:`linked:${[...wanted].join("|")}`,title,time:"",type:"task",files:[...wanted].map(name=>`team/reports/${name}`)};
  transientReportEntries=[ephemeral,...transientReportEntries.filter(item=>item.id!==ephemeral.id)];openReportEntry(ephemeral.id);
}
async function renderReportEntry(entry,openLocalFile=false){
  const reader=$("#report-reader");if(!reader)return;
  const names=entry.files.map(file=>String(file).split("/").pop()).filter(name=>/^office-[\w.-]+\.md$/i.test(name));
  reader.innerHTML=`<div class="report-loading">جارٍ فتح تقرير ${escapeHtml(entry.title)}…</div>`;
  if(location.protocol==="file:"){
    const preferred=names.find(name=>name.endsWith("-ceo.md"))||names[0];
    const links=names.map(name=>{const employee=name.match(/-([a-z]+)\.md$/i)?.[1]||"الموظف",url=new URL(`../reports/${encodeURIComponent(name)}`,location.href).href;return `<a class="report-file-link" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(employeeName(employee))} · فتح التقرير ←</a>`;}).join("");
    if(openLocalFile&&preferred){const url=new URL(`../reports/${encodeURIComponent(preferred)}`,location.href).href;try{window.open(url,"_blank");}catch{}}
    reader.innerHTML=`<div class="report-reader-heading"><span>${entry.type==="question"?"إجابة موظف":"تسليم مهمة"}</span><h3>${escapeHtml(entry.title)}</h3><small>${escapeHtml(entry.time||"")}</small></div><p class="report-local-note">الصفحة مفتوحة من ملف محلي؛ افتحي التقرير من الروابط أدناه. سيُعرض محتوى التقارير داخل الأرشيف عند تشغيل المكتب.</p><div class="report-file-links">${links||"لا توجد ملفات تقرير مرتبطة."}</div>`;return;
  }
  const pieces=await Promise.all(names.map(async name=>{try{const response=await fetch(`/api/reports/${encodeURIComponent(name)}`);if(!response.ok)return null;return{name,content:await response.text()};}catch{return null;}}));
  if(selectedReportId!==entry.id)return;
  const valid=pieces.filter(Boolean),ceo=valid.find(item=>item.name.endsWith("-ceo.md")),others=valid.filter(item=>item!==ceo);
  const reports=(ceo?`<section class="manager-summary"><h3>خلاصة المدير التنفيذي</h3><div class="output-markdown" dir="rtl">${renderOfficeMarkdown(ceo.content)}</div></section>`:"")+others.map(item=>{const employee=item.name.match(/-([a-z]+)\.md$/i)?.[1]||"الموظف";return `<details class="employee-report"><summary>${escapeHtml(employeeName(employee))} · التقرير الكامل</summary><div class="output-markdown" dir="rtl">${renderOfficeMarkdown(item.content)}</div><small>الملف: ${escapeHtml(`team/reports/${item.name}`)}</small></details>`;}).join("");
  reader.innerHTML=`<div class="report-reader-heading"><span>${entry.type==="question"?"إجابة موظف":"تسليم مهمة"}</span><h3>${escapeHtml(entry.title)}</h3><small>${escapeHtml(entry.time||"")} · ${valid.length} ملف</small></div>${valid.length?reports:'<div class="reports-empty">تعذر العثور على ملفات هذا التقرير.</div>'}`;
}

function renderRoles() {
  const roles = [
    ["hr.md", "مديرة الموارد البشرية", "أول موظفة"],
    ["research.md", "الباحثة", "السوق والفرص"],
    ["suppliers.md", "باحث الموردين", "التوريد"],
    ["customers.md", "باحث الشراء", "الشراء"],
    ["deals.md", "منسقة الصفقات", "تنسيق الصفقات"],
    ["../CLAUDE.md", "المدير التنفيذي", "الإدارة"],
  ];
  $("#roles-grid").innerHTML = roles.map(([file, name, dept]) => `<button class="role-item" data-jd="${escapeHtml(file)}"><span class="role-icon">▤</span><span><strong>${escapeHtml(name)}</strong><small>${escapeHtml(dept)}</small></span><span class="role-chevron">←</span></button>`).join("");
  bindJobButtons();
}

function setRoomPose(employeeId, standing) {
  const targetImage = standing ? (ROOM_POSES[employeeId] || ROOM_BASE_IMAGE) : ROOM_BASE_IMAGE;
  selectedEmployeeStanding = !!standing;
  if (targetImage === currentRoomImage) return;
  const nextLayerId = activeRoomLayer === "a" ? "b" : "a";
  const currentLayer = $("#room-backdrop-" + activeRoomLayer);
  const nextLayer = $("#room-backdrop-" + nextLayerId);
  if (!currentLayer || !nextLayer) { currentRoomImage = targetImage; return; }
  nextLayer.style.backgroundImage = `url("${targetImage}")`;
  nextLayer.style.opacity = "0";
  requestAnimationFrame(() => { nextLayer.style.opacity = "1"; currentLayer.style.opacity = "0"; });
  activeRoomLayer = nextLayerId;
  currentRoomImage = targetImage;
  document.querySelector(".room-frame")?.classList.toggle("employee-standing-view", !!standing);
}

function renderOffice() {
  const people = board.staff || [];
  const floor = $("#office-floor");
  if (!floor) return;
  floor.innerHTML = people.map((person, index) => {
    const vacant = person.employment_status === "شاغر";
    const workingTask = (board.tasks || []).find((task) => task.assignee === person.id && task.status === "شغّالة");
    const active = person.session_status === "مفعّل" || person.session_status === "هذه المحادثة" || !!workingTask;
    const status = vacant ? "شاغر" : workingTask ? "يعمل الآن" : person.session_status === "هذه المحادثة" ? "متصل" : person.session_status === "مفعّل" ? "على رأس العمل" : "الجلسة لم تبدأ";
    return `<button class="employee-station employee-${escapeHtml(person.id)} ${vacant ? "seat-vacant" : ""} ${person.id === "hr" ? "seat-hr" : ""} ${active ? "seat-active" : ""} ${workingTask ? "seat-working" : ""}" data-person="${escapeHtml(person.id)}" aria-label="اضغط لوقوف ${escapeHtml(person.name)} عند مكتبه، ${status}" title="اضغط على الموظف ليقف ويتحدث إليك" style="--seat:${index}">
      <span class="station-label"><b>${escapeHtml(person.name)}</b><small>${escapeHtml(person.department)}</small></span>
      <span class="station-hit-area" aria-hidden="true"></span>
      <span class="station-cue" aria-hidden="true"><i>↗</i> اضغط لينهض</span>
      <span class="station-state"><i></i>${status}</span>
    </button>`;
  }).join("");
  const showPerson = (id, stand = selectedEmployeeStanding) => {
    const person = people.find((item) => item.id === id) || people.find((item) => item.id === selectedEmployeeId) || people[0];
    if (!person) return;
    selectedEmployeeId = person.id;
    setRoomPose(person.id, stand);
    const workingTask = (board.tasks || []).find((task) => task.assignee === person.id && task.status === "شغّالة");
    const status = stand ? "وقف ليتحدث معك" : person.employment_status === "شاغر" ? "وظيفة شاغرة" : workingTask ? "يعمل الآن على مهمة" : person.status;
    const task = workingTask?.title || person.current_task || (person.employment_status === "شاغر" ? "بانتظار التعيين وبدء الجلسة" : "لا توجد مهمة مسجلة");
    const jd = person.id === "ceo" ? "ceo.md" : (person.jd_file || `${person.id}.md`);
    const actions = person.id === "ceo" ? '<button type="button" class="detail-action primary" id="detail-order">كلّف المدير التنفيذي</button>' : '<button type="button" class="detail-action" id="detail-ask">اسأل الموظف</button><button type="button" class="detail-action primary" id="detail-assign">إسناد مهمة</button>';
    const seatButton = stand ? '<button type="button" class="detail-action" id="detail-seat">العودة إلى المقعد</button>' : '';
    $("#scene-detail").innerHTML = `<div class="detail-avatar">${escapeHtml(ROLE_META[person.id]?.icon || "♙")}</div><div class="detail-copy"><small>${escapeHtml(person.department)}</small><b>${escapeHtml(person.name)}</b><span>${escapeHtml(task)}</span></div><div class="detail-status ${workingTask ? "detail-working" : ""}"><i></i>${escapeHtml(status)}</div><div class="detail-actions">${actions}${seatButton}<button class="detail-jd" data-jd="${escapeHtml(jd)}">الوصف الوظيفي <span>←</span></button></div>`;
    bindJobButtons();
    const askButton = $("#detail-ask");
    if (askButton) askButton.addEventListener("click", () => { const select = $('#employee-question-form select[name="employee"]'); if (select) select.value = person.id; $("#commands").scrollIntoView({ behavior: "smooth", block: "center" }); setTimeout(() => $('#employee-question-form textarea[name="prompt"]')?.focus(), 450); });
    const assignButton = $("#detail-assign");
    if (assignButton) assignButton.addEventListener("click", () => { openTaskDialog(); const select = $("#assignee-select"); if (select) select.value = person.id; });
    const orderButton = $("#detail-order");
    if (orderButton) orderButton.addEventListener("click", () => { $("#commands").scrollIntoView({ behavior: "smooth", block: "center" }); setTimeout(() => $('#company-task-form textarea[name="prompt"]')?.focus(), 450); });
    const seatAgainButton = $("#detail-seat");
    if (seatAgainButton) seatAgainButton.addEventListener("click", () => showPerson(person.id, false));
    document.querySelectorAll(".employee-station").forEach((station) => station.classList.toggle("selected", station.dataset.person === person.id));
  };
  floor.querySelectorAll("[data-person]").forEach((station) => {
    station.addEventListener("click", () => showPerson(station.dataset.person, true));
    station.addEventListener("dragover", (event) => { if (!event.dataTransfer) return; event.preventDefault(); station.classList.add("drag-target"); });
    station.addEventListener("dragleave", () => station.classList.remove("drag-target"));
    station.addEventListener("drop", (event) => { event.preventDefault(); station.classList.remove("drag-target"); const taskId = event.dataTransfer?.getData("text/plain"); if (taskId) assignTaskToEmployee(taskId, station.dataset.person); });
  });
  showPerson(selectedEmployeeId, selectedEmployeeStanding);
}function render() {
  renderOffice(); renderStats(); renderStaff(); renderTasks(); renderNeeds(); renderActivity(); renderReports(); renderRoles();
  updateEmailReportSendState();
  bindJobButtons(); populateAssignees(); populateQuestionEmployees(); populateSavedTasks();
}

async function loadBoard({ preserveOutput = false } = {}) {
  try {
    const response = await fetch('/api/board'); if (!response.ok) throw new Error('offline');
    board = await response.json();
    try { const old = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null'); if (old) { const ids = new Set((board.tasks||[]).map(x=>x.id)); const carry=(old.tasks||[]).filter(x=>!ids.has(x.id)); if(carry.length){board.tasks.push(...carry);const saved=await fetch('/api/board',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(board)});if(saved.ok)board=await saved.json();} localStorage.removeItem(STORAGE_KEY); } } catch {}
    $('#connection-state').textContent='دوام المكتب نشط'; $('#storage-note').textContent='لوحة مشتركة · محفوظة في ملفات الشركة على هذا الجهاز';
  } catch { try { const saved=localStorage.getItem(STORAGE_KEY); board=saved?JSON.parse(saved):structuredClone(SEED_BOARD); } catch { board=structuredClone(SEED_BOARD); } $('#connection-state').textContent='غير متصل'; $('#storage-note').textContent='عرض فقط · شغّل المكتب من ملف افتح-المكتب.vbs'; }
  render();
  if (!preserveOutput) { try { const saved=JSON.parse(localStorage.getItem(REPORT_VIEW_KEY)||"null"); if(saved?.kind==="run"&&saved.data&&!['مكتمل','فشل','ينتظر المالك'].includes(saved.data.status)) await restoreOutputView(); } catch {} }
}

async function persist(next) {
  next.version = Number(board?.version || 0) + 1; next.updated_at = timeNow();
  const response=await fetch('/api/board',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(next)});
  if(!response.ok) throw new Error('تعذر حفظ التغيير في لوحة المكتب'); board=await response.json(); render(); return board;
}

async function answerNeed(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const needId = form.dataset.needForm;
  const decision = new FormData(form).get("decision").trim();
  if (!decision) return;
  const sourceNeed = (board.needs || []).find((item) => item.id === needId);
  if (sourceNeed?.kind === 'employee_clarification') {
    const button=form.querySelector('button[type="submit"]');if(button){button.disabled=true;button.textContent='يعود الموظف للعمل…';}
    try {
      const response=await fetch(`/api/needs/${encodeURIComponent(needId)}/answer`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({decision})});
      const data=await response.json();if(!response.ok)throw new Error(data.error||'تعذر إرسال ردك للموظف');
      NEED_DRAFTS.delete(needId);
      showToast(`وصل ردك إلى ${sourceNeed.employee_name||'الموظف'}؛ استؤنفت الإجابة`);
      await loadBoard({preserveOutput:true});
      document.querySelector('#commands')?.scrollIntoView({behavior:'smooth',block:'start'});
      await watchOfficeRun(data.run_id);
    } catch(error) {showToast(error.message);if(button){button.disabled=false;button.textContent='إرسال الرد إلى الموظف';}}
    return;
  }
  const next = structuredClone(board);
  const need = next.needs.find((item) => item.id === needId);
  if (!need) return;
  need.status = "answered";
  need.decision = decision;
  need.decided_at = timeNow();
  next.events.push({ id: `E-${Date.now()}`, type: "owner_decision", actor: "owner", task_id: need.task_id, summary: "سجّل المالك ردًا على القرار المطلوب", occurred_at: need.decided_at });
  try { await persist(next); NEED_DRAFTS.delete(needId); showToast("تم حفظ ردك في لوحة المكتب"); }
  catch (error) { showToast(error.message); }
}

async function answerApproval(needId, choice) {
  const next=structuredClone(board),need=next.needs.find(x=>x.id===needId);if(!need||need.status!=='open')return;
  need.status=choice==='approved'?'approved':'rejected';need.decision_status=choice;need.decision=choice==='approved'?'وافق المالك على مرحلة التحقق المكتبي المحدودة':'رفض المالك المتابعة وأوقف الفرصة';need.decided_at=timeNow();
  next.events.push({id:'E-'+Date.now(),type:'owner_decision',actor:'owner',task_id:need.task_id,summary:need.decision,occurred_at:need.decided_at});
  if(choice==='approved'&&need.follow_up_task&&!next.tasks.some(t=>t.id===need.follow_up_task.id))next.tasks.push({...need.follow_up_task,created_at:dateNow(),updated_at:'',status:'جاهزة',auto_start:true,web_search:true});
  try{await persist(next);showToast(choice==='approved'?'تمت الموافقة؛ أضيفت مهمة التحقق إلى طابور العمل':'تم الرفض؛ أوقفت المهمة');}
  catch(error){showToast(error.message);}
}

function openJob(file) {
  const dialog = $("#jd-dialog");
  const key = file.startsWith("../") ? file.slice(3) : file;
  $("#jd-title").textContent = key === "CLAUDE.md" ? "المدير التنفيذي" : (ROLE_META[key.replace(".md", "")]?.label || key.replace(".md", ""));
  $("#jd-content").textContent = "ملف الوصف الكامل محفوظ ضمن team/jd. افتحه من الرابط أدناه.";
  const jdFile = key.endsWith(".md") ? key : `${key}.md`;
  $("#jd-open-link").href = `../jd/${encodeURIComponent(jdFile)}`;
  $("#jd-open-link").hidden = false;
  dialog.showModal();
}

function bindJobButtons() {
  document.querySelectorAll("[data-jd]").forEach((button) => {
    if (button.dataset.bound) return;
    button.dataset.bound = "true";
    button.addEventListener("click", () => openJob(button.dataset.jd));
  });
}

function populateAssignees() {
  const select = $("#assignee-select");
  if (!select || !board) return;
  const eligible = board.staff.filter((p) => p.id !== "ceo");
  select.innerHTML = eligible.map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}</option>`).join("");
}

function populateQuestionEmployees(){const s=document.querySelector('#employee-question-form select[name="employee"]');if(s&&board)s.innerHTML=board.staff.filter(p=>p.id!=='ceo').map(p=>'<option value="'+escapeHtml(p.id)+'">'+escapeHtml(p.name)+'</option>').join('');}
function populateSavedTasks(){const s=$('#saved-task-select');if(!s||!board)return;const list=(board.tasks||[]).filter(t=>['جاهزة','جاهزة للتعيين'].includes(t.status));s.innerHTML=list.length?list.map(t=>'<option value="'+escapeHtml(t.id)+'">'+escapeHtml(t.title)+'</option>').join(''):'<option value="">لا توجد مهام جاهزة</option>';}
async function postOffice(path,payload){const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const d=await r.json();if(!r.ok)throw Error(d.error||'تعذر تنفيذ الطلب');return d;}
async function loadEmailSettings(){
  const badge=$('#email-connection-badge'),form=$('#email-settings-form');if(!badge||!form)return;
  try{const response=await fetch('/api/mail/settings'),settings=await response.json();if(!response.ok)throw Error(settings.error||'تعذر قراءة الإعداد');
    gmailConfigured=settings.configured===true;gmailAccount=settings.email||'libyason76@gmail.com';
    form.elements.email.value=gmailAccount;form.elements.password.required=!settings.configured;
    form.elements.password.placeholder=settings.configured?'محفوظة على هذا الكمبيوتر؛ اتركه فارغًا':'أدخلها مرة واحدة للحفظ المحلي';
    badge.textContent=settings.configured?'جاهز للبريد':'غير مربوط';badge.classList.toggle('connected',settings.configured);
    updateEmailReportSendState();
  }catch(error){gmailConfigured=false;badge.textContent='تعذر قراءة الإعداد';updateEmailReportSendState();}
}
async function saveEmailSettings(event){
  event.preventDefault();const form=event.currentTarget,button=form.querySelector('button[type="submit"]'),values=new FormData(form);
  button.disabled=true;button.textContent='جارٍ حفظ الإعداد…';
  try{await postOffice('/api/mail/settings',{email:values.get('email'),password:values.get('password')});form.elements.password.value='';await loadEmailSettings();showToast('حُفظ إعداد Gmail للاستقبال والإرسال على هذا الكمبيوتر');}
  catch(error){showToast(error.message||'تعذر حفظ إعداد البريد');}
  finally{button.disabled=false;button.textContent='حفظ إعداد Gmail';}
}
function getEmailReportOptions(){
  const sentFiles=new Set((board?.events||[]).filter(event=>event.type==='email_sent').flatMap(event=>[event.report,...(event.reports||[])].filter(Boolean).map(file=>String(file).split('/').pop())));
  return (board?.recent||[]).map(recent=>{
    if(!/^T-[\w.-]+$/.test(String(recent.task_id||'')))return null;
    const files=[...new Set((recent.files||[]).map(file=>String(file).split('/').pop()).filter(file=>/^office-[\w.-]+\.md$/i.test(file)))];
    if(!files.length||files.some(file=>sentFiles.has(file)))return null;
    return{taskId:recent.task_id,title:recent.title||'تسليم مهمة',files,time:recent.completed_at||''};
  }).filter(Boolean).sort((a,b)=>reportTimestamp(b.time)-reportTimestamp(a.time));
}
function updateEmailReportSendState(){
  const button=$('#send-nina-report-btn'),status=$('#email-send-status'),recipient=$('#email-report-to'),select=$('#email-report-select'),title=$('#email-report-title'),description=$('#email-report-description');if(!button||!status||!select)return;
  const options=getEmailReportOptions(),previous=selectedEmailReportTaskId;
  const preferred=options.find(item=>item.taskId==='T-b354d4a6-3');
  selectedEmailReportTaskId=options.some(item=>item.taskId===previous)?previous:(preferred?.taskId||options[0]?.taskId||null);
  select.innerHTML=options.length?options.map(item=>`<option value="${escapeHtml(item.taskId)}">${escapeHtml(item.title)} · ${item.files.length} ملفات</option>`).join(''):'<option value="">لا توجد تقارير غير مرسلة</option>';
  if(selectedEmailReportTaskId)select.value=selectedEmailReportTaskId;
  const selected=options.find(item=>item.taskId===selectedEmailReportTaskId);
  if(recipient&&selected&&emailRecipientTaskId!==selected.taskId){const address=selected.title.match(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/i)?.[0]||'';recipient.value=address;emailRecipientTaskId=selected.taskId;}
  if(title)title.textContent=selected?.title||'لا توجد تقارير غير مرسلة';
  if(description)description.textContent=selected?`سيُرسل ${selected.files.length} من ملفات التقرير المرتبطة بهذه المهمة.`:'أُرسلت التقارير المتاحة أو لا توجد تقارير محفوظة.';
  select.disabled=!options.length||!gmailConfigured;button.disabled=!options.length||!gmailConfigured;button.textContent='مراجعة وإرسال';
  if(!options.length){status.textContent='لا توجد حزم تقارير متاحة للإرسال.';status.classList.remove('error');}
  else if(!gmailConfigured){status.textContent='احفظ إعداد Gmail أولًا لتفعيل الإرسال.';status.classList.remove('success');}
  else if(!status.classList.contains('error')){status.textContent='لن يُرسل التقرير قبل مراجعتك وموافقتك.';status.classList.remove('success');}
  renderEmailSendHistory();
}
function renderEmailSendHistory(){
  const host=$('#email-send-history');if(!host)return;
  const events=board?.events||[],rows=(board?.recent||[]).map(item=>{
    const taskEvents=events.filter(event=>event.task_id===item.task_id&&['email_sent','email_send_failed'].includes(event.type)).sort((a,b)=>reportTimestamp(b.occurred_at)-reportTimestamp(a.occurred_at));
    const event=taskEvents[0],sent=event?.type==='email_sent',failed=event?.type==='email_send_failed';
    return{title:item.title||item.task_id,status:sent?'قُبل للإرسال عبر Gmail':failed?'فشل الإرسال':'لا يوجد سجل إرسال',to:event?.to||'',time:event?.occurred_at||'',kind:sent?'sent':failed?'failed':'unknown'};
  }).reverse().slice(0,12);
  host.innerHTML=rows.length?rows.map(row=>`<article class="email-history-row ${row.kind}"><b>${escapeHtml(row.title)}</b><strong>${row.status}</strong>${row.to?`<span>إلى ${escapeHtml(row.to)}</span>`:''}${row.time?`<time>${escapeHtml(row.time)}</time>`:''}</article>`).join(''):'<div class="empty-small">لا توجد تقارير محفوظة بعد.</div>';
}
async function sendNinaReport(){
  const button=$('#send-nina-report-btn'),status=$('#email-send-status'),selected=getEmailReportOptions().find(item=>item.taskId===selectedEmailReportTaskId),to=$('#email-report-to')?.value.trim()||'';if(!button||!status||!gmailConfigured||!selected)return;
  if(!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(to)){status.textContent='أدخل بريد المستلم الصحيح قبل المتابعة.';status.classList.add('error');$('#email-report-to')?.focus();return;}
  const approved=window.confirm('مراجعة إرسال التقرير عبر Gmail\n\nمن: '+gmailAccount+'\nإلى: '+to+'\nالمهمة: '+selected.title+'\nعدد ملفات التقرير: '+selected.files.length+'\n\nهل توافق على إرسال هذه التقارير الآن؟');
  if(!approved)return;
  button.disabled=true;button.textContent='جارٍ الإرسال…';status.textContent='يرسل المكتب التقارير عبر Gmail…';status.classList.remove('error','success');
  try{
    const response=await fetch('/api/mail/send-report',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({owner_approved:true,task_id:selected.taskId,to})});
    const data=await response.json();if(!response.ok){const staleRoute=response.status===404&&data.error==='غير موجود';throw new Error(staleRoute?'الخادم الذي يشغّل المكتب قديم. أغلق صفحة المكتب ثم افتح اختصار «مكتب الوساطة» لتحديثه.':(data.error||'تعذر إرسال التقرير'));}
    await loadBoard({preserveOutput:true});setEmailSendCardHidden(true);showToast('أُرسلت تقارير المهمة عبر Gmail إلى '+data.to);
  }catch(error){status.textContent=error.message||'تعذر إرسال التقرير';status.classList.add('error');button.disabled=false;button.textContent='مراجعة وإرسال';}
}
function selectEmailReport(){selectedEmailReportTaskId=$('#email-report-select')?.value||null;emailRecipientTaskId=null;updateEmailReportSendState();}
function setEmailSendCardHidden(hidden){
  const card=$('#email-send-card'),show=$('#email-send-card-show');if(!card||!show)return;
  card.hidden=hidden;show.hidden=!hidden;
  try{localStorage.setItem(EMAIL_SEND_CARD_HIDDEN_KEY,hidden?'1':'0');}catch{}
}
function setEmailHistoryHidden(hidden){
  const card=$('#email-history-card'),show=$('#email-history-show');if(!card||!show)return;
  card.hidden=hidden;show.hidden=!hidden;
  try{localStorage.setItem(EMAIL_HISTORY_HIDDEN_KEY,hidden?'1':'0');}catch{}
}
function setHireCardHidden(hidden){
  const card=$('#hire-card'),show=$('#hire-card-show');if(!card||!show)return;
  card.hidden=hidden;show.hidden=!hidden;
  try{localStorage.setItem(HIRE_CARD_HIDDEN_KEY,hidden?'1':'0');}catch{}
}
function setAdminCardHidden(card,showButton,hidden){
  card.hidden=hidden;showButton.hidden=!hidden;
  try{localStorage.setItem(ADMIN_CARD_HIDDEN_PREFIX+card.dataset.hideCardKey,hidden?'1':'0');}catch{}
}
function installHideableAdminCards(){
  const cards=[...document.querySelectorAll('.main > .welcome,.main > .stats > .stat-card,.main > .content-grid > .primary-column > .panel,.main > .content-grid > .right-column > .panel')].filter(card=>!card.classList.contains('first-hire'));
  cards.forEach((card,index)=>{
    if(card.closest('.hideable-card-wrap'))return;
    const key=card.id||card.querySelector('[id^="stat-"]')?.id||`overview-${index+1}`;
    card.dataset.hideCardKey=key;
    const title=card.querySelector('.section-head h2')?.textContent?.trim()||card.querySelector('h1')?.textContent?.trim()||card.querySelector('small')?.textContent?.trim()||'بطاقة';
    const wrapper=document.createElement('div');wrapper.className='hideable-card-wrap';wrapper.dataset.hideCardWrap=key;
    card.before(wrapper);wrapper.append(card);
    const hide=document.createElement('button');hide.type='button';hide.className='admin-card-dismiss';hide.title='إخفاء '+title;hide.setAttribute('aria-label','إخفاء '+title);
    const header=card.querySelector('.section-head'),heading=header?.querySelector('h2');
    if(heading)heading.append(hide);else if(header)header.append(hide);else card.append(hide);
    const show=document.createElement('button');show.type='button';show.className='admin-card-show';show.textContent='＋ إظهار '+title;show.setAttribute('aria-label','إظهار '+title);show.title='إظهار '+title;show.hidden=true;wrapper.append(show);
    hide.addEventListener('click',()=>setAdminCardHidden(card,show,true));
    show.addEventListener('click',()=>setAdminCardHidden(card,show,false));
    let hidden=false;try{hidden=localStorage.getItem(ADMIN_CARD_HIDDEN_PREFIX+key)==='1';}catch{}
    setAdminCardHidden(card,show,hidden);
  });
}
async function refreshEmailInbox(){
  const inbox=$('#email-inbox'),button=$('#email-refresh-btn'),stamp=$('#email-last-check');if(!inbox||!button)return;
  button.disabled=true;button.textContent='جارٍ تحديث الوارد…';inbox.innerHTML='<div class="loading">جارٍ الاتصال بصندوق Gmail…</div>';
  try{const data=await postOffice('/api/mail/inbox',{limit:25});stamp.textContent='آخر تحديث '+escapeHtml(data.checked_at||'');
    inbox.innerHTML=data.messages?.length?data.messages.map(message=>`<article class="email-message"><div class="email-message-top"><b>${escapeHtml(message.subject||'(بلا عنوان)')}</b><time>${escapeHtml(message.date||'')}</time></div><div class="email-from">${escapeHtml(message.from||'مرسل غير معروف')}</div><p>${escapeHtml((message.body||'').trim().slice(0,650))}</p></article>`).join(''):'<div class="empty-small">لا توجد رسائل في صندوق الوارد.</div>';
  }catch(error){inbox.innerHTML='<div class="mail-error">'+escapeHtml(error.message||'تعذر جلب الرسائل')+'</div>';}
  finally{button.disabled=false;button.textContent='تحديث الوارد';}
}
function renderInlineMarkdown(value){let x=escapeHtml(String(value).replace(/\\([*_#|])/g,'$1'));x=x.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,'<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');x=x.replace(/\x60([^\x60]+)\x60/g,'<code>$1</code>').replace(/\*\*([^*]+)\*\*/g,'<strong>$1</strong>').replace(/\*([^*]+)\*/g,'<em>$1</em>');return x;}
function renderOfficeMarkdown(markdown){const lines=String(markdown||'').replace(/\r/g,'').split('\n'),out=[];const cells=line=>line.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(x=>x.trim());let i=0;while(i<lines.length){const line=lines[i].trim();if(!line){i++;continue;}if(/^[-*_]{3,}$/.test(line)){out.push('<hr>');i++;continue;}const h=line.match(/^(#{1,4})\s+(.+)$/);if(h){out.push('<h'+h[1].length+'>'+renderInlineMarkdown(h[2])+'</h'+h[1].length+'>');i++;continue;}if(line.startsWith('|')&&i+1<lines.length&&/^\|?\s*:?-{3,}/.test(lines[i+1].trim())){const head=cells(line);i+=2;let rows='';while(i<lines.length&&lines[i].trim().startsWith('|')){rows+='<tr>'+cells(lines[i]).map(c=>'<td>'+renderInlineMarkdown(c)+'</td>').join('')+'</tr>';i++;}out.push('<div class="report-table-wrap"><table><thead><tr>'+head.map(c=>'<th>'+renderInlineMarkdown(c)+'</th>').join('')+'</tr></thead><tbody>'+rows+'</tbody></table></div>');continue;}if(/^[-*]\s+/.test(line)){let items='';while(i<lines.length&&/^\s*[-*]\s+/.test(lines[i])){items+='<li>'+renderInlineMarkdown(lines[i].replace(/^\s*[-*]\s+/,''))+'</li>';i++;}out.push('<ul>'+items+'</ul>');continue;}if(/^\d+\.\s+/.test(line)){let items='';while(i<lines.length&&/^\s*\d+\.\s+/.test(lines[i])){items+='<li>'+renderInlineMarkdown(lines[i].replace(/^\s*\d+\.\s+/,''))+'</li>';i++;}out.push('<ol>'+items+'</ol>');continue;}let para=[];while(i<lines.length&&lines[i].trim()&&!/^(#{1,4}\s|[-*]\s|\d+\.\s|\|)/.test(lines[i].trim())){para.push(renderInlineMarkdown(lines[i].trim()));i++;}if(para.length)out.push('<p>'+para.join('<br>')+'</p>');else{i++;}}return out.join('');}
function saveOutputView(view){try{localStorage.setItem(REPORT_VIEW_KEY,JSON.stringify(view));}catch{}}
function showOfficeOutput(title,text,kind="info"){
  const html='<div class="output-card '+kind+'"><b>'+escapeHtml(title)+'</b><div class="output-markdown" dir="rtl">'+renderOfficeMarkdown(text)+'</div></div>';
  $('#command-output').innerHTML=html;saveOutputView({kind:'html',html});
}
async function renderOfficeRun(d,remember=true){
  const state='<div class="run-state">الحالة: '+escapeHtml(d.status||'')+(d.current?' · يعمل الآن: '+escapeHtml(d.current):'')+'</div>';
  const lead=d.result?'<section class="manager-summary"><h3>'+(d.kind==='question'?'إجابة الموظف':'خلاصة المدير التنفيذي')+'</h3><div class="output-markdown" dir="rtl">'+renderOfficeMarkdown(d.result)+'</div></section>':'';
  if(d.status==='مكتمل'){
    const files=[...(d.files||[]),...(d.steps||[]).map(step=>step.file).filter(Boolean)];
    const html='<div class="output-card success"><b>'+escapeHtml(d.title||'اكتمل العمل')+'</b>'+state+lead+'<button type="button" class="open-report-archive">عرض التقارير المحفوظة</button></div>';
    $('#command-output').innerHTML=html;if(remember)saveOutputView({kind:'html',html});
    $('#command-output .open-report-archive')?.addEventListener('click',()=>openReportArchiveFiles(files,d.title||'تقرير المهمة'));
    return;
  }
  const reports=await Promise.all((d.steps||[]).map(async step=>{let content=step.report||'';if(!content&&step.file){const r=await fetch('/api/reports/'+encodeURIComponent(step.file.split('/').pop()));if(r.ok)content=await r.text();}return '<details class="employee-report" open><summary>'+escapeHtml(step.employee||'الموظف')+' · '+escapeHtml(step.status||'سلّم التقرير')+'</summary><div class="output-markdown" dir="rtl">'+renderOfficeMarkdown(content||step.summary||'لا يوجد نص تقرير.')+'</div><small>الملف: '+escapeHtml(step.file||'')+'</small></details>';}));
  const html='<div class="output-card '+(d.status==='مكتمل'?'success':d.status==='فشل'?'error':'info')+'"><b>'+escapeHtml(d.title||'متابعة العمل')+'</b>'+state+lead+reports.join('')+'</div>';
  $('#command-output').innerHTML=html;if(remember)saveOutputView({kind:'run',data:d});
}
async function restoreOutputView(){
  let saved;try{saved=JSON.parse(localStorage.getItem(REPORT_VIEW_KEY)||'null');}catch{return false;}
  if(!saved)return false;
  if(saved.kind==='run'&&saved.data){await renderOfficeRun(saved.data,false);return true;}
  if(saved.kind==='html'&&saved.html){$('#command-output').innerHTML=saved.html;return true;}
  return false;
}async function watchOfficeRun(id){let last='';while(true){const r=await fetch('/api/runs/'+encodeURIComponent(id));const d=await r.json();if(!r.ok)throw Error(d.error||'تعذر قراءة حالة المهمة');activeRunSnapshot=d;if(selectedTaskDetailId)renderTaskDetailPanel();const signature=JSON.stringify([d.status,d.current,d.result,(d.steps||[]).map(x=>[x.employee,x.status,x.summary])]);if(signature!==last){await renderOfficeRun(d);last=signature;}if(['مكتمل','فشل','ينتظر المالك'].includes(d.status)){activeRunSnapshot=null;await loadBoard({preserveOutput:true});return;}await new Promise(r=>setTimeout(r,1800));}}

async function submitCompanyOrder(e){e.preventDefault();const f=new FormData(e.currentTarget);try{const d=await postOffice('/api/company-task',{prompt:f.get('prompt'),web_search:f.has('web_search')});showOfficeOutput('وصل التكليف إلى المدير','بدأ المدير اختيار الموظف المناسب.');await watchOfficeRun(d.run_id);}catch(x){showOfficeOutput('تعذر بدء التكليف',x.message,'error');}}
async function askOfficeEmployee(e){e.preventDefault();const f=new FormData(e.currentTarget);try{const d=await postOffice('/api/employee-question',{employee:f.get('employee'),prompt:f.get('prompt'),web_search:f.has('web_search')});showOfficeOutput('أُرسل السؤال للموظف','جارٍ إعداد الرد…');await watchOfficeRun(d.run_id);}catch(x){showOfficeOutput('تعذر إرسال السؤال',x.message,'error');}}
async function searchOffice(e){e.preventDefault();const q=new FormData(e.currentTarget).get('query');try{const r=await fetch('/api/search?q='+encodeURIComponent(q));const d=await r.json();if(!r.ok)throw Error(d.error);showOfficeOutput('نتائج البحث: '+d.results.length,d.results.map(x=>x.type+': '+x.title+'\n'+(x.detail||'')).join('\n\n')||'لا توجد نتائج مطابقة.');}catch(x){showOfficeOutput('تعذر البحث',x.message,'error');}}
async function retryStoppedTask(taskId){const task=(board.tasks||[]).find(t=>t.id===taskId&&t.status==="متوقفة");if(!task)return;try{const d=await postOffice("/api/company-task",{prompt:task.title+"\n\nالتسليم المطلوب: "+(task.deliverable||"نتيجة موثقة وتقرير واضح"),task_id:task.id,web_search:task.web_search===true});showOfficeOutput("أُعيد تشغيل المهمة",task.title);await watchOfficeRun(d.run_id);}catch(error){showOfficeOutput("تعذر إعادة تشغيل المهمة",error.message,"error");}}
async function runSavedTask(){const task=board.tasks.find(t=>t.id===$('#saved-task-select').value);if(!task){showOfficeOutput('لا توجد مهمة جاهزة','أضف مهمة أولًا من زر «مهمة جديدة».','error');return;}try{const d=await postOffice('/api/company-task',{prompt:task.title+'\n\nالتسليم المطلوب: '+(task.deliverable||'نتيجة واضحة وتقرير موثق'),task_id:task.id,web_search:false});showOfficeOutput('بدأ تنفيذ المهمة المحفوظة',task.title);await watchOfficeRun(d.run_id);}catch(x){showOfficeOutput('تعذر تشغيل المهمة',x.message,'error');}}

function openTaskDialog() {
  populateAssignees();
  $("#task-dialog").showModal();
}

async function createTask(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const values = Object.fromEntries(new FormData(form).entries());
  const id = `T-${Date.now().toString().slice(-7)}`;
  const next = structuredClone(board);
  next.tasks.push({ id, title: values.title.trim(), assignee: values.assignee, status: "جاهزة", priority: values.priority, created_at: dateNow(), updated_at: "", deliverable: values.deliverable.trim(), auto_start: values.auto_start === "on", web_search: values.web_search === "on", blocked_reason: "" });
  try {
    await persist(next);
    $("#task-dialog").close(); form.reset(); showToast("أضيفت المهمة إلى اللوحة");
  } catch (error) { showToast(error.message); }
}

async function hireApprovedRoles() {
  const roles = board.staff.filter((person) => !["ceo", "hr"].includes(person.id));
  const vacancies = roles.filter((person) => person.employment_status === "شاغر");
  if (!vacancies.length) { showToast("تم تعيين الأدوار الأربعة بالفعل"); return; }
  if (!window.confirm("تسجيل تعيين الوظائف الأربعة التي اعتمدتها؟ سيظل تشغيل جلسات AI منفصلًا.")) return;
  const next = structuredClone(board);
  const stamp = timeNow();
  next.staff.filter((person) => !["ceo", "hr"].includes(person.id)).forEach((person) => {
    person.employment_status = "مُعيّن";
    person.session_status = "لم تبدأ";
    person.status = "مُعيّن — الجلسة لم تبدأ";
    person.current_task = "ملف الوظيفة جاهز · بانتظار تشغيل الجلسة";
    person.updated_at = stamp;
  });
  const hiringTask = next.tasks.find((task) => task.id === "onboarding-team");
  if (hiringTask) {
    hiringTask.status = "مكتملة";
    hiringTask.updated_at = stamp;
    hiringTask.blocked_reason = "سُجل التعيين الداخلي؛ جلسات AI لم تبدأ بعد.";
  }
  next.events.push({ id: `E-${Date.now()}`, type: "team_hired", actor: "hr", task_id: "onboarding-team", summary: "سُجل تعيين الوظائف الأربعة المعتمدة", occurred_at: stamp });
  next.recent.push({ task_id: "onboarding-team", title: "تعيين فريق الوساطة", files: ["team/jd/"], completed_at: stamp });
  try { await persist(next); showToast("سُجل تعيين الموظفين الأربعة؛ جلساتهم لم تُفعّل"); }
  catch (error) { showToast(error.message); }
}

let shiftMonitorBusy=false;
async function syncOfficeShift(){if(shiftMonitorBusy||document.hidden)return;shiftMonitorBusy=true;try{const boardResponse=await fetch('/api/board');if(boardResponse.ok){board=await boardResponse.json();render();}await refreshDailyShiftPanel();const response=await fetch('/api/active-run');if(response.ok){const run=await response.json();activeRunSnapshot=run.run_id?run:null;if(selectedTaskDetailId)renderTaskDetailPanel();if(run.run_id)await renderOfficeRun(run);}}catch{}finally{shiftMonitorBusy=false;}}

async function initialize() {
  let hideEmailSendCard=false;try{hideEmailSendCard=localStorage.getItem(EMAIL_SEND_CARD_HIDDEN_KEY)==='1';}catch{}
  setEmailSendCardHidden(hideEmailSendCard);
  await loadBoard();
  await refreshDailyShiftPanel();
  setInterval(syncOfficeShift, 4000);
  $("#company-task-form").addEventListener("submit", submitCompanyOrder);
  $("#employee-question-form").addEventListener("submit", askOfficeEmployee);
  $("#local-search-form").addEventListener("submit", searchOffice);
  $("#report-search").addEventListener("input", renderReports);
  $("#report-type-filter").addEventListener("change", renderReports);
  $("#run-saved-task").addEventListener("click", runSavedTask);
  $("#last-updated").innerHTML = `<span class="pulse"></span>${board.updated_at ? `آخر حفظ ${escapeHtml(board.updated_at)}` : "مكتب محلي · محفوظ في المتصفح"}`;
  const defaultToOffice = () => {
    const hash = window.location.hash || "#office";
    const isOffice = hash === "#office";
    document.body.classList.toggle("dashboard-open", !isOffice);
    document.querySelectorAll(".nav a").forEach((item) => {
      item.classList.toggle("active", item.getAttribute("href") === hash);
    });
  };
  defaultToOffice();
  window.addEventListener("hashchange", defaultToOffice);
  $("#refresh-btn").addEventListener("click", async () => { await loadBoard(); showToast("تم تحديث اللوحة"); });
  $("#add-task-open").addEventListener("click", openTaskDialog);
  $("#add-task-open-2").addEventListener("click", openTaskDialog);
  $("#task-form").addEventListener("submit", createTask);
  $("#task-close").addEventListener("click", () => $("#task-dialog").close());
  $("#task-cancel").addEventListener("click", () => $("#task-dialog").close());
  $("#hire-team-btn").addEventListener("click", hireApprovedRoles);
  $("#hire-card-dismiss").addEventListener("click",()=>setHireCardHidden(true));
  $("#hire-card-show").addEventListener("click",()=>setHireCardHidden(false));
  try{setHireCardHidden(localStorage.getItem(HIRE_CARD_HIDDEN_KEY)==='1');}catch{}
  $("#email-settings-form").addEventListener("submit", saveEmailSettings);
  $("#email-refresh-btn").addEventListener("click", refreshEmailInbox);
  $("#send-nina-report-btn").addEventListener("click", sendNinaReport);
  $("#email-report-select").addEventListener("change",selectEmailReport);
  $("#email-send-card-dismiss").addEventListener("click",()=>setEmailSendCardHidden(true));
  $("#email-send-card-show").addEventListener("click",()=>setEmailSendCardHidden(false));
  $("#email-history-dismiss").addEventListener("click",()=>setEmailHistoryHidden(true));
  $("#email-history-show").addEventListener("click",()=>setEmailHistoryHidden(false));
  try{setEmailHistoryHidden(localStorage.getItem(EMAIL_HISTORY_HIDDEN_KEY)==='1');}catch{}
  installHideableAdminCards();
  $("#end-shift-btn").addEventListener("click",()=>endOfficeShift());
  $("#start-shift-btn").addEventListener("click",startOfficeShift);
  await loadEmailSettings();
  window.addEventListener('beforeunload',()=>{try{navigator.sendBeacon('/api/office/end-shift',new Blob(['{}'],{type:'application/json'}));}catch{}});
  document.querySelectorAll(".nav a").forEach((link) => link.addEventListener("click", () => {
    document.querySelectorAll(".nav a").forEach((item) => item.classList.remove("active")); link.classList.add("active");
    if (link.getAttribute("href") === "#office") { document.body.classList.remove("dashboard-open"); window.scrollTo({ top: 0, behavior: "smooth" }); }
    else document.body.classList.add("dashboard-open");
  }));
  $("#scene-return").addEventListener("click", () => { document.body.classList.remove("dashboard-open"); $("#office-scene").scrollIntoView({ behavior: "smooth", block: "start" }); });
  $("#show-dashboard").addEventListener("click", () => { document.body.classList.add("dashboard-open"); window.scrollTo({ top: 0, behavior: "smooth" }); });
  $("#export-btn").addEventListener("click", exportBoard);
  $("#import-btn").addEventListener("click", () => $("#import-file").click());
  $("#import-file").addEventListener("change", importBoard);
}

async function exportBoard() {
  const payload = JSON.stringify(board, null, 2);
  if (window.showSaveFilePicker) {
    try {
      const handle = await window.showSaveFilePicker({
        suggestedName: "board-data.json",
        types: [{ description: "ملف بيانات اللوحة", accept: { "application/json": [".json"] } }],
      });
      const writable = await handle.createWritable();
      await writable.write(`${payload}\n`);
      await writable.close();
      showToast("حُفظ ملف اللوحة في الموقع الذي اخترته");
      return;
    } catch (error) {
      if (error.name === "AbortError") return;
      showToast("تعذر الحفظ المباشر؛ سيُنزّل الملف بدلًا منه");
    }
  }
  const url = URL.createObjectURL(new Blob([payload], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url; link.download = "board-data.json"; link.click();
  URL.revokeObjectURL(url);
  showToast("تم تنزيل نسخة من بيانات المكتب");
}

async function importBoard(event) {
  const file = event.target.files?.[0];
  if (!file) return;
  try {
    const incoming = JSON.parse(await file.text());
    for (const key of ["staff", "events", "tasks", "needs", "recent"]) if (!Array.isArray(incoming[key])) throw new Error("ملف اللوحة غير مكتمل");
    if (!window.confirm("استبدال بيانات المكتب الحالية بالملف المحدد؟")) return;
    await persist({ ...incoming, version: board.version });
    showToast("تم استيراد بيانات المكتب");
  } catch (error) { showToast(error.message || "تعذر قراءة الملف"); }
  finally { event.target.value = ""; }
}

initialize();


