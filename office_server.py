"""Loopback-only bridge for the WASITx office and sequential Codex employees."""
from __future__ import annotations

import json
import mimetypes
import os
import re
import subprocess
import tempfile
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import RLock, Thread
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

from platform_application import create_platform_application

ROOT = Path(__file__).resolve().parent
OFFICE_DIR = ROOT / "team" / "office"
TEAM_DIR = ROOT / "team"
REPORTS_DIR = TEAM_DIR / "reports"
BOARD_FILE = TEAM_DIR / "board-data.json"
PORT = 8765
CODEX_EXE = Path(r"C:\Program Files\WindowsApps\OpenAI.Codex_26.1117.4957.0_x64__2p2nqsd0c76g0\app\resources\codex.exe")
ROLE_NAMES = {
    "hr": "مديرة الموارد البشرية",
    "research": "الباحث",
    "suppliers": "باحث الموردين",
    "customers": "باحث العملاء",
    "deals": "منسق الصفقات",
}
LOCK = RLock()
RUN_LOCK = RLock()
RUNS: dict[str, dict] = {}
APP = create_platform_application(str(ROOT / "data" / "wasitx_brain.db"))


def _read_board() -> dict:
    return json.loads(BOARD_FILE.read_text(encoding="utf-8-sig"))


def _save_board(board: dict) -> dict:
    with LOCK:
        current = _read_board()
        board["version"] = max(int(board.get("version", 0)), int(current.get("version", 0))) + 1
        board["updated_at"] = datetime.now().strftime("%Y-%m-%d %-I:%M %p")
        temp = BOARD_FILE.with_suffix(".json.tmp")
        temp.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temp.replace(BOARD_FILE)
        return board


def _record_task(task: dict, *, event: dict | None = None, recent: dict | None = None) -> dict:
    board = _read_board()
    tasks = [item for item in board.get("tasks", []) if item.get("id") != task.get("id")]
    tasks.append(task)
    board["tasks"] = tasks
    if event:
        board.setdefault("events", []).append(event)
    if recent:
        board.setdefault("recent", []).append(recent)
    return _save_board(board)


def _write_run(run_id: str, **updates: object) -> dict:
    with RUN_LOCK:
        current = RUNS.setdefault(run_id, {"run_id": run_id, "status": "queued", "steps": []})
        current.update(updates)
        current["updated_at"] = datetime.now().isoformat(timespec="seconds")
        return dict(current)


