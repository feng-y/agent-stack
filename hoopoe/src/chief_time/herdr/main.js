import { View, div } from "gpui-kit";
import { v_flex, h_flex, InputState, Input, ScrollHandle, TextView } from "gpui-base";
import { exec, props, theme, run, checking } from "herdr";
import config from "./config.js";

const labels={auto:"自动",manual:"人工",paused:"暂停",stopped:"停止",pending:"待推进",active:"推进中",reviewing:"验收中",blocked:"阻塞",completed:"已完成",cancelled:"已取消",working:"执行中",done:"已完成本轮",idle:"就绪",error:"错误",unavailable:"不可达",identity_changed:"等待关联",queued:"排队",delivered:"已送达",replied:"已回复",unknown:"待核对",absent:"未送达",prepared:"待发送",processed:"已处理"};
const txt=(s)=>String(s??"");
const status=(s)=>labels[s]??txt(s);
const date=(s)=>s?new Date(s*1000).toLocaleString():"—";
const safeId=(s)=>txt(s).replace(/[^A-Za-z0-9_-]/g,"-");
const clientId=()=>Array.from({length:32},()=>Math.floor(Math.random()*16).toString(16)).join("");
const checkData={profile:{id:"check",mode:"auto",health:"check fixture",generation:1},members:[{member_id:"w-demo",handle:"worker",address:"t2",role:"worker",todo_id:"demo",status:"done",mode:"auto"}],todos:[{id:"demo",goal:"Review fixture",status:"active",mode:"auto",revision:1,priority:1,next_action:"Check",evidence:[],unmet_dependencies:[],acceptance:"Proof"}],memory:[],messages:[{id:"action:demo",kind:"dispatch",speaker:"Chief",target:"t2",body:"Inspect actual code",state:"replied",created:1,reply_id:"reply"},{id:"native:reply",kind:"native_reply",speaker:"t2",body:"**Actual native response**",created:2,relation:"chief-msg:demo"}],uncertain:0};

