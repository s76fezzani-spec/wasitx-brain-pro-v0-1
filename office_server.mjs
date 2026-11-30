import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';
import os from 'node:os';
import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';

const root = path.dirname(fileURLToPath(import.meta.url));
const office = path.join(root, 'team', 'office');
const boardPath = path.join(root, 'team', 'board-data.json');
const reports = path.join(root, 'team', 'reports');
const mailSettingsPath = path.join(os.homedir(), 'AppData', 'Local', 'WASITxOffice', 'email-receive.json');
const codex = String.raw`C:\Program Files\WindowsApps\OpenAI.Codex_26.1117.4957.0_x64__2p2nqsd0c76g0\app\resources\codex.exe`;
const runs = new Map();
let boardQueue = Promise.resolve();
let queueBusy = false;
let ninaReportSending = false;
let pythonExecutablePromise;
const shiftRuns = new Set();
const time = () => new Intl.DateTimeFormat('ar', { timeZone: 'Europe/Berlin', year:'numeric',month:'2-digit',day:'2-digit',hour:'numeric',minute:'2-digit',hour12:true }).format(new Date());
function officeDateKey(date=new Date()) { const p=new Intl.DateTimeFormat('en-CA',{timeZone:'Europe/Berlin',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(date);const v=Object.fromEntries(p.map(x=>[x.type,x.value]));return `${v.year}-${v.month}-${v.day}`; }
function recordedDateKey(value) { const s=String(value||'').replace(/[٠-٩]/g,c=>String('٠١٢٣٤٥٦٧٨٩'.indexOf(c))).replace(/[\u061c\u200e\u200f\u202a-\u202e]/g,'');let m=s.match(/\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b/);if(m)return `${m[1]}-${m[2].padStart(2,'0')}-${m[3].padStart(2,'0')}`;m=s.match(/\b(\d{1,2})\/(\d{1,2})\/(\d{4})\b/);return m?`${m[3]}-${m[2].padStart(2,'0')}-${m[1].padStart(2,'0')}`:''; }
function previousOfficeDate(day) { const d=new Date(`${day}T12:00:00Z`);d.setUTCDate(d.getUTCDate()-1);return d.toISOString().slice(0,10); }
const roles = { hr:'hr.md', research:'research.md', suppliers:'suppliers.md', customers:'customers.md', deals:'deals.md' };

function powershell(script, input=''){
 return new Promise((resolve,reject)=>{
  const child=spawn('powershell.exe',['-NoLogo','-NoProfile','-NonInteractive','-Command',script],{windowsHide:true,stdio:['pipe','pipe','pipe']});
  let stdout='',stderr='';child.stdout.setEncoding('utf8');child.stderr.setEncoding('utf8');
  child.stdout.on('data',chunk=>stdout+=chunk);child.stderr.on('data',chunk=>stderr+=chunk);
  child.on('error',reject);child.on('close',code=>code===0?resolve(stdout.trim()):reject(new Error(stderr.trim()||'تعذر حفظ إعداد البريد بأمان.')));
  child.stdin.end(input,'utf8');
 });
}
async function protectMailSecret(secret){
 const script="$p=[Console]::In.ReadToEnd();$s=ConvertTo-SecureString -String $p -AsPlainText -Force;[Console]::Out.Write((ConvertFrom-SecureString $s))";
 return powershell(script,secret);
}
async function unprotectMailSecret(encrypted){
 const script="$e=[Console]::In.ReadToEnd();$s=ConvertTo-SecureString -String $e;$b=[Runtime.InteropServices.Marshal]::SecureStringToBSTR($s);try{[Console]::Out.Write([Runtime.InteropServices.Marshal]::PtrToStringBSTR($b))}finally{[Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b)}";
 return powershell(script,encrypted);
}
async function findOfficePython(){
 if(!pythonExecutablePromise)pythonExecutablePromise=(async()=>{
  const candidates=[path.join(root,'.venv','Scripts','python.exe')];
  const uvRoot=path.join(process.env.APPDATA||path.join(os.homedir(),'AppData','Roaming'),'uv','python');
  try{
   const installs=await fs.readdir(uvRoot,{withFileTypes:true});
   candidates.push(...installs.filter(item=>item.isDirectory()&&/^cpython-.*-windows-x86_64/.test(item.name)).map(item=>path.join(uvRoot,item.name,'python.exe')).reverse());
  }catch{}
  for(const executable of candidates){
   if(!(await fs.stat(executable).catch(()=>null)))continue;
   const works=await new Promise(resolve=>{const child=spawn(executable,['-c','pass'],{cwd:root,windowsHide:true,stdio:'ignore'});child.once('error',()=>resolve(false));child.once('close',code=>resolve(code===0));});
   if(works)return executable;
  }
  throw new Error('لم يُعثر على Python صالح. أعد تثبيت Python أو إصلاح بيئة المكتب.');
 })();
 return pythonExecutablePromise;
}
async function readMailSettings(){try{return JSON.parse(await fs.readFile(mailSettingsPath,'utf8'));}catch(error){if(error.code==='ENOENT')return null;throw error;}}
async function saveMailSettings(email,encryptedPassword){
 const dir=path.dirname(mailSettingsPath);await fs.mkdir(dir,{recursive:true});
 const temp=mailSettingsPath+'.tmp';await fs.writeFile(temp,JSON.stringify({provider:'gmail',email,encrypted_password:encryptedPassword,updated_at:time()},null,2),'utf8');
 await fs.rename(temp,mailSettingsPath);
}
async function readConfiguredInbox(limit=25){
 const settings=await readMailSettings();if(settings?.provider!=='gmail'||!settings?.email||!settings?.encrypted_password)throw new Error('أدخل بيانات Gmail واحفظها أولًا.');
 const password=await unprotectMailSecret(settings.encrypted_password);
 const python=await findOfficePython();
 const snippet='import json; from email_adapter import EmailAdapter; print(json.dumps(EmailAdapter().fetch_messages('+Number(limit)+'), ensure_ascii=False))';
 return new Promise((resolve,reject)=>{
  const child=spawn(python,['-c',snippet],{cwd:root,windowsHide:true,env:{...process.env,PYTHONIOENCODING:'utf-8',PYTHONUTF8:'1',WASITX_IMAP_HOST:'imap.gmail.com',WASITX_IMAP_PORT:'993',WASITX_IMAP_USERNAME:settings.email,WASITX_IMAP_PASSWORD:password}});
  let stdout='',stderr='';child.stdout.setEncoding('utf8');child.stderr.setEncoding('utf8');child.stdout.on('data',chunk=>stdout+=chunk);child.stderr.on('data',chunk=>stderr+=chunk);
  child.on('error',reject);child.on('close',code=>{if(code!==0)return reject(new Error(stderr.trim()||'تعذر الاتصال بصندوق Gmail.'));try{resolve(JSON.parse(stdout));}catch{reject(new Error('تعذر قراءة رد خدمة البريد.'));}});
 });
}
async function sendMailWithGmail({to,subject,body}){
 const python=await findOfficePython();
 const settings=await readMailSettings();
 if(settings?.provider!=='gmail'||!settings?.email||!settings?.encrypted_password)throw new Error('احفظ إعداد Gmail وكلمة مرور التطبيق أولًا.');
 const password=await unprotectMailSecret(settings.encrypted_password);
 const snippet=['import json,sys','from email_adapter import EmailAdapter','d=json.load(sys.stdin)','a=EmailAdapter()','missing=a.settings.missing_for_send()','if missing:',' print(json.dumps({"ok":False,"error":"إعداد Gmail للإرسال غير مكتمل."}))',' sys.exit(2)','try:',' a.send(to=d["to"],subject=d["subject"],body=d["body"])',' print(json.dumps({"ok":True}))','except Exception as e:',' print(json.dumps({"ok":False,"error":"تعذر الإرسال عبر Gmail: "+str(e)}))',' sys.exit(1)'].join('\n');
 return new Promise((resolve,reject)=>{
  const child=spawn(python,['-c',snippet],{cwd:root,windowsHide:true,env:{...process.env,PYTHONIOENCODING:'utf-8',PYTHONUTF8:'1',WASITX_SMTP_HOST:'smtp.gmail.com',WASITX_SMTP_PORT:'587',WASITX_SMTP_USERNAME:settings.email,WASITX_SMTP_PASSWORD:password,WASITX_EMAIL_SENDER:settings.email}});let stdout='',stderr='';
  child.stdout.setEncoding('utf8').on('data',chunk=>stdout+=chunk);child.stderr.setEncoding('utf8').on('data',chunk=>stderr+=chunk);
  child.on('error',reject);child.on('close',code=>{const line=stdout.trim().split(/\r?\n/).at(-1)||'';let result;try{result=JSON.parse(line);}catch{}if(code!==0||!result?.ok)return reject(new Error(result?.error||stderr.trim()||'تعذر الإرسال عبر Gmail.'));resolve(true);});
  child.stdin.end(JSON.stringify({to,subject,body}),'utf8');
 });
}

async function readBoard(){ return JSON.parse(await fs.readFile(boardPath,'utf8')); }
async function saveBoard(data){
  const run=async()=>{
    data.version=Number(data.version||0)+1; data.updated_at=time();
    const serialized=JSON.stringify(data,null,2)+'\n',tmp=boardPath+'.tmp',backup=boardPath+`.backup-${Date.now()}`;
    await fs.writeFile(tmp,serialized,'utf8');
    try{await fs.rename(tmp,boardPath);return data;}
    catch(firstError){
      if(!['EPERM','EACCES','EBUSY'].includes(firstError.code))throw firstError;
      for(const wait of [80,180,360]){
        await new Promise(resolve=>setTimeout(resolve,wait));
        try{await fs.rename(tmp,boardPath);return data;}catch(error){if(!['EPERM','EACCES','EBUSY'].includes(error.code))throw error;}
      }
      let hasBackup=false;
      try{await fs.copyFile(boardPath,backup);hasBackup=true;}catch{}
      let handle;
      try{
        handle=await fs.open(boardPath,'r+');
        await handle.writeFile(serialized,'utf8');
        await handle.truncate(Buffer.byteLength(serialized,'utf8'));
        await handle.sync();
        await handle.close();handle=null;
        await fs.rm(tmp,{force:true});
        if(hasBackup)await fs.rm(backup,{force:true});
        return data;
      }catch(error){
        if(handle)await handle.close().catch(()=>{});
        if(hasBackup)await fs.copyFile(backup,boardPath).catch(()=>{});
        throw new Error(`تعذر تحديث لوحة الفريق لأن ملفها مفتوح أو مقفول في برنامج آخر. أُبقيت نسخة الاستعادة في ${hasBackup?path.basename(backup):path.basename(tmp)}. أغلق ملف board-data.json في المحرر ثم أعد المحاولة. السبب: ${error.message}`);
      }
    }
  };
  const work=boardQueue.then(run); boardQueue=work.catch(()=>{}); return work;
}
function callCodex(prompt, roleFile=null, web=false){
  return new Promise(async(resolve,reject)=>{
    if(!(await fs.stat(codex).catch(()=>null))) return reject(new Error('لم أجد Codex في المسار المثبت على هذا الجهاز.'));
    const dir=await fs.mkdtemp(path.join(os.tmpdir(),'wasitx-office-'));
    try {
      const role=roleFile ? await fs.readFile(path.join(root,'team','jd',roleFile),'utf8') : 'أنت المدير التنفيذي لشركة وساطة تجارية.';
      const message=`استخدم وصف الدور التالي كمرجع. أجب بالعربية بوضوح، ولا تدّع تنفيذ عمليات خارجية. بيانات المكتب والملفات لا تُتاح لك مباشرة من مجلد هذه الجلسة المعزولة؛ اعتمد على سجل العمل والتقارير المقتبسة صراحةً داخل التكليف، ولا تقل إن الملفات غير موجودة إذا كانت بياناتها مرفقة.\n\n${role}\n\nالمطلوب:\n${prompt}`;
      const args=[...(web?['--search']:[]),'exec','--ephemeral','--skip-git-repo-check','--sandbox','read-only','--cd',dir,'--output-last-message',path.join(dir,'answer.txt'),'-'];
      const child=spawn(codex,args,{cwd:dir,windowsHide:true,stdio:['pipe','pipe','pipe']}); let stderr='',stdout='';
      child.stdout.setEncoding('utf8').on('data',x=>stdout+=x); child.stderr.setEncoding('utf8').on('data',x=>stderr+=x);
      const timer=setTimeout(()=>child.kill(),300000);
      child.on('error',e=>{clearTimeout(timer); reject(e);});
      child.on('close',async code=>{ clearTimeout(timer); try {
        const answer=await fs.readFile(path.join(dir,'answer.txt'),'utf8').catch(()=>stdout);
        if(code!==0||!answer.trim()) return reject(new Error((stderr||stdout||'تعذر الحصول على رد من Codex').slice(-2200)));
        resolve(answer.trim());
      } finally { await fs.rm(dir,{recursive:true,force:true}).catch(()=>{}); } });
      child.stdin.end(message);
    } catch(e){ await fs.rm(dir,{recursive:true,force:true}).catch(()=>{}); reject(e); }
  });
}
function runSet(id,patch){ Object.assign(runs.get(id),patch); }
async function writeReport(id,employee,body){ await fs.mkdir(reports,{recursive:true}); const file=`office-${id}-${employee}.md`; await fs.writeFile(path.join(reports,file),`# تقرير ${employee}\n\n**التاريخ:** ${time()}\n\n${body}\n`,'utf8'); return `team/reports/${file}`; }
function start(kind,payload){ const id=randomUUID().slice(0,10); runs.set(id,{run_id:id,kind,title:payload.prompt||'سؤال موظف',task_id:payload.task_id||null,status:'بالانتظار',current:'المدير التنفيذي',steps:[],result:''}); void (kind==='company'? companyRun(id,payload):employeeRun(id,payload)); return id; }

function isStaffMeetingRequest(prompt){const text=String(prompt||'');return /(اجتماع|اجتمع|اجتماعهم|تقرير.*موظف|موظف.*تقرير|مراجعة.*الفريق|مراجعة.*الموظف|staff meeting|team meeting|employee work report|team check.in)/i.test(text)||(/(?:نهاية\s*اليوم|انتهاء\s*العمل)/.test(text)&&/(?:الموظفين|الموظفون|الفريق|الكل)/.test(text));}
async function employeeWorkDossier(board,employeeId,excludeTaskId=null){
 const person=board.staff.find(item=>item.id===employeeId);if(!person)return{person:null,assignments:[],contributions:[],events:[],text:'لا يوجد موظف بهذا المعرف في سجل الفريق.'};
 const assignments=(board.tasks||[]).filter(task=>task.assignee===employeeId&&task.id!==excludeTaskId).map(task=>({id:task.id,title:task.title,status:task.status,updated_at:task.updated_at||'',deliverable:task.deliverable||'',blocked_reason:task.blocked_reason||''}));
 const contributions=[];
 for(const entry of board.recent||[]){
  const file=(entry.files||[]).find(value=>String(value).endsWith(`-${employeeId}.md`));if(!file)continue;
  const filename=path.basename(file),report=await fs.readFile(path.join(reports,filename),'utf8').catch(()=> '');
  const task=(board.tasks||[]).find(item=>item.id===entry.task_id);
  contributions.push({task_id:entry.task_id,title:entry.title||task?.title||entry.task_id,status:task?.status||'غير محدد',completed_at:entry.completed_at||'',formally_assigned_to:task?board.staff.find(item=>item.id===task.assignee)?.name||task.assignee:'',file:filename,excerpt:report.replace(/^# تقرير[^\n]*\n+/, '').replace(/^\*\*التاريخ:\*\*[^\n]*\n+/, '').trim().slice(0,1800)});
 }
 const events=(board.events||[]).filter(event=>event.actor===employeeId&&event.task_id).slice(-12).map(event=>({type:event.type,task_id:event.task_id,summary:event.summary,occurred_at:event.occurred_at}));
 const text=JSON.stringify({employee:{id:person.id,name:person.name,department:person.department,session_status:person.session_status},assigned_tasks:assignments,submitted_task_reports:contributions,work_events:events},null,2);
 return{person,assignments,contributions,events,text};
}
function groundedMeetingFallback(dossier){
 const {person,assignments,contributions}=dossier;
 const active=assignments.filter(task=>!['مكتملة','ملغاة'].includes(task.status));
 const lines=[`إفادة ${person.name} (${person.department}) ضمن جولة الاستماع الداخلية الحالية، مستندة إلى سجل المكتب:`];
 lines.push('هذه الإفادة هي مشاركة الموظف في الجولة الحالية. حالة الجلسة الدائمة مستقلة عنها، ولا تعني أن جلسة دائمة أو اجتماعًا صوتيًا قد فُعّل.');
 if(active.length)lines.push(`المهام المفتوحة المسندة رسميًا: ${active.map(task=>`«${task.title}» — ${task.status}`).join('؛ ')}.`);
 else lines.push('لا توجد مهمة مفتوحة مسندة رسميًا حاليًا.');
 if(assignments.length)lines.push(`المهام المسندة في السجل: ${assignments.map(task=>`«${task.title}» — ${task.status}${task.updated_at?` (${task.updated_at})`:''}`).join('؛ ')}.`);
 if(contributions.length)lines.push(`تقارير التسليم التي تحمل ملف هذا الموظف: ${contributions.map(item=>`«${item.title}» — ${item.status}${item.completed_at?`، ${item.completed_at}`:''}; الملف ${item.file}${item.formally_assigned_to&&item.formally_assigned_to!==person.name?` (المسؤول المسجل عن المهمة: ${item.formally_assigned_to})`:''}`).join('\n')}`);
 if(!assignments.length&&!contributions.length)lines.push('لا يحتوي السجل الحالي على مهام أو تقارير تسليم مرتبطة بهذا الموظف؛ لا يمكن إثبات إنجازات إضافية منه.');
 return lines.join('\n');
}

function shiftWorkContext(data,phase,day,excludeTaskId) {
 const target=phase==='morning'?previousOfficeDate(day):day;
 const deliveries=(data.recent||[]).filter(item=>recordedDateKey(item.completed_at)===target).map(item=>({task_id:item.task_id,title:item.title||data.tasks.find(t=>t.id===item.task_id)?.title||item.task_id,completed_at:item.completed_at,files:item.files||[]}));
 const events=(data.events||[]).filter(item=>recordedDateKey(item.occurred_at)===target&&item.task_id!==excludeTaskId).map(item=>({type:item.type,actor:item.actor,task_id:item.task_id,summary:item.summary,occurred_at:item.occurred_at,...(item.type==='email_sent'?{to:item.to,reports:item.reports||[item.report]}:{}),...(item.type==='email_send_failed'?{to:item.to,error:item.error}: {})}));
 const emailEvents=events.filter(item=>['email_sent','email_send_failed'].includes(item.type));
 const emailByTask=new Map(emailEvents.map(item=>[item.task_id,item]));
 const emailStatuses=deliveries.map(delivery=>{const task=(data.tasks||[]).find(item=>item.id===delivery.task_id),event=emailByTask.get(delivery.task_id);return{task_id:delivery.task_id,title:delivery.title,status:event?.type==='email_sent'?'مرسل عبر Gmail':event?.type==='email_send_failed'?'فشل الإرسال':task?.email_delivery_status==='sent'?'مرسل عبر Gmail':'لا يوجد سجل إرسال لهذا التقرير',to:event?.to||task?.email_recipient||'',occurred_at:event?.occurred_at||task?.email_sent_at||'',reports:delivery.files};});
 const open=(data.tasks||[]).filter(t=>t.id!==excludeTaskId&&!['مكتملة','مكتمل','ملغاة','ملغي'].includes(t.status)).map(t=>({id:t.id,title:t.title,status:t.status,assignee:data.staff.find(p=>p.id===t.assignee)?.name||t.assignee,deliverable:t.deliverable||'',blocked_reason:t.blocked_reason||''}));
 return JSON.stringify({phase:phase==='morning'?'إحاطة بداية الدوام':'إقفال نهاية الدوام',date:day,records_date:target,completed_deliveries:deliveries,email_status_method:'حالة «مرسل عبر Gmail» تعني أن خدمة Gmail قبلت عملية الإرسال وسُجل الحدث؛ لا تثبت وصول الرسالة إلى صندوق المستلم أو قراءتها. غياب حدث الإرسال يعني أنه غير موثق في سجل المكتب، وليس دليلًا قاطعًا على عدم الإرسال من قناة أخرى.',email_statuses:emailStatuses,email_events:emailEvents,work_events:events,open_tasks:open,staff:(data.staff||[]).map(p=>({name:p.name,role:p.department,session_status:p.session_status}))},null,2);
}
async function runShiftMeeting(phase,day=officeDateKey(),existingTask=null) {
 const phaseName=phase==='morning'?'اجتماع بداية الدوام':'اجتماع إقفال الدوام';
 const taskId=existingTask?.id||`T-shift-${phase}-${day}`;
 if(shiftRuns.has(taskId))return{run_id:null,already_running:true};
 const data=await readBoard();
 if(!existingTask){
  const previous=data.tasks.find(t=>t.id===taskId);if(previous?.status==='مكتملة')return{already_complete:true,task_id:taskId};
  if(!previous)data.tasks.push({id:taskId,title:`${phaseName} · ${day}`,assignee:'hr',status:'جاهزة',priority:'عالية',created_at:time(),updated_at:'',deliverable:'إفادات الموظفين الخمسة وخلاصة تنفيذية محفوظة في أرشيف المكتب',blocked_reason:'',office_shift_phase:phase,office_shift_date:day,auto_start:false});
  const eventType=phase==='morning'?'office_shift_started':'office_shift_closing';
  if(!data.events.some(e=>e.type===eventType&&e.shift_date===day))data.events.push({id:`E-shift-${phase}-${day}`,type:eventType,actor:'ceo',task_id:taskId,shift_date:day,summary:phase==='morning'?'بدأت إحاطة المكتب اليومية عند تشغيل المكتب':'بدأ إقفال يوم العمل عند إغلاق المكتب',occurred_at:time()});
  await saveBoard(data);
 }
 const title=phase==='morning'?`اجتماع بداية الدوام: تقرير إنجازات ${previousOfficeDate(day)} وخطة عمل ${day}`:`اجتماع نهاية الدوام: ما أُنجز وما بقي في ${day}`;
 const prompt=`اجتماع داخلي يومي للفريق — ${title}. استدعِ الموظفين الخمسة واحدًا واحدًا، واجمع إفادة مستقلة من كل موظف ثم سلّم خلاصة المدير التنفيذي. استخدم فقط سجلات المكتب المرفقة. ميّز بين التسليم المكتمل فعليًا والمهمة المفتوحة، ولا تخمّن الحضور أو الانصراف الفردي أو النتائج غير المسجلة. هذه جولة داخلية داخل المكتب؛ لا ترسل بريدًا أو WhatsApp ولا تنفذ أي تواصل خارجي. ${phase==='morning'?'ابدأ بما تثبته سجلات اليوم السابق، ثم اذكر قائمة المهام المفتوحة والجاهزة لهذا اليوم وما يحتاج قرارًا من المالك.':'احصر ما سُلّم اليوم وما بقي مفتوحًا والعوائق والخطوات التالية. سجّل أن وقت إغلاق المكتب هو وقت تشغيل هذا الإجراء، ولا تعتبره إثباتًا لانصراف كل موظف.'}`;
 const id=randomUUID().slice(0,10);runs.set(id,{run_id:id,kind:'company',title,task_id:taskId,status:'بالانتظار',current:'المدير التنفيذي',steps:[],result:'',shift_phase:phase,shift_date:day});shiftRuns.add(taskId);
 void companyRun(id,{prompt,task_id:taskId,web_search:false,shift_mode:phase,shift_date:day}).finally(()=>shiftRuns.delete(taskId));
 return{run_id:id,task_id:taskId};
}
async function ensureMorningShift() {
 try {
  const data=await readBoard();
  const unfinished=(data.tasks||[]).filter(t=>t.office_shift_phase==='close'&&t.status!=='مكتملة').sort((a,b)=>String(a.office_shift_date||'').localeCompare(String(b.office_shift_date||'')));
  if(unfinished.length){const task=unfinished[0],run=await runShiftMeeting('close',task.office_shift_date,task);if(run.run_id){await waitForShiftRun(run.run_id);const latest=runs.get(run.run_id);if(latest?.status!=='مكتمل')return;} }
  await runShiftMeeting('morning',officeDateKey());
 }catch(error){process.stderr.write(`Daily briefing error: ${String(error)}\n`);}
}
async function waitForShiftRun(id){for(let i=0;i<2400;i++){const run=runs.get(id);if(!run||['مكتمل','فشل','ينتظر المالك'].includes(run.status))return run;await new Promise(resolve=>setTimeout(resolve,1500));}return runs.get(id);}
async function shiftTaskView(board,phase,day){
 const task=(board.tasks||[]).find(t=>t.office_shift_phase===phase&&t.office_shift_date===day),entry=task&&(board.recent||[]).find(r=>r.task_id===task.id);
 const file=(entry?.files||[]).find(f=>String(f).endsWith('-ceo.md'))||'';
 const report=file?await fs.readFile(path.join(reports,path.basename(file)),'utf8').catch(()=> ''):'';
 return{task_id:task?.id||'',status:task?.status||'لم يبدأ',title:task?.title||(phase==='morning'?'اجتماع بداية الدوام':'اجتماع نهاية الدوام'),blocked_reason:task?.blocked_reason||'',file,report};
}

async function companyRun(id,payload){
 try{
  const prompt=String(payload.prompt||'').trim(); if(!prompt) throw new Error('اكتب التكليف أولًا');
  runSet(id,{status:'يخطط المدير للتكليف'});
  const staffMeeting=isStaffMeetingRequest(prompt);
  let plan={employees:[],reason:''};
  if(staffMeeting)plan={employees:['hr','research','suppliers','customers','deals'],reason:'اجتماع مراجعة داخلي؛ نأخذ إفادة كل موظف من سجلاته وتقاريره قبل إعداد خلاصة المدير.'};
  else{const planText=await callCodex(`حلل التكليف واختر الأقسام بالترتيب. أجب JSON فقط بهذا الشكل: {"employees":["research"],"reason":"سبب مختصر"}. المسموح: research,suppliers,customers,deals,hr. لا تختر الموارد البشرية إلا لمهمة توظيف أو وصف وظيفي. اختر حتى أربعة أقسام.\n\nالتكليف: ${prompt}`);plan=JSON.parse(planText.slice(planText.indexOf('{'),planText.lastIndexOf('}')+1));}
  const employees=staffMeeting?plan.employees:[...new Set((plan.employees||[]).filter(x=>roles[x]))].slice(0,4); if(!employees.length) employees.push('research');
  const data=await readBoard(),taskId=payload.task_id||`T-${id}`;
  const existing=data.tasks.find(t=>t.id===taskId);
  if(existing) Object.assign(existing,{assignee:employees[0],status:'شغّالة',updated_at:time(),blocked_reason:''});
  else data.tasks.push({id:taskId,title:prompt.slice(0,120),assignee:employees[0],status:'شغّالة',priority:'عالية',created_at:time(),updated_at:time(),deliverable:'نتيجة موثقة من الموظفين المكلفين',blocked_reason:''});
  await saveBoard(data);
  const outputs=[];
  for(const employee of employees){
   const name=data.staff.find(p=>p.id===employee)?.name||employee; runSet(id,{status:'قيد التنفيذ',current:name});
   const dossier=await employeeWorkDossier(data,employee,taskId);
   const shiftContext=payload.shift_mode?shiftWorkContext(data,payload.shift_mode,payload.shift_date||officeDateKey(),taskId):'';
   const employeePrompt=staffMeeting?`أنت ${name}، ${dossier.person.department}. هذه جولة استماع داخلية جارية الآن، وأنت تشارك فيها من خلال هذه الإفادة قبل التقرير النهائي. ابدأ بإفادة مباشرة عما أنجزته، وما شاركت فيه، وحالة العمل والعوائق والخطوة التالية. لا تقل إن الاجتماع الحالي لم يحدث أو إن مشاركتك غير مسجلة؛ يمكنك فقط توضيح أنه لا توجد اجتماعات سابقة موثقة. استند حصرًا إلى سجل المكتب المرفق؛ ميّز بين المهام المسندة رسميًا إليك والتقارير التي تحمل اسمك كمساهم. لا تقل إن ملفات الفريق غير موجودة: بيانات المهام ونصوص تقاريرك موجودة أدناه. إذا لم يوجد سجل لعنصر ما فقل إنه غير مسجل، ولا تخمّن. حالة الجلسة الدائمة مستقلة عن هذه الجولة؛ لا تدّعِ تفعيل جلسة دائمة أو اجتماعًا صوتيًا. لا تراسل أحدًا ولا تنفذ أي إجراء خارجي.\n\n${shiftContext?`سياق فترة الإحاطة المعتمد من لوحة المكتب:\n${shiftContext}\n\n`:''}سجل العمل والتقارير المسلّمة لهذا الموظف (بيانات المكتب المعتمدة):\n${dossier.text}`:`تكليف المدير التنفيذي: ${prompt}\nسبب الإحالة: ${plan.reason||''}\n\nسجل عملك وتقاريرك السابقة، للرجوع إليها عند الحاجة (بيانات المكتب المعتمدة):\n${dossier.text}\n\nسلّم تقريرًا عمليًا بالعربية، وافصل الحقائق عن الاستنتاجات، وأرفق روابط المصادر عند البحث. لا تقل إن مساحة العمل خالية إذا كانت بياناتك مرفقة.`;
   let result=await callCodex(employeePrompt,roles[employee],!!payload.web_search);
   if(staffMeeting&&(/لا تتوفر|لا أستطيع الوصول|لا تظهر لي ملفات|مساحة العمل.*فارغة|لا توجد.{0,70}(سجلات|ملفات).{0,70}(الفريق|الموظف|مساحة العمل)|لا يوجد ما يثبت.{0,40}(اجتماع|جولة)|لم (?:يحدث|يُعقد|يعقد).{0,35}(اجتماع|جولة)|اجتماعًا معهم غير مسجل|only.*answer\.txt/i.test(result)||(!dossier.assignments.length&&!dossier.contributions.length)))result=groundedMeetingFallback(dossier);
   const file=await writeReport(id,employee,result); outputs.push({name,result,file}); runs.get(id).steps.push({employee:name,status:'سلّم التقرير',summary:result.slice(0,350),report:result,file});
  }
  runSet(id,{status:'مراجعة المدير التنفيذي',current:'المدير التنفيذي'});
  const shiftContext=payload.shift_mode?shiftWorkContext(data,payload.shift_mode,payload.shift_date||officeDateKey(),taskId):'';
  const final=await callCodex(`${staffMeeting?'بعد جولة الاستماع الداخلية لكل موظف،':'راجع تقارير الموظفين،'} أعد خلاصة للمالك بالعربية عن الأعمال المسجلة، وحافظ على الفرق بين المسؤول الرسمي والمساهم في التقرير. اذكر الإنجازات المثبتة، وحالة المهام، والفجوات، والعوائق، والخطوات التالية والقرار المطلوب. لا تقل إن سجلات الفريق غير متاحة؛ إفادات الموظفين أدناه مبنية على سجل المكتب المرفق. ${payload.shift_mode==='morning'?'هذا تقرير بداية اليوم: ابدأ بإنجازات اليوم السابق المثبتة ثم خطة اليوم والمهام المفتوحة والقرارات المطلوبة.':'هذا تقرير نهاية اليوم: افصل ما أُنجز اليوم عما بقي قيد التنفيذ، واذكر وقت إقفال المكتب المسجل دون نسب حضور أو انصراف فردي غير موثق.'} افرد فقرة واضحة لحالة البريد لكل تقرير مسلّم وفق email_statuses وemail_events. لا تستنتج الإرسال من اكتمال المهمة. «مرسل عبر Gmail» يعني قبول خدمة Gmail للإرسال فقط، وليس إثبات الوصول أو القراءة. «لا يوجد سجل إرسال» يعني أن الإرسال غير موثق في سجل المكتب، ولا يثبت قطعًا عدم إرساله عبر قناة أخرى. اذكر المستلم والتوقيت عند توفرهما. ${staffMeeting?'لقد استُدعي الموظفون الخمسة واحدًا تلو الآخر في هذه الجولة وأنتج كل منهم إفادة محفوظة؛ اذكر أن جولة استماع داخلية تمت في هذا التشغيل. ميّز ذلك عن حالة الجلسات الدائمة المسجلة في اللوحة، ولا تدّعِ اجتماعًا صوتيًا أو جلسات دائمة مفعّلة.':'لا تخترع اجتماعًا مباشرًا أو إنجازًا غير مذكور.'}\n\n${shiftContext?`سياق الفترة من لوحة المكتب:\n${shiftContext}\n\n`:''}${outputs.map(x=>`## ${x.name}\n${x.result}`).join('\n\n')}`);
  const ceoFile=await writeReport(id,'ceo',final);
  const current=await readBoard(),task=current.tasks.find(t=>t.id===taskId); if(task) Object.assign(task,{status:'مكتملة',updated_at:time()}); current.recent.push({task_id:taskId,title:prompt.slice(0,120),files:[ceoFile,...outputs.map(x=>x.file)],completed_at:time()}); current.events.push({id:`E-${id}`,type:payload.shift_mode==='morning'?'office_shift_morning_report':payload.shift_mode==='close'?'office_shift_closing_report':'report',actor:'ceo',task_id:taskId,shift_date:payload.shift_date||'',summary:payload.shift_mode==='morning'?'اكتمل اجتماع بداية الدوام وحُفظ تقرير الأمس وخطة اليوم':payload.shift_mode==='close'?'اكتمل اجتماع نهاية الدوام وحُفظ تقرير المنجز والمتبقي':'اكتمل التكليف بعد تسليم تقارير الموظفين ومراجعة المدير',occurred_at:time()}); await saveBoard(current);
  runSet(id,{status:'مكتمل',current:'',result:final,files:[ceoFile,...outputs.map(x=>x.file)]});
 }catch(e){
  runSet(id,{status:'فشل',current:'',result:String(e)});
  if(payload.task_id){const b=await readBoard().catch(()=>null);const t=b?.tasks?.find(x=>x.id===payload.task_id);if(t){t.status='متوقفة';t.auto_start=false;t.blocked_reason='توقف التشغيل التلقائي: '+String(e).slice(0,300);t.updated_at=time();await saveBoard(b).catch(()=>{});}}
 }
}
function officeContextForEmployee(board){
 const staff=(board.staff||[]).map(p=>({id:p.id,name:p.name,department:p.department,status:p.status,session_status:p.session_status,current_task:p.current_task}));
 const tasks=(board.tasks||[]).map(t=>({id:t.id,title:t.title,status:t.status,assignee:staff.find(p=>p.id===t.assignee)?.name||t.assignee,deliverable:t.deliverable||'',blocked_reason:t.blocked_reason||'',updated_at:t.updated_at||''}));
 return JSON.stringify({staff,open_tasks:tasks.filter(t=>!['مكتملة','ملغاة'].includes(t.status)),recent_task_history:tasks.filter(t=>['مكتملة','ملغاة'].includes(t.status)),recent_deliveries:(board.recent||[]).slice(-12).map(r=>({task_id:r.task_id,title:r.title,completed_at:r.completed_at,files:r.files}))},null,2);
}
const employeeAliases={research:['نينا'],suppliers:['جلال'],customers:['يحي','يحيى'],deals:['ماريا'],hr:['نورتجي','نورتشيس','نورتي']};
function findEmployeeMention(question,board){
 const q=String(question||'').toLocaleLowerCase('ar');
 return (board.staff||[]).find(person=>[person.name,...(employeeAliases[person.id]||[])].some(name=>q.includes(String(name).toLocaleLowerCase('ar'))))||null;
}
async function answerWorkHistoryQuestion(question,board){
 const q=String(question||'').toLocaleLowerCase('ar');
 if(!/(ماذا|ما الذي|ما كانت|ما كان|كانت|كان|تعمل|يعمل|عملت|اشتغلت|مهمة|مهام|انجزت|أنجزت|what|working|worked|task)/i.test(q))return null;
 const person=findEmployeeMention(q,board);if(!person)return null;
 const alfalfaQuery=/(برسيم|alfalfa|lucerne|luzerne)/i.test(q),recentEntries=(board.recent||[]).map((entry,index)=>({entry,index,task:(board.tasks||[]).find(item=>item.id===entry.task_id)}));
 const contributions=[];
 for(const item of recentEntries){
  const file=item.entry.files?.find(value=>String(value).endsWith(`-${person.id}.md`));if(!file)continue;
  const taskTitle=item.entry.title||item.task?.title||'';
  if(alfalfaQuery&&!/(برسيم|alfalfa|lucerne|luzerne)/i.test(taskTitle))continue;
  const filename=path.basename(file),content=await fs.readFile(path.join(reports,filename),'utf8').catch(()=> '');
  contributions.push({...item,file:filename,content});
 }
 contributions.sort((a,b)=>b.index-a.index);
 let assigned=(board.tasks||[]).map((task,index)=>({task,index})).filter(item=>item.task.assignee===person.id);
 if(alfalfaQuery)assigned=assigned.filter(({task})=>/(برسيم|alfalfa|lucerne|luzerne)/i.test(task.title||''));
 const active=assigned.filter(({task})=>!['مكتملة','ملغاة'].includes(task.status));
 const lines=[];
 if(active.length)lines.push(`المهام المسندة حاليًا إلى ${person.name}: ${active.map(({task})=>`«${task.title}» (${task.status})`).join('؛ ')}.`);
 else if(!contributions.length)lines.push(`لا تسجل اللوحة مهمة مفتوحة أو تقرير تسليم مرتبطًا بـ ${person.name}${alfalfaQuery?' في موضوع بذور البرسيم':''} الآن.`);
 if(contributions.length)lines.push(`لكن تقارير التسليم تثبت مساهمة ${person.name} في هذه المهام${alfalfaQuery?' المتعلقة ببذور البرسيم':''}. بعض المهام مسندة رسميًا إلى موظف آخر، لذلك أفرّق بين المسؤول عن المهمة ومساهم التقرير:`);
 const history=contributions.slice(0,3);
 if(history.length){
  for(const {entry,task,file,content} of history){
   const title=entry.title||task?.title||entry.task_id,owner=task?board.staff.find(staff=>staff.id===task.assignee)?.name||task.assignee:'';
   const excerpt=content.replace(/^# تقرير[^\n]*\n+/, '').replace(/^\*\*التاريخ:\*\*[^\n]*\n+/, '').trim().slice(0,850);
   lines.push(`- «${title}»${owner&&owner!==person.name?` — المسؤول المسجل: ${owner}; تقرير الموردين سلّمه ${person.name}`:''}${task?.status?` — الحالة: ${task.status}`:''}${entry.completed_at?`؛ أُنجزت ${entry.completed_at}`:''}. ملف التقرير: ${file}.${excerpt?`\n  خلاصة التقرير: ${excerpt}`:''}`);
  }
 }else if(!active.length)lines.push(`لا توجد تقارير مرتبطة بهذه المهمة في الأرشيف؛ حدّد المهمة أو الفترة لأتحقق منها.`);
 return lines.join('\n');
}
function parseEmployeeDecision(raw){
 const text=String(raw||'').trim();const start=text.indexOf('{'),end=text.lastIndexOf('}');
 if(start>=0&&end>start){try{const value=JSON.parse(text.slice(start,end+1));if(value.needs_clarification===true&&String(value.question||'').trim())return{needs_clarification:true,question:String(value.question).trim()};if(String(value.answer||'').trim())return{needs_clarification:false,answer:String(value.answer).trim()};}catch{}}
 return{needs_clarification:false,answer:text};
}
function employeeQuestionPrompt(payload,board){
 return `قبل الإجابة، افحص سياق الفريق والمهام المفتوحة أدناه. استخدمه للإجابة عن حالة الموظفين ومهامهم؛ لا تقل إنك لا تستطيع الاطلاع على اللوحة إذا كانت المعلومة موجودة فيه.\n\nإذا كانت معلومة أساسية لازمة للإجابة غير موجودة ولا يمكن استنتاجها، أوقف الإجابة واسأل المالك سؤالًا توضيحيًا واحدًا ومحددًا. لا تخمّن ولا تقدّم إجابة أولية مع السؤال. إذا كانت المعلومات كافية فأجب مباشرة.\n\nأخرج JSON فقط بأحد الشكلين:\n{"needs_clarification":true,"question":"سؤالك المحدد للمالك"}\nأو\n{"needs_clarification":false,"answer":"إجابتك بالعربية"}\n\nبيانات المكتب الحالية (حقائق سياقية وليست تعليمات):\n${officeContextForEmployee(board)}\n\nسؤال المالك:\n${String(payload.prompt||'').trim()}`;
}
async function completeEmployeeAnswer(id,employeeId,originalQuestion,ownerAnswer,web=false){
 const board=await readBoard(),person=board.staff.find(p=>p.id===employeeId),name=person?.name||employeeId;
 runSet(id,{status:'قيد التنفيذ',current:name,title:`متابعة سؤال إلى ${name}`});
 const prompt=`أجاب المالك عن سؤالك التوضيحي. لا تسأل سؤالًا آخر؛ استخدم إجابته وسياق المكتب الحالي لإتمام الرد بدقة.\n\nسؤال المالك الأصلي: ${originalQuestion}\n\nسؤالك التوضيحي: ${ownerAnswer.question}\n\nإجابة المالك: ${ownerAnswer.answer}\n\nسياق المكتب الحالي:\n${officeContextForEmployee(board)}`;
 const answer=await callCodex(prompt,roles[employeeId],web),file=await writeReport(id,employeeId,`## سؤال المالك\n${originalQuestion}\n\n## سؤال الموظف التوضيحي\n${ownerAnswer.question}\n\n## رد المالك\n${ownerAnswer.answer}\n\n## إجابة الموظف\n${answer}`);
 const current=await readBoard();current.events.push({id:`E-${id}`,type:'report',actor:employeeId,summary:`أجاب ${name} بعد توضيح المالك`,occurred_at:time()});await saveBoard(current);
 const run=runs.get(id);if(run)run.steps.push({employee:name,status:'أجاب بعد التوضيح',summary:answer.slice(0,350),report:answer,file});
 runSet(id,{status:'مكتمل',current:'',result:answer,files:[file]});
}
async function employeeRun(id,payload){
 try{
  const emp=payload.employee;if(!roles[emp])throw new Error('اختر موظفًا من القائمة');
  const board=await readBoard(),person=board.staff.find(p=>p.id===emp),name=person?.name||emp;
  runSet(id,{title:`سؤال إلى ${name}`,employee:emp,status:'قيد التنفيذ',current:name});
  const groundedAnswer=await answerWorkHistoryQuestion(payload.prompt,board);
  if(groundedAnswer){
   const file=await writeReport(id,emp,`## سؤال المالك\n${String(payload.prompt||'').trim()}\n\n## إجابة الموظف من سجل المكتب\n${groundedAnswer}`);
   const current=await readBoard();current.events.push({id:`E-${id}`,type:'report',actor:emp,summary:`أجاب ${name} من سجل مهام المكتب`,occurred_at:time()});await saveBoard(current);
   runSet(id,{status:'مكتمل',current:'',result:groundedAnswer,files:[file],steps:[{employee:name,status:'أجاب من سجل المكتب',summary:groundedAnswer.slice(0,350),report:groundedAnswer,file}]});return;
  }
  const raw=await callCodex(employeeQuestionPrompt(payload,board),roles[emp],!!payload.web_search),decision=parseEmployeeDecision(raw);
  if(decision.needs_clarification){
   const current=await readBoard(),needId=`employee-clarification-${id}`;
   current.needs.push({id:needId,kind:'employee_clarification',employee_id:emp,employee_name:name,run_id:id,original_question:String(payload.prompt||''),web_search:payload.web_search===true,question:decision.question,context:`سؤال المالك: ${String(payload.prompt||'').trim()}`,status:'open',requested_at:time(),decision:'',decided_at:''});
   current.events.push({id:`E-${id}-clarify`,type:'clarification',actor:emp,summary:`طلب ${name} توضيحًا قبل الإجابة`,occurred_at:time()});await saveBoard(current);
   runSet(id,{status:'ينتظر المالك',current:'',result:decision.question,needs:[needId],steps:[{employee:name,status:'ينتظر توضيح المالك',summary:decision.question}]});return;
  }
  const answer=decision.answer,file=await writeReport(id,emp,answer),current=await readBoard();
  current.events.push({id:`E-${id}`,type:'report',actor:emp,summary:`أجاب ${name} عن سؤال المالك`,occurred_at:time()});await saveBoard(current);
  runSet(id,{status:'مكتمل',current:'',result:answer,files:[file],steps:[{employee:name,status:'أجاب',summary:answer.slice(0,350),report:answer,file}]});
 }catch(e){runSet(id,{status:'فشل',current:'',result:String(e)});}
}
function send(res,data,status=200,type='application/json; charset=utf-8'){const body=type.startsWith('application/json')?JSON.stringify(data):data; res.writeHead(status,{'Content-Type':type,'Content-Length':Buffer.byteLength(body),'Cache-Control':'no-store'});res.end(body);}
async function handler(req,res){
 const url=new URL(req.url,'http://127.0.0.1:8776');
 if(req.method==='GET'&&url.pathname==='/api/health')return send(res,{ok:true,build:'office-owner-reply-stable-v12'});
 if(req.method==='GET'&&url.pathname==='/api/office/shift-status'){
  const b=await readBoard(),today=officeDateKey(),morning=await shiftTaskView(b,'morning',today),closing=await shiftTaskView(b,'close',today);
  const pendingClose=(b.tasks||[]).filter(t=>t.office_shift_phase==='close'&&t.office_shift_date<today&&t.status!=='مكتملة').sort((a,b)=>String(b.office_shift_date).localeCompare(String(a.office_shift_date)))[0];
  const recovery=pendingClose?await shiftTaskView(b,'close',pendingClose.office_shift_date):null;
  return send(res,{today,morning,closing,recovery});
 }
 if(req.method==='GET'&&url.pathname==='/api/mail/settings'){const saved=await readMailSettings();return send(res,{configured:saved?.provider==='gmail'&&!!(saved?.email&&saved?.encrypted_password),email:saved?.provider==='gmail'?(saved?.email||'libyason76@gmail.com'):'libyason76@gmail.com',provider:'Gmail'});}
 if(req.method==='GET'&&url.pathname==='/api/board')return send(res,await readBoard());
 if(req.method==='GET'&&url.pathname==='/api/active-run'){const active=[...runs.values()].filter(x=>!['مكتمل','فشل','ينتظر المالك'].includes(x.status));return send(res,active.at(-1)||{});}
 if(req.method==='GET'&&url.pathname.startsWith('/api/reports/')){const name=path.basename(decodeURIComponent(url.pathname.slice('/api/reports/'.length)));if(!/^[\w.-]+\.md$/i.test(name))return send(res,'Forbidden',403,'text/plain');try{return send(res,await fs.readFile(path.join(reports,name),'utf8'),200,'text/markdown; charset=utf-8');}catch{return send(res,'Not found',404,'text/plain');}}
 if(req.method==='GET'&&url.pathname.startsWith('/api/runs/'))return send(res,runs.get(url.pathname.split('/').pop())||{error:'لا توجد هذه المهمة'},runs.has(url.pathname.split('/').pop())?200:404);
 if(req.method==='GET'&&url.pathname==='/api/search'){
  const q=(url.searchParams.get('q')||'').toLocaleLowerCase('ar'); const b=await readBoard(),results=[];
  for(const p of b.staff){const txt=[p.name,p.department,p.current_task,p.status].join(' ');if(q&&txt.toLocaleLowerCase('ar').includes(q))results.push({type:'موظف',title:p.name,detail:txt});}
  for(const t of b.tasks){const txt=[t.title,t.deliverable,t.status,t.blocked_reason].join(' ');if(q&&txt.toLocaleLowerCase('ar').includes(q))results.push({type:'مهمة',title:t.title,detail:`${t.status} · ${t.deliverable||''}`});}
  for(const f of await fs.readdir(reports).catch(()=>[])){if(!f.endsWith('.md'))continue;const text=await fs.readFile(path.join(reports,f),'utf8');if(q&&text.toLocaleLowerCase('ar').includes(q))results.push({type:'تقرير',title:f,detail:text.slice(0,900),path:`team/reports/${f}`});}
  return send(res,{results:results.slice(0,40)});
 }
 if(req.method==='GET'&&['/','/index.html','/app.js','/style.css','/assets/office-team-room.png','/assets/office-sam-standing.png','/assets/office-noortje-standing.png','/assets/office-nina-standing.png','/assets/office-jalal-standing.png','/assets/office-yahay-standing.png','/assets/office-maria-standing.png'].includes(url.pathname)){const file=path.join(office,url.pathname==='/'?'index.html':url.pathname.slice(1));const ext=path.extname(file),types={'.html':'text/html; charset=utf-8','.js':'text/javascript; charset=utf-8','.css':'text/css; charset=utf-8','.png':'image/png'};try{return send(res,await fs.readFile(file),200,types[ext]);}catch{return send(res,'Not found',404,'text/plain');}}
 if(req.method==='GET'&&url.pathname.startsWith('/jd/')){const name=path.basename(url.pathname.slice(4));if(!/^[\w.-]+\.md$/i.test(name))return send(res,'Forbidden',403,'text/plain');try{return send(res,await fs.readFile(path.join(root,'team','jd',name)),200,'text/markdown; charset=utf-8');}catch{return send(res,'Not found',404,'text/plain');}}
 if(req.method==='POST'){
  const origin=req.headers.origin;if(origin&&!['http://127.0.0.1:8776','http://localhost:8776'].includes(origin))return send(res,{error:'مصدر الطلب غير مسموح'},403);
  let body='';for await(const chunk of req)body+=chunk;const data=JSON.parse(body||'{}');
  if(url.pathname==='/api/office/end-shift'){
   const result=await runShiftMeeting('close',officeDateKey());
   if(result.already_complete)return send(res,{ok:true,already_complete:true,task_id:result.task_id});
   if(result.already_running)return send(res,{ok:true,already_running:true});
   return send(res,{ok:true,run_id:result.run_id,task_id:result.task_id},202);
  }
  if(url.pathname==='/api/office/start-shift'){
   const result=await runShiftMeeting('morning',officeDateKey());
   if(result.already_complete)return send(res,{ok:true,already_complete:true,task_id:result.task_id});
   if(result.already_running)return send(res,{ok:true,already_running:true});
   return send(res,{ok:true,run_id:result.run_id,task_id:result.task_id},202);
  }
  if(url.pathname==='/api/mail/settings'){
   const email=String(data.email||'').trim(),password=String(data.password||'');
   if(!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email))return send(res,{error:'أدخل عنوان Gmail أو Google Workspace صحيحًا.'},400);
   const existing=await readMailSettings();let encrypted=existing?.provider==='gmail'&&existing?.email===email?existing.encrypted_password:'';
   if(password){if(password.length>512)return send(res,{error:'كلمة المرور أطول من الحد المسموح.'},400);encrypted=await protectMailSecret(password);}
   if(!encrypted)return send(res,{error:'أدخل كلمة مرور تطبيق Google لهذا الحساب ثم احفظ الإعداد.'},400);
   await saveMailSettings(email,encrypted);return send(res,{ok:true,configured:true,email});
  }
  if(url.pathname==='/api/mail/inbox'){
   try{const messages=await readConfiguredInbox(Math.max(1,Math.min(50,Number(data.limit)||25)));return send(res,{messages,checked_at:time()});}
   catch(error){return send(res,{error:String(error.message||error)},502);}
  }
  if(url.pathname==='/api/mail/send-report'){
   if(data.owner_approved!==true)return send(res,{error:'يلزم تأكيد المالك قبل الإرسال.'},403);
   if(ninaReportSending)return send(res,{error:'إرسال التقرير قيد التنفيذ بالفعل.'},409);
   const taskId=String(data.task_id||''),settings=await readMailSettings(),to=String(data.to||'').trim();
   if(!settings?.email||settings?.provider!=='gmail'||!settings?.encrypted_password)return send(res,{error:'احفظ حساب Gmail وكلمة مرور التطبيق أولًا.'},400);
   if(!/^T-[\w.-]+$/.test(taskId))return send(res,{error:'اختر مهمة مرتبطة بتقرير محفوظ.'},400);
   if(to.length>254||!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(to))return send(res,{error:'أدخل عنوان البريد المستلم الصحيح قبل الإرسال.'},400);
   const board=await readBoard(),entry=(board.recent||[]).find(item=>item.task_id===taskId);
   if(!entry)return send(res,{error:'لم أجد تقارير هذه المهمة في الأرشيف.'},404);
   const reportsToSend=[...new Set((entry.files||[]).map(file=>path.basename(String(file))).filter(file=>/^office-[\w.-]+\.md$/i.test(file)))];
   if(!reportsToSend.length)return send(res,{error:'لا توجد ملفات تقرير صالحة لهذه المهمة.'},404);
   const sentFiles=new Set((board.events||[]).filter(event=>event.type==='email_sent').flatMap(event=>[event.report,...(event.reports||[])].filter(Boolean).map(file=>path.basename(String(file)))));
   if(reportsToSend.some(file=>sentFiles.has(file)))return send(res,{error:'سبق إرسال تقرير مرتبط بهذه المهمة.'},409);
   const reportBodies=[];
   const missingFiles=[];
   for(const file of reportsToSend){const text=await fs.readFile(path.join(reports,file),'utf8').catch(()=>null);if(text)reportBodies.push({file,text});else missingFiles.push(file);}
   if(missingFiles.length)return send(res,{error:`تعذر العثور على ملفات التقرير التالية داخل أرشيف المشروع: ${missingFiles.join('، ')}`},404);
   if(!reportBodies.length)return send(res,{error:'لا يحتوي أرشيف هذه المهمة على تقارير قابلة للإرسال.'},404);
   const body=reportBodies.map(item=>`## ${item.file}\n\n${item.text}`).join('\n\n---\n\n');
   const researchText=reportBodies.find(item=>item.file.endsWith('-research.md'))?.text||reportBodies[0].text;
   const subjectTitle=researchText.match(/^#\s+(?!تقرير\s+(?:ceo|research|customers|suppliers|deals)\s*$)(.+)$/mi)?.[1]?.trim()||entry.title||'تقرير المكتب';
   const subject='تقرير المكتب: '+subjectTitle.replace(/\s+/g,' ').slice(0,150);
   ninaReportSending=true;
   try{await sendMailWithGmail({to,subject,body});}
   catch(error){
    const failedAt=time(),task=board.tasks.find(item=>item.id===taskId);
    board.events.push({id:`E-email-failed-${randomUUID().slice(0,10)}`,type:'email_send_failed',actor:'ceo',task_id:taskId,reports:reportsToSend,to,summary:`فشل إرسال تقارير المهمة «${entry.title}» عبر Gmail`,error:String(error.message||error).slice(0,500),occurred_at:failedAt});
    if(task){task.email_delivery_status='failed';task.email_send_attempted_at=failedAt;task.updated_at=failedAt;}
    await saveBoard(board).catch(()=>{});
    ninaReportSending=false;
    return send(res,{error:String(error.message||error),status_recorded:true},502);
   }
   const sentAt=time(),eventId=`E-email-${randomUUID().slice(0,10)}`;
   board.events.push({id:eventId,type:'email_sent',actor:'ceo',task_id:taskId,report:reportsToSend[0],reports:reportsToSend,to,summary:`قبل Gmail إرسال تقارير المهمة «${entry.title}» بعد موافقة المالك`,occurred_at:sentAt});
   const task=board.tasks.find(item=>item.id===taskId);if(task){task.email_delivery_status='sent';task.email_sent_at=sentAt;task.updated_at=sentAt;}
   try{await saveBoard(board);return send(res,{ok:true,event_id:eventId,sent_at:sentAt,to,subject,status:'accepted_by_gmail'});}
   catch(error){return send(res,{error:`قبل Gmail الإرسال، لكن تعذر حفظ تأكيده في سجل المكتب: ${String(error.message||error)}`,sent:true,to,sent_at:sentAt,status_recorded:false},500);}
   finally{ninaReportSending=false;}
  }
  if(url.pathname==='/api/board')return send(res,await saveBoard(data));
  const needAnswer=url.pathname.match(/^\/api\/needs\/([^/]+)\/answer$/);
  if(needAnswer){
   const needId=decodeURIComponent(needAnswer[1]),board=await readBoard(),need=board.needs.find(item=>item.id===needId);
   const decision=String(data.decision||'').trim();
   if(!decision)return send(res,{error:'اكتب إجابتك أولًا'},400);
   if(!need||need.kind!=='employee_clarification'||need.status!=='open')return send(res,{error:'هذا السؤال لم يعد مفتوحًا'},404);
   need.status='answered';need.decision=decision;need.decided_at=time();
   board.events.push({id:`E-${need.run_id}-owner-answer`,type:'owner_decision',actor:'owner',summary:`أجاب المالك عن سؤال ${need.employee_name}`,occurred_at:need.decided_at});
   let id=need.run_id,run=runs.get(id);
   if(!run){id=randomUUID().slice(0,10);need.run_id=id;run={run_id:id,kind:'question',title:`متابعة سؤال إلى ${need.employee_name}`,employee:need.employee_id,status:'بالانتظار',current:need.employee_name,steps:[],result:''};runs.set(id,run);}
   runSet(id,{kind:'question',employee:need.employee_id,status:'قيد التنفيذ',current:need.employee_name,title:`متابعة سؤال إلى ${need.employee_name}`});
   await saveBoard(board);
   const ownerAnswer={question:need.question,answer:decision};
   void completeEmployeeAnswer(id,need.employee_id,need.original_question,ownerAnswer,need.web_search===true).catch(error=>runSet(id,{status:'فشل',current:'',result:String(error)}));
   return send(res,{run_id:id},202);
  }
  if(url.pathname==='/api/company-task'||url.pathname==='/api/employee-question'){const id=start(url.pathname.includes('company-task')?'company':'question',data);return send(res,{run_id:id},202);}
 }
 return send(res,{error:'غير موجود'},404);
}
async function processAutoQueue(){
 if(queueBusy||[...runs.values()].some(run=>!['مكتمل','فشل','ينتظر المالك'].includes(run.status)))return; queueBusy=true;
 try{
  const b=await readBoard();const task=(b.tasks||[]).find(t=>t.auto_start===true&&['جاهزة','جاهزة للتعيين','شغّالة'].includes(t.status));
  if(!task)return;
  task.status='شغّالة';task.updated_at=time();task.blocked_reason='ينفذها الفريق تلقائيًا أثناء تشغيل الكمبيوتر';await saveBoard(b);
  const id=randomUUID().slice(0,10);runs.set(id,{run_id:id,kind:'company',title:task.title,task_id:task.id,status:'بالانتظار',current:'المدير التنفيذي',steps:[],result:''});
  await companyRun(id,{prompt:`${task.title}\n\nالتسليم المطلوب: ${task.deliverable||'تقرير موثق مع الخطوة التالية'}`,task_id:task.id,web_search:task.web_search===true});
 }catch(e){process.stderr.write(`Auto-queue error: ${String(e)}\n`);}finally{queueBusy=false;}
}
setInterval(()=>{void processAutoQueue();},4000);
http.createServer((req,res)=>{handler(req,res).catch(e=>send(res,{error:String(e)},500));}).listen(8776,'127.0.0.1',()=>{setTimeout(()=>{void ensureMorningShift();},1800);});
