"""Local Windows desktop UI for WASITx Platform v0.1."""
from __future__ import annotations
import json
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

from platform_application import PlatformApplication, create_platform_application

class PlatformWindow:
    def __init__(self, root: tk.Tk, app: PlatformApplication) -> None:
        self.root, self.app = root, app
        root.title("WASITx Platform v0.1")
        root.geometry("1180x760")
        self.show_archived_opportunities = False
        self.archive_view_button: ttk.Button | None = None
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=10, pady=10)
        self.tables: dict[str, ttk.Treeview] = {}
        for name in ("Overview", "Opportunities", "Human Gate", "Workflows", "Events & Automation", "Email", "Search", "Activity"):
            frame = ttk.Frame(self.tabs, padding=10)
            self.tabs.add(frame, text=name)
            self._build_tab(name, frame)
        self.refresh_all()

    def _build_tab(self, name: str, frame: ttk.Frame) -> None:
        bar = ttk.Frame(frame); bar.pack(fill="x", pady=(0, 8))
        ttk.Button(bar, text="Refresh", command=self.refresh_all).pack(side="left")
        if name == "Search":
            self.query, self.entity = tk.StringVar(), tk.StringVar(value="all")
            query_entry=ttk.Entry(bar, textvariable=self.query, width=32)
            query_entry.pack(side="left", padx=6)
            self._enable_clipboard(query_entry)
            ttk.Combobox(bar, textvariable=self.entity, values=("all","party","opportunity"), state="readonly", width=14).pack(side="left")
            ttk.Button(bar, text="Search local records", command=self.search).pack(side="left", padx=6)
            ttk.Label(frame, text="Supported local Party and Opportunity records only; no result does not indicate market availability.").pack(anchor="w", pady=4)
        if name == "Email":
            ttk.Button(bar, text="Connection settings", command=self.email_status).pack(side="left", padx=5)
            ttk.Button(bar, text="Read inbox", command=self.read_emails).pack(side="left", padx=5)
            ttk.Button(bar, text="Record opportunity signal", command=self.record_email_signal).pack(side="left", padx=5)
            ttk.Button(bar, text="Create draft", command=self.create_email_draft).pack(side="left", padx=5)
            ttk.Button(bar, text="Request send approval", command=self.request_email_approval).pack(side="left", padx=5)
            ttk.Button(bar, text="Send approved draft", command=self.send_approved_email).pack(side="left", padx=5)
            ttk.Label(frame, text="Messages are fetched on demand. Signal events contain references only. Sending requires Draft → Human Gate → explicit Send.").pack(anchor="w", pady=4)
        actions={"Opportunities":(("Open selected",self.open_opportunity),("Create opportunity",self.create_opportunity),("Add WhatsApp update",self.add_whatsapp_update),("Transition status",self.transition_opportunity),("Run workflow",self.run_workflow),("Archive selected",self.archive_selected),("Restore selected",self.restore_selected)),
                 "Human Gate":(("Approve",lambda:self.decide_gate("APPROVED")),("Reject",lambda:self.decide_gate("REJECTED"))),
                 "Workflows":(("Inspect resume",self.inspect_resume),("Resume explicitly",self.resume)),
                 "Events & Automation":(("Inspect event",self.inspect_event),("Process event explicitly",self.process_event))}
        for label, command in actions.get(name,()):
            ttk.Button(bar,text=label,command=command).pack(side="left",padx=5)
        if name == "Opportunities":
            self.archive_view_button = ttk.Button(
                bar, text="Show archived", command=self.toggle_archived_view
            )
            self.archive_view_button.pack(side="left", padx=5)
        tree=ttk.Treeview(frame,columns=("type","id","status","summary"),show="headings",selectmode="browse")
        for col,width in (("type",150),("id",250),("status",160),("summary",500)):
            tree.heading(col,text=col.title()); tree.column(col,width=width,anchor="w")
        tree.pack(fill="both",expand=True); self.tables[name]=tree
        self._enable_tree_clipboard(tree)
        tree.bind("<Double-1>",lambda _e,tab=name:self.open_selected(tab))

    @staticmethod
    def _data(r:dict[str,Any])->dict[str,Any]: return r.get("data",r)

    def _fill(self,name:str,records:list[dict[str,Any]])->None:
        tree=self.tables[name]; tree.delete(*tree.get_children())
        for r in records:
            d=self._data(r); rid=r.get("record_id",d.get("id",d.get("event_id","")))
            status=r.get("status",d.get("status",""))
            summary=d.get("title") or d.get("reason") or d.get("current_stage") or d.get("event_type") or d.get("action") or ""
            kind=r.get("entity_type", "activity" if "activity_id" in r else "search result")
            tree.insert("","end",iid=str(rid),values=(kind,rid,status,str(summary)[:240]))

    def refresh_all(self)->None:
        try:
            # Read each collection once. overview() already fetches several of
            # these collections, so calling it alongside the individual list
            # methods duplicated database work on every UI refresh.
            opportunities=self.app.list_opportunities(include_archived=self.show_archived_opportunities)
            pending=self.app.pending_human_gate()
            workflows=self.app.list_workflows()
            events=self.app.list_events()
            automation_runs=self.app.list_automation_runs()
            activities=self.app.activity()

            self._fill("Overview",opportunities+pending+workflows+events)
            self._fill("Opportunities",opportunities)
            self._fill("Human Gate",pending)
            self._fill("Workflows",workflows)
            self._fill("Events & Automation",events+automation_runs)
            self._fill("Activity",activities)
        except Exception as e: messagebox.showerror("Refresh failed",str(e),parent=self.root)

    def _selected(self,tab:str)->str|None:
        s=self.tables[tab].selection(); return s[0] if s else None

    def search(self)->None:
        try:self._fill("Search",self.app.search(self.query.get(),entity_type=self.entity.get()))
        except Exception as e:messagebox.showerror("Search failed",str(e),parent=self.root)

    def email_status(self)->None:
        messagebox.showinfo("Email configuration",json.dumps(self.app.email_connection_status(),ensure_ascii=False,indent=2),parent=self.root)

    def read_emails(self)->None:
        try:
            records=self.app.read_emails()
            self._email_records={r["message_id"]:r for r in records}
            self._fill("Email",[{"entity_type":"email_message","record_id":r["message_id"],"status":"READ",
                                  "data":{"title":r.get("subject",""),"reason":r.get("from","")}} for r in records])
        except Exception as e:messagebox.showerror("Email read failed",str(e),parent=self.root)

    def record_email_signal(self)->None:
        rid=self._selected("Email")
        if not rid:return
        try:
            result=self.app.record_email_signal(rid)
            messagebox.showinfo("Signal recorded",f"Reference-only event {result.get('event_id')} recorded. No workflow was started.",parent=self.root)
        except Exception as e:messagebox.showerror("Signal failed",str(e),parent=self.root)

    def create_email_draft(self)->None:
        form=self._dialog("Create email draft",("draft_id","to","subject","body"))
        if form is None:return
        try:
            result=self.app.create_email_draft(form["draft_id"],form["to"],form["subject"],form["body"])
            messagebox.showinfo("Draft created",f"{result['draft_id']} is a local draft. It has not been sent.",parent=self.root)
        except Exception as e:messagebox.showerror("Draft failed",str(e),parent=self.root)

    def request_email_approval(self)->None:
        form=self._dialog("Request Human Gate approval",("draft_id",))
        if form is None:return
        try:
            result=self.app.request_email_send_approval(form["draft_id"])
            messagebox.showinfo("Approval requested",f"Human Gate request: {result.get('gate_request_id',result.get('status'))}. No email was sent.",parent=self.root)
            self.refresh_all()
        except Exception as e:messagebox.showerror("Approval request failed",str(e),parent=self.root)

    def send_approved_email(self)->None:
        form=self._dialog("Explicitly send approved draft",("gate_request_id",))
        if form is None:return
        try:
            result=self.app.send_approved_email(form["gate_request_id"])
            messagebox.showinfo("Email sent",f"Draft {result['draft_id']} sent.",parent=self.root)
        except Exception as e:messagebox.showerror("Email send failed",str(e),parent=self.root)

    def _dialog(self,title:str,fields:tuple[str,...],*,multiline_fields:tuple[str,...]=())->dict[str,str]|None:
        win=tk.Toplevel(self.root);win.title(title);values={k:tk.StringVar() for k in fields}
        text_values:dict[str,tk.Text]={}
        for row,key in enumerate(fields):
            ttk.Label(win,text=key.replace("_"," ").title()).grid(row=row,column=0,sticky="w",padx=8,pady=5)
            if key in multiline_fields:
                text_widget=tk.Text(win,width=70,height=12,wrap="word",undo=True)
                text_widget.grid(row=row,column=1,padx=8,pady=5,sticky="nsew")
                self._enable_clipboard(text_widget)
                text_values[key]=text_widget
                clipboard_bar=ttk.Frame(win)
                clipboard_bar.grid(row=row+1,column=1,sticky="e",padx=8)
                ttk.Button(clipboard_bar,text="Paste",command=lambda w=text_widget:self._paste_clipboard(w)).pack(side="left",padx=3)
                ttk.Button(clipboard_bar,text="Copy selected",command=lambda w=text_widget:self._copy_selection(w)).pack(side="left",padx=3)
            else:
                entry=ttk.Entry(win,textvariable=values[key],width=50)
                entry.grid(row=row,column=1,padx=8,pady=5)
                self._enable_clipboard(entry)
        answer: list[dict[str, str] | None] = [None]
        def accept()->None:
            answer[0]={k:(text_values[k].get("1.0","end-1c") if k in text_values else values[k].get())
                       for k in fields}
            win.destroy()
        button_row=len(fields)+(1 if multiline_fields else 0)
        ttk.Button(win,text="Continue",command=accept).grid(row=button_row,column=1,sticky="e",padx=8,pady=8)
        win.transient(self.root);win.grab_set();self.root.wait_window(win);return answer[0]

    def _paste_clipboard(self,widget:tk.Text)->None:
        try:
            content=self.root.clipboard_get()
            try:widget.delete("sel.first","sel.last")
            except tk.TclError:pass
            widget.insert(tk.INSERT,content)
            widget.focus_set()
        except tk.TclError as exc:
            messagebox.showwarning("Paste unavailable",f"Unable to read clipboard: {exc}",parent=self.root)

    def _copy_selection(self,widget:tk.Text)->None:
        try:
            selected=widget.get("sel.first","sel.last")
            self.root.clipboard_clear()
            self.root.clipboard_append(selected)
        except tk.TclError:
            messagebox.showinfo("Nothing selected","Select text in the field before copying.",parent=self.root)

    @staticmethod
    def _enable_clipboard(widget:tk.Widget,*,read_only:bool=False)->None:
        def paste(_event:Any=None)->str:
            try:
                content=widget.clipboard_get()
                if isinstance(widget,tk.Text):
                    try:widget.delete("sel.first","sel.last")
                    except tk.TclError:pass
                elif widget.selection_present():
                    widget.delete("sel.first","sel.last")
                widget.insert(tk.INSERT,content)
            except tk.TclError:
                pass
            return "break"

        def copy(_event:Any=None,*,cut:bool=False)->str:
            try:
                selected=widget.get("sel.first","sel.last") if isinstance(widget,tk.Text) else widget.selection_get()
                widget.clipboard_clear()
                widget.clipboard_append(selected)
                if cut:
                    if isinstance(widget,tk.Text):widget.delete("sel.first","sel.last")
                    else:widget.delete("sel.first","sel.last")
            except tk.TclError:
                pass
            return "break"

        def select_all(_event:Any=None)->str:
            if isinstance(widget,tk.Text):
                widget.tag_add("sel","1.0","end-1c")
            else:
                widget.selection_range(0,tk.END)
            return "break"

        widget.bind("<Control-c>",copy)
        widget.bind("<Control-C>",copy)
        widget.bind("<Control-a>",select_all)
        widget.bind("<Control-A>",select_all)
        widget.bind("<Control-Insert>",copy)
        widget.bind("<<Copy>>",copy)
        if not read_only:
            widget.bind("<Control-v>",paste)
            widget.bind("<Control-V>",paste)
            widget.bind("<Control-x>",lambda event:copy(event,cut=True))
            widget.bind("<Control-X>",lambda event:copy(event,cut=True))
            widget.bind("<Shift-Insert>",paste)
            widget.bind("<<Paste>>",paste)
            widget.bind("<<Cut>>",lambda event:copy(event,cut=True))

        menu=tk.Menu(widget,tearoff=0)
        if not read_only:
            menu.add_command(label="Cut",command=lambda:copy(cut=True))
        menu.add_command(label="Copy",command=copy)
        if not read_only:
            menu.add_command(label="Paste",command=paste)
        menu.add_separator()
        menu.add_command(label="Select all",command=select_all)

        def show_menu(event:Any)->None:
            widget.focus_set()
            menu.tk_popup(event.x_root,event.y_root)

        widget.bind("<Button-3>",show_menu)

    @staticmethod
    def _enable_tree_clipboard(widget:ttk.Treeview)->None:
        def copy_row(_event:Any=None)->str:
            selected=widget.selection()
            if selected:
                values=widget.item(selected[0],"values")
                widget.clipboard_clear()
                widget.clipboard_append("\t".join(str(value) for value in values))
            return "break"

        widget.bind("<Control-c>",copy_row)
        widget.bind("<Control-C>",copy_row)
        widget.bind("<Control-Insert>",copy_row)
        menu=tk.Menu(widget,tearoff=0)
        menu.add_command(label="Copy selected row",command=copy_row)
        def show_menu(event:Any)->None:
            row=widget.identify_row(event.y)
            if row:
                widget.selection_set(row)
                widget.focus(row)
            menu.tk_popup(event.x_root,event.y_root)
        widget.bind("<Button-3>",show_menu)

    def create_opportunity(self)->None:
        form=self._dialog("Create opportunity",("id","type","title"))
        if form is None:return
        try:self.app.create_opportunity(form["id"],form["type"],form["title"]);self.refresh_all()
        except Exception as e:messagebox.showerror("Create failed",str(e),parent=self.root)

    def add_whatsapp_update(self)->None:
        rid=self._selected("Opportunities")
        if not rid:
            messagebox.showinfo(
                "Select an opportunity",
                "Select the opportunity row first, then choose Add WhatsApp update.",
                parent=self.root,
            )
            return
        form=self._dialog("Add WhatsApp update",("content",),multiline_fields=("content",))
        if form is None:return
        try:
            update=self.app.add_opportunity_update(rid,form["content"],source_channel="WHATSAPP")
            messagebox.showinfo(
                "Update linked",
                f"WhatsApp update {update['record_id']} was linked to {rid}. "
                "Opportunity facts and status were not changed; no workflow was started.",
                parent=self.root,
            )
            self.refresh_all()
        except Exception as e:messagebox.showerror("Update failed",str(e),parent=self.root)

    def open_selected(self,tab:str)->None:
        rid=self._selected(tab)
        if not rid:return
        try:
            if tab=="Opportunities":data=self.app.get_opportunity(rid)
            elif tab=="Email":data=getattr(self,"_email_records",{}).get(rid,{"message_id":rid})
            elif tab=="Human Gate":data=self.app.get_human_gate_request(rid)
            elif tab=="Workflows":data=self.app.get_workflow(rid)
            elif tab=="Events & Automation":
                kind=self.tables[tab].item(rid,"values")[0]
                data=self.app.get_automation_run(rid) if kind=="automation_runs" else self.app.inspect_event(rid)
            elif tab=="Activity":data=next((x for x in self.app.activity() if x["activity_id"]==rid),None)
            else:return
            if data is not None:self._show(tab+" "+rid,data)
        except Exception as e:messagebox.showerror("Unable to open record",str(e),parent=self.root)

    def open_opportunity(self)->None:
        rid=self._selected("Opportunities")
        if rid:
            data=self.app.get_opportunity(rid)
            if data:self._show("Opportunity "+rid,data)

    def decide_gate(self,decision:str)->None:
        rid=self._selected("Human Gate")
        if not rid:return
        form=self._dialog("Decision reason",("reason",))
        if form is None:return
        try:self._show("Decision recorded; execution remains separate",self.app.decide_human_gate(rid,decision,form["reason"]));self.refresh_all()
        except Exception as e:messagebox.showerror("Decision failed",str(e),parent=self.root)

    def inspect_resume(self)->None:
        rid=self._selected("Workflows")
        if rid:self._show("Resume inspection",self.app.inspect_resume(rid))

    def resume(self)->None:
        rid=self._selected("Workflows")
        if not rid:return
        form=self._dialog("Explicit resume request",("resume_request_id",))
        if form:
            try:self._show("Resume result",self.app.resume_workflow(rid,form["resume_request_id"]));self.refresh_all()
            except Exception as e:messagebox.showerror("Resume unavailable",str(e),parent=self.root)

    def inspect_event(self)->None:
        rid=self._selected("Events & Automation")
        if not rid:return
        try:
            kind=self.tables["Events & Automation"].item(rid,"values")[0]
            detail=self.app.get_automation_run(rid) if kind=="automation_runs" else self.app.inspect_event(rid)
            self._show("Record inspection",detail)
        except Exception as e:messagebox.showerror("Inspection failed",str(e),parent=self.root)

    def process_event(self)->None:
        rid=self._selected("Events & Automation")
        if not rid:return
        kind=self.tables["Events & Automation"].item(rid,"values")[0]
        if kind!="events":
            messagebox.showinfo("Automation run","Automation runs are persisted results; only event records can be explicitly processed.",parent=self.root)
            return
        try:self._show("Event result",self.app.process_event(rid));self.refresh_all()
        except Exception as e:messagebox.showerror("Processing failed",str(e),parent=self.root)

    def transition_opportunity(self)->None:
        rid=self._selected("Opportunities")
        if not rid:return
        form=self._dialog("Opportunity transition",("new_status","reason"))
        if form is None:return
        try:self.app.transition_opportunity(rid,form["new_status"],form["reason"]);self.refresh_all()
        except Exception as e:messagebox.showerror("Transition rejected",str(e),parent=self.root)

    def toggle_archived_view(self)->None:
        self.show_archived_opportunities = not self.show_archived_opportunities
        if self.archive_view_button is not None:
            self.archive_view_button.configure(
                text="Show active" if self.show_archived_opportunities else "Show archived"
            )
        self.refresh_all()

    def archive_selected(self)->None:
        rid=self._selected("Opportunities")
        if not rid:return
        if self.show_archived_opportunities:
            messagebox.showinfo("Archive opportunity","Switch to active opportunities to archive a record.",parent=self.root)
            return
        if not messagebox.askyesno("Archive opportunity","Archive this opportunity? It will remain in history and can be restored.",parent=self.root):return
        form=self._dialog("Archive opportunity",("reason",))
        if form is None:return
        try:self.app.archive_opportunity(rid,form["reason"]);self.refresh_all()
        except Exception as e:messagebox.showerror("Archive failed",str(e),parent=self.root)

    def restore_selected(self)->None:
        rid=self._selected("Opportunities")
        if not rid:return
        if not self.show_archived_opportunities:
            messagebox.showinfo("Restore opportunity","Switch to archived opportunities to restore a record.",parent=self.root)
            return
        if not messagebox.askyesno("Restore opportunity","Restore this opportunity to the active list?",parent=self.root):return
        form=self._dialog("Restore opportunity",("reason",))
        if form is None:return
        try:self.app.restore_opportunity(rid,form["reason"]);self.refresh_all()
        except Exception as e:messagebox.showerror("Restore failed",str(e),parent=self.root)

    def run_workflow(self)->None:
        rid=self._selected("Opportunities")
        if not rid:return
        form=self._dialog("Run existing workflow",("request_text",),multiline_fields=("request_text",))
        if form is None:return
        try:self._show("Workflow result",self.app.run_workflow(form["request_text"],rid));self.refresh_all()
        except Exception as e:messagebox.showerror("Workflow stopped",str(e),parent=self.root)

    def _show(self,title:str,data:Any)->None:
        win=tk.Toplevel(self.root);win.title(title)
        box=tk.Text(win,wrap="word",width=110,height=36);box.pack(fill="both",expand=True)
        self._enable_clipboard(box,read_only=True)
        box.insert("1.0",json.dumps(data,ensure_ascii=False,indent=2,default=str));box.configure(state="disabled")

def main()->None:
    root=tk.Tk();app=create_platform_application()
    root.protocol("WM_DELETE_WINDOW",lambda:(app.close(),root.destroy()))
    PlatformWindow(root,app);root.mainloop()

if __name__=="__main__":main()