export default class ChiefTime extends View {
  init(_props,cx) {
    this.config={...config,...(props()??{})};
    this.tab="group"; this.todo=""; this.thread=""; this.recipient="@chief"; this.includePatrol=false;
    this.data=checking()?checkData:null; this.error=""; this.loading=false;this.sending=false;
    this.folded=new Set(); this.filter="";this.scroll=ScrollHandle.new();this.lastCount=0;
    this.storageKey="chief-time:"+this.config.machine+":"+this.config.root;
    try {this.draft=JSON.parse(localStorage.getItem(this.storageKey+":draft")??"{}");this.seen=JSON.parse(localStorage.getItem(this.storageKey+":seen")??"[]");}catch{this.draft={};this.seen=[];}
    if (!this.draft||typeof this.draft!=="object") this.draft={};
    if(!Array.isArray(this.seen))this.seen=[];
    const kept=this.draft.recipient??this.draft.sentRecipient;
    if(typeof kept==="string"&&kept.startsWith("@"))this.recipient=kept;
    this.input=InputState.new({value:this.draft.body??"",placeholder:"输入研发目标、@成员或决策…"});
    this.input.on("change",(_e,cx)=>{this.saveDraft();cx.notify();});
    this.input.on("submit",(_e,cx)=>this.send(cx));
    this.answerInput=InputState.new({placeholder:"填写用户决策"});
    if(checking())return;
    this.refresh(cx);cx.timer.every(4000,(cx)=>this.refresh(cx));
  }
  saveDraft() {
    const body=this.input.value();
    if(this.draft.body!==body||this.draft.recipient!==this.recipient){this.draft={...this.draft,body,recipient:this.recipient};}
    localStorage.setItem(this.storageKey+":draft",JSON.stringify(this.draft));
  }
  async call(args) {
    if(!this.config.cli)throw new Error("Configure the installed Chief Time CLI.");
    const profile=this.config.root?["--root",this.config.root]:[];
    const r=await exec(this.config.cli,[...profile,...args],{on:this.config.machine||null,timeout:20000});
    if(r.code!==0)throw new Error((r.stderr||r.stdout||"Command failed").slice(0,800));
    return JSON.parse(r.stdout);
  }
  refresh(cx) {
    if(this.loading||checking())return;
    this.loading=true;
    const selected=[this.todo,this.thread,this.includePatrol];
    cx.spawn(async(cx)=>{
      try {
        const args=["ui-state","--limit","80"];
        if(selected[0])args.push("--todo",selected[0]);
        if(selected[1])args.push("--thread",selected[1]);
        if(selected[2])args.push("--include-patrol");
        const data=await this.call(args);
        if(selected[0]!==this.todo||selected[1]!==this.thread||selected[2]!==this.includePatrol)return;
        const nearEnd=this.scroll.offset().y+this.scroll.viewport_size().height>=this.scroll.content_size().height-25;
        this.data=data;this.error="";
        if((nearEnd||!this.lastCount)&&data.messages.length)this.scroll.scroll_to_item(data.messages.length-1);
        this.lastCount=data.messages.length;
      }catch(e){this.error=txt(e.message||e);}
      finally{this.loading=false;cx.notify();}
    });
  }
  mutate(cx,args,after) {
    if(this.sending||checking())return;
    this.sending=true;this.error="";cx.notify();
    cx.spawn(async(cx)=>{
      try{await this.call(args);if(after)after();}catch(e){this.error=txt(e.message||e);}
      finally{this.sending=false;cx.notify();this.refresh(cx);}
    });
  }
  send(cx) {
    if(this.sending||checking())return;
    let body=this.input.value().trim();if(!body)return;
    let recipient=this.recipient;
    const match=body.match(/^(@\S+)\s+([\s\S]+)$/);
    if(match){recipient=match[1];body=match[2];}
    const old=this.draft;
    const id=(old.id&&old.sentBody===body&&old.sentRecipient===recipient)?old.id:clientId();
    this.draft={body:this.input.value(),recipient:this.recipient,id,sentBody:body,sentRecipient:recipient};
    localStorage.setItem(this.storageKey+":draft",JSON.stringify(this.draft));
    this.mutate(cx,["say",recipient,body,"--message-id",id],()=>{this.input.set_value("");this.draft={};localStorage.removeItem(this.storageKey+":draft");});
  }
  choose(target,cx){this.recipient=target;this.saveDraft();this.input.focus();cx.notify();}
  markRead(cx){
    this.seen=[...new Set([...this.seen,...(this.data?.messages??[]).map(x=>x.id)])].slice(-600);
    localStorage.setItem(this.storageKey+":seen",JSON.stringify(this.seen));cx.notify();
  }
  button(t,id,label,fn,selected=false) {
    return div().id(id).px(9).py(5).rounded(6).text_size(12).font_medium()
      .bg(selected?t.selected:t.raised).text_color(selected?t.foreground:t.muted)
      .cursor_pointer().hover(s=>s.bg(t.hover)).on_click((_e,cx)=>fn(cx)).child(label);
  }
  selectTab(tab,cx){this.tab=tab;this.thread="";this.todo="";cx.notify();this.refresh(cx);}
  openTerminal(m){if(!m.address)return;run("pane.focus",{terminal:(this.config.machine&&!m.address.includes("/")?this.config.machine+"/":"")+m.address});}
  message(t,m) {
    const id=safeId(m.id),raw=m.kind==="terminal_output",record=m.kind==="management_record"||m.kind==="decision";
    const related=m.relation?.startsWith("chief-msg:")?m.relation.slice(10):null;
    const badge=m.state?status(m.state):m.kind==="native_reply"?"原生回复":record?"管理记录":raw?"原始输出":m.kind==="native_input"?"原生输入":"";
    let row=v_flex().id("msg-"+id).gap(5).px(10).py(8).rounded(7).border_1().border_color(t.input)
      .bg(m.speaker==="Human"?t.raised:t.surface).min_w(0)
      .child(h_flex().gap(8).items_center().child(div().text_color(t.foreground).font_semibold().child(txt(m.display_name||m.speaker)))
        .child(div().flex_1().min_w(0).truncate().text_size(11).text_color(t.dim).child([m.todo,badge,date(m.created)].filter(Boolean).join(" · "))));
    if(m.target)row=row.child(div().text_size(12).text_color(t.accent).font_medium().child("@"+(m.target_name||m.target)+" · "+m.target+(m.current_target&&m.current_target!==m.target?" → "+m.current_target:"")+(m.runtime_state?" · "+status(m.runtime_state):"")));
    if(raw&&!this.folded.has(id))row=row.child(this.button(t,"raw-"+id,"展开原始终端输出",cx=>{this.folded.add(id);cx.notify();}));
    else row=row.child(TextView.markdown("body-"+id,txt(m.body)).raw_html(false).selectable());
    const actions=[];
    if(m.reply_id||related||m.thread_id){actions.push(this.button(t,"thread-"+id,"查看线程",cx=>{this.thread=m.thread_id||related||m.id.replace(/^action:/,"");this.tab="group";this.todo="";this.refresh(cx);cx.notify();}));}
    if(m.source)actions.push(this.button(t,"source-"+id,this.folded.has("src-"+id)?"隐藏来源":"来源",cx=>{if(this.folded.has("src-"+id))this.folded.delete("src-"+id);else this.folded.add("src-"+id);cx.notify();}));
    if(actions.length)row=row.child(h_flex().gap(6).children(actions));
    if(this.folded.has("src-"+id))row=row.child(div().text_size(11).text_color(t.dim).child([m.source,m.speaker,m.session,m.relation].filter(Boolean).join("\n")));
    return row;
  }
  todoCard(t,x) {
    const id=safeId(x.id);
    let card=v_flex().id("todo-"+id).gap(6).p(10).rounded(8).border_1().border_color(t.input)
      .child(h_flex().items_center().gap(8).child(div().flex_1().min_w(0).font_semibold().child(x.goal))
        .child(div().text_size(11).text_color(t.dim).child(status(x.status)+" / "+status(x.mode))))
      .child(div().text_color(t.muted).text_size(12).child([x.project,x.id,"P"+x.priority,"rev "+x.revision].filter(Boolean).join(" · ")))
      .child(div().text_size(12).child("下一行动："+txt(x.next_action)))
      .child(div().text_color(t.dim).text_size(12).child("验收："+txt(x.acceptance)));
    if(x.spec_ref)card=card.child(div().text_color(t.dim).text_size(11).child("方案："+x.spec_ref));
    if(x.delivery_target)card=card.child(div().text_size(12).text_color(t.muted).child("交付："+x.delivery_target.project+" !"+x.delivery_target.mr));
    if(x.latest_review)card=card.child(div().text_size(12).text_color(t.dim).child("最近评审："+x.latest_review.state+" · "+x.latest_review.head_sha.slice(0,12)+"（合入前重新核验）"));
    for(const w of x.worktrees??[])card=card.child(div().text_size(11).text_color(t.dim).child("Worktree："+w.branch+" · "+w.state));

    if(x.unmet_dependencies?.length)card=card.child(div().text_color(t.blocked).child("依赖："+x.unmet_dependencies.join(", ")));
    if(x.decision)card=card.child(v_flex().gap(6).p(8).rounded(6).bg(t.raised)
      .child(div().font_medium().text_color(t.blocked).child("需要你决定"))
      .child(TextView.markdown("question-"+id,txt(x.decision)).raw_html(false).selectable())
      .child(div().text_size(12).text_color(t.muted).child(txt(x.decision_basis)))
      .child(this.button(t,"answer-"+id,"回答此决策",cx=>{this.answering=x;this.answerInput.set_value("");this.answerInput.focus();cx.notify();})));
    if(this.answering?.id===x.id)card=card.child(h_flex().gap(8).child(Input.new(this.answerInput).flex_1().h(32).bg(t.background).border_1().border_color(t.input))
      .child(this.button(t,"answer-submit-"+id,"提交",cx=>{const answer=this.answerInput.value().trim();if(answer)this.mutate(cx,["answer",x.id,x.decision_id,answer,"--revision",String(x.revision)],()=>{this.answering=null;});})));
    if(x.evidence?.length)card=card.child(this.button(t,"evidence-"+id,this.folded.has(id)?"收起证据":"查看验收证据",cx=>{if(this.folded.has(id))this.folded.delete(id);else this.folded.add(id);cx.notify();}));
    if(this.folded.has(id))card=card.child(div().text_size(12).text_color(t.muted).child(x.evidence.join("\n")));
    let controls=[this.button(t,"todo-chat-"+id,"相关会话",cx=>{this.tab="group";this.todo=x.id;this.thread="";this.refresh(cx);cx.notify();})];
    if(!["completed","cancelled"].includes(x.status))controls.push(this.button(t,"todo-mode-"+id,x.mode==="auto"?"人工接管":"恢复自动",cx=>this.mutate(cx,["update",x.id,"--revision",String(x.revision),"--mode",x.mode==="auto"?"manual":"auto"])));
    return card.child(h_flex().gap(6).children(controls));
  }
  render(cx) {
    const t=theme(),d=this.data??{profile:{},messages:[],todos:[],members:[],memory:[]};
    const unread=d.messages.filter(x=>!this.seen.includes(x.id)).length;
    const pending=d.todos.filter(x=>x.decision&&!["completed","cancelled"].includes(x.status));
    let top=v_flex().gap(8).p(12).bg(t.surface)
      .child(h_flex().items_center().gap(8).child(div().flex_1().text_size(18).font_semibold().child("Chief Time"))
        .child(div().text_size(12).text_color(t.muted).child(status(d.profile.mode)+" · G"+(d.profile.generation??"—")))
        .child(this.button(t,"refresh","刷新",cx=>this.refresh(cx))))
      .child(div().text_size(11).text_color(t.dim).child([this.config.machine||"Local",d.profile.health,date(d.profile.observed_at)].filter(Boolean).join(" · ")))
      .child(h_flex().gap(5).children([["group","Group Chat"+(unread?" "+unread:"")],["todos","Todos "+d.todos.filter(x=>x.status!=="completed").length],["memory","Memory"]].map(([k,n])=>this.button(t,"tab-"+k,n,cx=>this.selectTab(k,cx),this.tab===k))));
    if(this.error)top=top.child(div().text_color(t.blocked).text_size(12).child(this.error));
    if(pending.length&&this.tab==="group")top=top.child(this.button(t,"needs-you","需要你决定 "+pending.length,cx=>this.selectTab("todos",cx)));
    let panel=v_flex().id("content").flex_1().min_h(0).overflow_y_scrollbar().track_scroll(this.scroll).gap(8).p(12);
    if(this.tab==="group"){
      if(this.todo||this.thread)top=top.child(this.button(t,"all-chat","返回全局群聊",cx=>{this.todo="";this.thread="";this.refresh(cx);cx.notify();}));
      else if(d.patrol_count)top=top.child(h_flex().gap(6).items_center()
        .child(div().text_size(11).text_color(t.dim).child(this.includePatrol?"包含 "+d.patrol_count+" 条巡检记录":"已过滤 "+d.patrol_count+" 条无变化巡检"))
        .child(this.button(t,"toggle-patrol",this.includePatrol?"隐藏巡检":"查看巡检",cx=>{this.includePatrol=!this.includePatrol;this.refresh(cx);cx.notify();})));
      panel=panel.children(d.messages.map(m=>this.message(t,m)));
      if(!d.messages.length)panel=panel.child(div().text_color(t.dim).child(this.loading?"正在读取…":"暂无消息。在下方交办研发目标。"));
    }else if(this.tab==="todos"){
      const scan=d.survey;
      panel=panel.child(div().font_semibold().child("研发工作感知"));
      if(d.discovery_watch?.enabled)panel=panel.child(div().text_size(11).text_color(t.dim).child("持续发现："+(d.discovery_watch.project||"全部可访问会话")+" · "+d.discovery_watch.interval+"s"+(d.discovery_watch.error?" · 最近读取失败":"")));

      panel=panel.child(div().text_size(11).text_color(t.dim).child(scan?("只读观察 · "+date(scan.observed_at)+" · "+scan.sessions.length+" 个会话"):"尚无观测。请在 Chief 群聊要求理解当前研发工作。"));
      if(scan?.assessment)for(const [i,x] of scan.assessment.goals.entries()){
        panel=panel.child(v_flex().id("observed-"+i).gap(5).p(10).rounded(7).border_1().border_color(t.input)
          .child(div().font_medium().child(x.goal))
          .child(div().text_size(11).text_color(t.dim).child(x.members.join(", ")+" · "+x.state+" / "+x.confidence+" · 未授予管理权限"))
          .child(div().text_size(12).child("进展："+x.progress))
          .child(div().text_size(12).child("阻塞："+x.blocker))
          .child(div().text_size(12).child("建议："+x.next_action))
          .child(div().text_size(11).text_color(t.dim).child("证据："+x.evidence.join(", "))));
      }
      else if(scan)for(const r of scan.sessions)panel=panel.child(div().text_size(12).child(r.address+" · "+(r.title||"未知目标")+" · "+status(r.status)));
      panel=panel.child(div().font_semibold().child("已委托目标")).children(d.todos.map(x=>this.todoCard(t,x)));
    }
    else panel=panel.children(d.memory.map(m=>v_flex().id("memory-"+safeId(m.id)).gap(5).p(10).border_1().border_color(t.input).rounded(6)
      .child(div().font_medium().child(m.id+" · "+m.kind)).child(div().text_size(12).text_color(t.muted).child(m.scope+" · "+m.source))));
    let composer=v_flex().gap(6).p(12).bg(t.surface)
      .child(h_flex().items_center().gap(6).child(div().flex_1().text_size(11).text_color(t.muted).child("发送至 "+this.recipient+(this.recipient!=="@chief"?" · 对该目标人工接管":"")))
        .child(this.button(t,"read-all","标记已读",cx=>this.markRead(cx))));
    const prefix=this.input.value().match(/^@([^\s]*)$/)?.[1];
    const choices=[{handle:"chief",role:"chief"},...d.members.filter(m=>m.role==="worker")].filter(m=>prefix===undefined||m.handle.toLowerCase().includes(prefix.toLowerCase())||txt(m.address).includes(prefix));
    composer=composer.child(h_flex().gap(5).overflow_x_scrollbar().children(choices.slice(0,20).map(m=>this.button(t,"mention-"+safeId(m.handle),"@"+m.handle+(m.status?" · "+status(m.status):""),cx=>{if(prefix!==undefined)this.input.set_value("");this.choose("@"+m.handle,cx);},this.recipient==="@"+m.handle))));
    composer=composer.child(h_flex().gap(8).child(Input.new(this.input).flex_1().min_w(0).h(36).px(9).rounded(6).border_1().border_color(t.input).bg(t.background).text_color(t.foreground))
      .child(this.button(t,"send",this.sending?"提交中…":"发送",cx=>this.send(cx),true)));
    const roster=v_flex().gap(4).p(8).max_h(150).overflow_y_scrollbar().child(div().text_size(11).text_color(t.dim).child("成员 · "+d.members.length));
    for(const m of d.members)roster.child(h_flex().gap(6).items_center().child(div().flex_1().min_w(0).truncate().text_size(12).child(m.handle+" · "+status(m.status))).child(this.button(t,"open-"+safeId(m.member_id),"Terminal",()=>this.openTerminal(m))));
    return v_flex().id("chief-time").size_full().min_h(0).bg(t.background).text_color(t.foreground)
      .child(top).child(roster).child(panel).when(this.tab==="group",el=>el.child(composer));
  }
}