def _codex(prompt: str, *, web_search: bool, schema: dict | None = None) -> str:
    if not CODEX_EXE.is_file():
        raise RuntimeError("لم أجد Codex CLI على هذا الجهاز.")
    with tempfile.TemporaryDirectory(prefix="wasitx-employee-") as workdir:
        command = [
            str(CODEX_EXE), "exec", "--ephemeral", "--skip-git-repo-check",
            "--sandbox", "read-only", "--ask-for-approval", "never",
            "--cd", workdir, "--output-last-message", str(Path(workdir) / "answer.md"),
        ]
        if web_search:
            command.append("--search")
        schema_path = Path(workdir) / "schema.json"
        if schema is not None:
            schema_path.write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
            command.extend(["--output-schema", str(schema_path)])
        command.append("-")
        try:
            completed = subprocess.run(
                command, input=prompt, text=True, encoding="utf-8",
                capture_output=True, timeout=300, check=False,
                env={**os.environ, "NO_COLOR": "1"},
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("انتهت مهلة الموظف قبل إكمال الرد؛ يمكنك إعادة المحاولة.") from exc
        answer_file = Path(workdir) / "answer.md"
        answer = answer_file.read_text(encoding="utf-8").strip() if answer_file.exists() else ""
        if completed.returncode != 0 or not answer:
            detail = completed.stderr.strip()[-1200:] or completed.stdout.strip()[-1200:]
            raise RuntimeError("تعذر إكمال مهمة Codex: " + (detail or f"رمز الخروج {completed.returncode}"))
        return answer


def _manager_schema() -> dict:
    return {
        "type": "object", "additionalProperties": False,
        "required": ["action", "employee", "assignment", "question", "reason"],
        "properties": {
            "action": {"type": "string", "enum": ["delegate", "ask_owner", "complete"]},
            "employee": {"type": ["string", "null"], "enum": ["hr", "research", "suppliers", "customers", "deals", None]},
            "assignment": {"type": "string"}, "question": {"type": "string"}, "reason": {"type": "string"},
        },
    }


def _manager_next(request_text: str, completed_steps: list[dict], web_search: bool) -> dict:
    roles = "\n".join(f"- {role}: {name}" for role, name in ROLE_NAMES.items())
    history = "\n\n".join(
        f"### {ROLE_NAMES.get(step['employee'], step['employee'])} — التسليم السابق\n{step['answer']}"
        for step in completed_steps
    ) or "لا توجد تسليمات سابقة."
    prompt = f"""أنت المدير التنفيذي لشركة WASITx للوساطة التجارية. وزّع العمل على موظف واحد فقط في كل مرة، وراجع تسليمه قبل تعيين التالي. لا ترسل رسائل خارجية ولا تنفذ شراءً أو التزاماً. لا تخترع نتائج. إذا كان البحث المحلي يتطلب معلومة جوهرية ناقصة فاطلبها من المالك، وإلا أكمل بمسح عام مع بيان الافتراضات. حدّد موظفاً مناسباً من القائمة التالية:
{roles}

طلب المالك:
<request>
{request_text}
</request>

التسليمات السابقة:
<history>
{history}
</history>

أعد كائناً مطابقاً للمخطط: action=delegate إذا لزم موظف تالٍ، ask_owner إذا تعذر التقدم دون جواب المالك، complete عند اكتمال المطلوب. اجعل التكليف التالي محدداً واستعمل مخرجات المرحلة السابقة. الحد الأقصى للتسليمات أربع موظفين. بحث الويب مسموح في هذه المهمة: {"نعم" if web_search else "لا؛ استخدم ما قدمه المالك والمعرفة المتاحة فقط"}."""
    raw = _codex(prompt, web_search=False, schema=_manager_schema())
    try:
        plan = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("لم يرجع المدير التنفيذي خطة قابلة للقراءة؛ لم يبدأ موظف آخر.") from exc
    if plan.get("employee") not in ROLE_NAMES and plan.get("action") == "delegate":
        raise RuntimeError("حدد المدير موظفاً غير معتمد؛ أوقفت التسلسل بأمان.")
    return plan


def _employee_prompt(employee: str, assignment: str, owner_request: str, previous_steps: list[dict], allow_web: bool) -> str:
    jd = (TEAM_DIR / "jd" / f"{employee}.md").read_text(encoding="utf-8-sig")
    prior = "\n\n".join(
        f"### {ROLE_NAMES.get(step['employee'], step['employee'])}\n{step['answer']}"
        for step in previous_steps
    ) or "لا يوجد تسليم سابق."
    return f"""أنت موظف {ROLE_NAMES[employee]} في شركة وساطة تجارية. اتبع وصف وظيفتك والحدود التالية فقط. لا تتواصل مع أي شخص أو شركة ولا ترسل أو تنشر شيئاً ولا تنفذ شراءً أو دفعاً. افصل الحقيقة عن الاستنتاج، وأدرج مصادر وروابط عند استخدام الويب. احفظ تقريراً واضحاً يمكن للمدير تسليمه للمرحلة التالية. لا تعدل ملفات الجهاز؛ تقريرك سيحفظه المدير بعد عودتك.

وصف الوظيفة:
<job_description>
{jd}
</job_description>

طلب المالك:
<owner_request>
{owner_request}
</owner_request>

تكليف المدير التنفيذي لك:
<assignment>
{assignment}
</assignment>

تقارير الموظفين السابقين:
<previous_reports>
{prior}
</previous_reports>

إذن بحث الويب لهذه المهمة: {"ممنوح" if allow_web else "غير ممنوح"}. لا تستخدم web search إلا عند منح الإذن."""


def _save_report(run_id: str, employee: str, title: str, answer: str) -> str:
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = REPORTS_DIR / f"{run_id}-{employee}.md"
    content = f"# {title}\n\n**الموظف:** {ROLE_NAMES.get(employee, employee)}  \n**التاريخ:** {datetime.now().strftime('%Y-%m-%d %H:%M')}  \n**التكليف:** {run_id}\n\n{answer}\n"
    path.write_text(content, encoding="utf-8")
    return path.relative_to(ROOT).as_posix()


def _company_runner(run_id: str, title: str, request_text: str, allow_web: bool) -> None:
    task = {"id": run_id, "title": title, "assignee": "ceo", "status": "شغّالة", "priority": "عالية", "created_at": datetime.now().date().isoformat(), "updated_at": "", "deliverable": "تكليف المدير التنفيذي لموظفي الفريق بالتتابع", "blocked_reason": ""}
    _record_task(task, event={"id": f"E-{run_id}-start", "type": "started", "actor": "ceo", "task_id": run_id, "summary": "بدأ المدير توزيع المهمة على الموظفين بالتتابع", "occurred_at": datetime.now().isoformat(timespec="minutes")})
    _write_run(run_id, status="planning", current_employee="ceo", message="المدير يحدد أول موظف والتسليم المطلوب", steps=[])
    steps: list[dict] = []
    reports: list[str] = []
    used: set[str] = set()
    try:
        for _ in range(4):
            plan = _manager_next(request_text, steps, allow_web)
            action = plan.get("action")
            if action == "ask_owner":
                board = _read_board()
                board.setdefault("needs", []).append({"id": f"need-{run_id}", "task_id": run_id, "question": plan.get("question") or "يحتاج المدير معلومة إضافية للمتابعة", "context": plan.get("reason", ""), "options": [], "status": "open", "requested_at": datetime.now().date().isoformat(), "decision": "", "decided_at": ""})
                task.update({"assignee": "ceo", "status": "تنتظر المالك", "updated_at": datetime.now().isoformat(timespec="minutes"), "blocked_reason": plan.get("reason", "بانتظار جواب المالك")})
                _record_task(task, event={"id": f"E-{run_id}-owner", "type": "needs_owner", "actor": "ceo", "task_id": run_id, "summary": "توقف التسلسل بانتظار معلومة من المالك", "occurred_at": datetime.now().isoformat(timespec="minutes")})
                _write_run(run_id, status="needs_owner", current_employee="ceo", message=plan.get("question", "يحتاج المدير معلومة من المالك"), owner_question=plan.get("question", ""), reason=plan.get("reason", ""), steps=steps, reports=reports)
                return
            if action == "complete":
                break
            employee = plan["employee"]
            if employee in used:
                break
            used.add(employee)
            task.update({"assignee": employee, "status": "شغّالة", "updated_at": datetime.now().isoformat(timespec="minutes"), "blocked_reason": ""})
            _record_task(task, event={"id": f"E-{run_id}-{employee}", "type": "assigned", "actor": "ceo", "task_id": run_id, "summary": f"كُلّف {ROLE_NAMES[employee]} بالمرحلة التالية", "occurred_at": datetime.now().isoformat(timespec="minutes")})
            _write_run(run_id, status="running", current_employee=employee, message=f"يعمل {ROLE_NAMES[employee]} على التسليم", assignment=plan.get("assignment", ""), steps=steps, reports=reports)
            answer = _codex(_employee_prompt(employee, plan.get("assignment", ""), request_text, steps, allow_web), web_search=allow_web)
            report_path = _save_report(run_id, employee, title, answer)
            step = {"employee": employee, "assignment": plan.get("assignment", ""), "answer": answer, "report": report_path}
            steps.append(step); reports.append(report_path)
            _write_run(run_id, status="reviewing", current_employee="ceo", message=f"راجع المدير تسليم {ROLE_NAMES[employee]}", steps=steps, reports=reports)
        executive_prompt = f"أنت المدير التنفيذي. لخّص العمل للمالك بالعربية في نقاط قصيرة: ما اكتمل، الملفات المحفوظة، ما ينتظر المالك، والخطوة التالية. لا تضف أي معلومة غير موجودة في تقارير الموظفين.\n\nطلب المالك:\n{request_text}\n\nتقارير الموظفين:\n" + "\n\n".join(f"## {ROLE_NAMES[s['employee']]}\n{s['answer']}" for s in steps)
        summary = _codex(executive_prompt, web_search=False) if steps else "لم يبدأ موظف؛ لا يوجد تقرير مكتمل."
        summary_path = _save_report(run_id, "ceo", title + " — ملخص المدير", summary)
        reports.append(summary_path)
        task.update({"assignee": "ceo", "status": "مكتملة", "updated_at": datetime.now().isoformat(timespec="minutes"), "deliverable": "; ".join(reports)})
        _record_task(task, event={"id": f"E-{run_id}-done", "type": "report", "actor": "ceo", "task_id": run_id, "summary": "اكتمل التسليم المتتابع وحُفظت التقارير في ملفات الشركة", "occurred_at": datetime.now().isoformat(timespec="minutes")}, recent={"task_id": run_id, "title": title, "files": reports, "completed_at": datetime.now().isoformat(timespec="minutes")})
        _write_run(run_id, status="completed", current_employee="ceo", message="اكتمل التسليم؛ راجع الملخص والملفات", summary=summary, steps=steps, reports=reports)
    except Exception as exc:
        task.update({"assignee": "ceo", "status": "متوقفة", "updated_at": datetime.now().isoformat(timespec="minutes"), "blocked_reason": str(exc)[:500]})
        _record_task(task, event={"id": f"E-{run_id}-error", "type": "stuck", "actor": "ceo", "task_id": run_id, "summary": "توقف تنفيذ المهمة بسبب خطأ في جلسة الموظف", "occurred_at": datetime.now().isoformat(timespec="minutes")})
        _write_run(run_id, status="failed", current_employee="ceo", message=str(exc), steps=steps, reports=reports)


def _employee_question_runner(run_id: str, employee: str, question: str, allow_web: bool) -> None:
    title = f"سؤال إلى {ROLE_NAMES[employee]}: {question[:90]}"
    task = {"id": run_id, "title": title, "assignee": employee, "status": "شغّالة", "priority": "متوسطة", "created_at": datetime.now().date().isoformat(), "updated_at": "", "deliverable": "إجابة موثقة للمالك", "blocked_reason": ""}
    _record_task(task, event={"id": f"E-{run_id}-start", "type": "started", "actor": "owner", "task_id": run_id, "summary": f"أرسل المالك سؤالاً إلى {ROLE_NAMES[employee]}", "occurred_at": datetime.now().isoformat(timespec="minutes")})
    _write_run(run_id, status="running", current_employee=employee, message=f"يجيب {ROLE_NAMES[employee]}", steps=[])
    try:
        answer = _codex(_employee_prompt(employee, question, question, [], allow_web), web_search=allow_web)
        report = _save_report(run_id, employee, title, answer)
        task.update({"status": "مكتملة", "updated_at": datetime.now().isoformat(timespec="minutes"), "deliverable": report})
        _record_task(task, event={"id": f"E-{run_id}-done", "type": "report", "actor": employee, "task_id": run_id, "summary": f"أجاب {ROLE_NAMES[employee]} وحفظ تقريره للمالك", "occurred_at": datetime.now().isoformat(timespec="minutes")}, recent={"task_id": run_id, "title": title, "files": [report], "completed_at": datetime.now().isoformat(timespec="minutes")})
        _write_run(run_id, status="completed", current_employee=employee, message="اكتملت الإجابة وحُفظت في ملفات الشركة", answer=answer, reports=[report], steps=[{"employee": employee, "answer": answer, "report": report}])
    except Exception as exc:
        task.update({"status": "متوقفة", "updated_at": datetime.now().isoformat(timespec="minutes"), "blocked_reason": str(exc)[:500]})
        _record_task(task, event={"id": f"E-{run_id}-error", "type": "stuck", "actor": employee, "task_id": run_id, "summary": f"تعذر إكمال سؤال {ROLE_NAMES[employee]}", "occurred_at": datetime.now().isoformat(timespec="minutes")})
        _write_run(run_id, status="failed", current_employee=employee, message=str(exc))


class OfficeHandler(BaseHTTPRequestHandler):
    server_version = "WASITxOffice/2.0"

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def _json(self, status: int, value: object) -> None:
        payload = json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def _read_json(self) -> dict:
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size < 1 or size > 1_000_000:
                raise ValueError("حجم الطلب غير صالح")
            value = json.loads(self.rfile.read(size).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("يجب أن يكون الطلب بصيغة سجل")
            return value
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError("تعذر قراءة الطلب") from exc

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin == f"http://127.0.0.1:{PORT}"

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/api/health":
            return self._json(200, {"ok": True, "engine": "Codex employee sessions + WASITx local workflow", "network": "127.0.0.1", "employees": list(ROLE_NAMES)})
        if parsed.path == "/api/board":
            try:
                return self._json(200, _read_board())
            except Exception as exc:
                return self._json(500, {"error": f"تعذر قراءة لوحة الفريق: {exc}"})
        if parsed.path.startswith("/api/runs/"):
            run_id = parsed.path.rsplit("/", 1)[-1]
            with RUN_LOCK:
                run = RUNS.get(run_id)
            if run is None:
                return self._json(404, {"error": "لم يتم العثور على المهمة؛ قد تكون أُعيدت تهيئة الخدمة"})
            return self._json(200, run)
        if parsed.path == "/api/search":
            query = parse_qs(parsed.query).get("q", [""])[0].strip()
            entity = parse_qs(parsed.query).get("entity", ["all"])[0]
            if not query:
                return self._json(400, {"error": "اكتب عبارة للبحث"})
            try:
                with LOCK:
                    results = APP.search(query, entity_type=entity)
                return self._json(200, {"query": query, "scope": "سجلات WASITx المحلية فقط", "results": results})
            except Exception as exc:
                return self._json(500, {"error": f"تعذر البحث في السجلات المحلية: {exc}"})
        return self._serve_file(parsed.path)

    def _serve_file(self, request_path: str) -> None:
        relative = unquote(request_path).lstrip("/") or "index.html"
        target = (OFFICE_DIR / relative).resolve()
        try:
            target.relative_to(OFFICE_DIR.resolve())
        except ValueError:
            return self._json(403, {"error": "المسار غير مسموح"})
        if not target.is_file():
            return self._json(404, {"error": "الملف غير موجود"})
        payload = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", f"{mimetypes.guess_type(target.name)[0] or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def do_POST(self) -> None:
        if not self._same_origin():
            return self._json(403, {"error": "الطلب لم يأت من واجهة المكتب"})
        try:
            body = self._read_json()
        except ValueError as exc:
            return self._json(400, {"error": str(exc)})
        if self.path == "/api/board":
            required = ("staff", "events", "tasks", "needs", "recent")
            if any(not isinstance(body.get(key), list) for key in required):
                return self._json(400, {"error": "بيانات اللوحة غير مكتملة"})
            try:
                with LOCK:
                    current = _read_board()
                    if int(body.get("version", 0)) < int(current.get("version", 0)):
                        return self._json(409, {"error": "هناك نسخة أحدث من اللوحة؛ حدّث الصفحة أولاً"})
                    temp = BOARD_FILE.with_suffix(".json.tmp")
                    body["version"] = max(int(body.get("version", 0)), int(current.get("version", 0))) + 1
                    body["updated_at"] = datetime.now().strftime("%Y-%m-%d %-I:%M %p")
                    temp.write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    temp.replace(BOARD_FILE)
                return self._json(200, {"ok": True, "version": body["version"], "updated_at": body["updated_at"]})
            except Exception as exc:
                return self._json(500, {"error": f"تعذر حفظ لوحة الفريق: {exc}"})
        if self.path in ("/api/company-task", "/api/employee-question"):
            prompt = body.get("request_text", "") if self.path == "/api/company-task" else body.get("question", "")
            web_search = body.get("web_search", False)
            if not isinstance(prompt, str) or not prompt.strip():
                return self._json(400, {"error": "اكتب الطلب أو السؤال أولاً"})
            if not isinstance(web_search, bool):
                return self._json(400, {"error": "قيمة البحث غير صالحة"})
            run_id = f"T-{uuid4().hex[:10].upper()}"
            if self.path == "/api/company-task":
                title = body.get("title") or prompt.strip()[:110]
                _write_run(run_id, status="queued", message="أُرسل الطلب إلى المدير التنفيذي للتكليف المتتابع", steps=[], reports=[])
                Thread(target=_company_runner, args=(run_id, title, prompt.strip(), web_search), daemon=True).start()
            else:
                employee = body.get("employee")
                if employee not in ROLE_NAMES:
                    return self._json(400, {"error": "اختر موظفاً من الفريق"})
                _write_run(run_id, status="queued", message=f"أُرسل السؤال إلى {ROLE_NAMES[employee]}", steps=[], reports=[])
                Thread(target=_employee_question_runner, args=(run_id, employee, prompt.strip(), web_search), daemon=True).start()
            return self._json(202, {"ok": True, "run_id": run_id, "status": "queued", "web_search": web_search})
        return self._json(404, {"error": "الإجراء غير معروف"})


def main() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", PORT), OfficeHandler)
    server.daemon_threads = True
    server.serve_forever(poll_interval=0.5)


if __name__ == "__main__":
    main()
