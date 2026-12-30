"use strict";
// Capture browser failures through a separate transport to prevent report loops.
const originalFetch=window.fetch.bind(window),telemetrySeen=new Map();
function telemetryPath(value){try{return new URL(value,location.href).pathname.slice(0,250);}catch{return "";}}
function reportClientError(kind,message,source="",stack="",extra={}){
 if(!user)return;
 const payload={kind,message:String(message||"").slice(0,1000),source:telemetryPath(source),
  stack:String(stack||"").slice(0,4000),path:location.pathname,...extra};
 const key=kind+payload.source+payload.message,now=Date.now();
 if(now-(telemetrySeen.get(key)||0)<60000)return;
 if(telemetrySeen.size>200)telemetrySeen.clear();
 telemetrySeen.set(key,now);
 originalFetch("/api/monitoring/client-errors",{method:"POST",headers:{"Content-Type":"application/json"},
  body:JSON.stringify(payload),keepalive:true}).catch(()=>{});
}
window.fetch=async function(resource,options){
 const source=typeof resource==="string"?resource:resource?.url||String(resource),path=telemetryPath(source);
 const relevant=path.startsWith("/api/")&&!path.startsWith("/api/monitoring/client-errors");
 try{
  const response=await originalFetch(resource,options);
  if(relevant&&response.status>=500)reportClientError("request","接口返回服务错误",path,"",{status:response.status});
  return response;
 }catch(error){
  if(relevant&&error.name!=="AbortError")reportClientError("request","接口连接失败",path);
  throw error;
 }
};
window.addEventListener("error",event=>{
 if(event.target!==window){reportClientError("resource","页面资源加载失败",event.target?.src||event.target?.href||"");return;}
 reportClientError("javascript",event.message,event.filename,event.error?.stack,{line:event.lineno||0,column:event.colno||0});
},true);
window.addEventListener("unhandledrejection",event=>reportClientError("unhandledrejection",event.reason?.message||"未处理的异步异常",location.pathname,event.reason?.stack));
const stages=[
 ["需求概况","提取品名、数量与规格，标出待确认项","file"],
 ["背景调查","查找所有符合规格的供应商，记录登记状态","search"],
 ["价格分析","比较存续供应商的报价，计算参考价","chart"],
 ["风险预警","综合背景和报价，逐家评估四项风险","shield"],
 ["采购建议","综合前四步结果，选出推荐和备选供应商","report"]
];
const tail=["两级审批","直属领导审批后转财务，通过后交采购部门","review"];
const labels={running:"运行中",clarify:"待补充",pending:"待审批",approved:"已通过",returned:"已退回",withdrawn:"已撤回",canceled:"已取消",deleted:"已删除",failed:"失败待处理",void:"已作废"};
const colors={running:"blue",clarify:"amber",pending:"blue",approved:"green",returned:"amber",withdrawn:"light",canceled:"light",deleted:"light",failed:"red",void:"light"};
const esc=s=>String(s??"").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const stamp=s=>s?new Date(s).toLocaleString("zh-CN",{hour12:false,timeZone:"Asia/Shanghai"}):"";
const icons={mail:'<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',logout:'<path d="M10 5H5v14h5m4-11 4 4-4 4m-4-4h8"/>',brand:'<path d="M4 7v10l8 4 8-4V7l-8-4-8 4Z"/><path d="m4 7 8 4 8-4M12 11v10m-4-7 2 1"/>',file:'<path d="M7 3h7l5 5v13H5V3h2Zm7 0v6h5M8 13h8m-8 4h5"/>',plus:'<path d="M12 5v14M5 12h14"/>',activity:'<path d="M3 12h4l3-7 4 14 3-7h4"/>',report:'<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 16v-3m4 3V8m4 8v-5"/>',review:'<rect x="5" y="5" width="14" height="16" rx="2"/><path d="M9 5V3h6v2m-6 8 2 2 4-4"/>',layers:'<path d="m12 3 9 5-9 5-9-5 9-5Zm-9 9 9 5 9-5M3 16l9 5 9-5"/>',reset:'<path d="M4 11a8 8 0 1 1 3 7M4 11V5m0 6h6"/>',search:'<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 5 5"/>',chart:'<path d="M4 4v16h16M8 15l4-5 3 2 5-6"/>',shield:'<path d="m12 3 7 3v6c0 4-3 7-7 9-4-2-7-5-7-9V6l7-3Zm0 5v4m0 4h.01"/>',check:'<path d="m5 12 4 4 10-10"/>',clock:'<circle cx="12" cy="12" r="8"/><path d="M12 8v5l3 2"/>',history:'<path d="M3 12a9 9 0 1 1 3 7m-3-7V5m0 7h7m2-5v5l3 2"/>',play:'<path d="m8 5 12 7-12 7V5Z"/>'};
function ic(n){return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+(icons[n]||"")+'</svg>';}
icons.log='<rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 2 2-2 2m4 0h5"/>';
icons.upload='<path d="M12 16V3m-5 5 5-5 5 5M4 15v5a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-5"/>';
icons.chevron='<path d="m9 6 6 6-6 6"/>';
icons.sidebar='<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16m6-12-3 4 3 4"/>';
icons.spinner='<path d="M20 12a8 8 0 1 1-8-8"/>';
icons.alert='<path d="m12 3 10 18H2L12 3Z"/><path d="M12 9v5m0 3h.01"/>';
const pill=(s,c="light")=>'<span class="pill '+c+'"><i></i>'+s+'</span>';
const status=t=>pill(labels[t.state],colors[t.state]);
const btn=(label,action,look="ghost",id="",icon="",off=false)=>'<button type="button" class="btn '+look+'" data-action="'+action+'" data-id="'+id+'" '+(off?"disabled":"")+'>'+(icon?ic(icon):"")+label+'</button>';
const buttonLink=(name,action,id)=>'<button type="button" class="rowbutton" data-action="'+action+'" data-id="'+id+'">'+esc(name)+'</button>';
const title=(name,desc,action="")=>'<div class="page-title"><div><h1>'+name+'</h1><p class="muted">'+desc+'</p></div>'+(action?'<div class="page-title-actions">'+action+'</div>':"")+'</div>';
const notice=(s,c="")=>'<div class="notice '+c+'">'+s+'</div>';
const TABLE_ROW_LIMIT=6;
function table(th,rows,label="",stack=false,columnClasses=[]){
 const limited=rows.length>TABLE_ROW_LIMIT;
 const region=label||limited?' tabindex="0" role="region" aria-label="'+esc(label||"可滚动数据表格")+'"':"";
 const cellClass=i=>columnClasses[i]?' class="'+columnClasses[i]+'"':"";
 const header=th.map((x,i)=>"<th scope=col"+cellClass(i)+">"+x+"</th>").join("");
 const body=rows.map(row=>'<tr>'+row.map((value,i)=>stack
  ? '<td'+cellClass(i)+'><span class="stack-label" aria-hidden="true">'+th[i]+'</span><span>'+value+'</span></td>'
  : '<td'+cellClass(i)+'>'+value+'</td>').join("")+'</tr>').join("");
 return '<div class="table-wrap'+(stack?" stack-table":"")+(limited?" table-limit":"")+'"'+
  (limited?' data-row-limit="'+TABLE_ROW_LIMIT+'"':"")+region+'><table class="data"'+
  (stack?' role="table"':"")+'><thead><tr>'+header+'</tr></thead><tbody>'+body+'</tbody></table></div>'+
  (limited||columnClasses.length?'<p class="table-hint">本表 '+rows.length+' 条记录，可在表格内滚动查看更多。</p>':"");
}
function fitLimitedTables(){
 requestAnimationFrame(()=>{
  document.querySelectorAll(".table-wrap[data-row-limit]").forEach(wrap=>{
   const limit=Number(wrap.dataset.rowLimit)||TABLE_ROW_LIMIT;
   const head=wrap.querySelector("thead");
   const rows=[...wrap.querySelectorAll("tbody > tr")];
   if(rows.length<=limit){wrap.style.removeProperty("max-height");return;}
   const height=(head?.offsetHeight||0)+rows.slice(0,limit).reduce((sum,row)=>sum+row.offsetHeight,0);
   const horizontalBar=wrap.offsetHeight-wrap.clientHeight;
   wrap.style.maxHeight=Math.ceil(height+horizontalBar+1)+"px";
  });
  document.querySelectorAll(".table-wrap + .table-hint").forEach(hint=>{
   const wrap=hint.previousElementSibling,horizontal=wrap.scrollWidth>wrap.clientWidth+1,vertical=wrap.scrollHeight>wrap.clientHeight+1;
   hint.hidden=!horizontal&&!vertical;
   const direction=horizontal?(vertical?"左右及上下":"左右"):"上下";
   hint.textContent="本表 "+wrap.querySelectorAll("tbody > tr").length+" 条记录，可"+direction+"滚动查看更多。";
  });
 });
}

// One shared sliding surface for navigation, categories, filters and report chapters.
// Only the surface moves: labels, hit targets and keyboard focus stay in place.
const slidingHighlights=new Map();
const reducedMotion=window.matchMedia("(prefers-reduced-motion: reduce)");
const motionEase=getComputedStyle(document.documentElement).getPropertyValue("--motion-ease").trim()||"cubic-bezier(0.16, 1, 0.3, 1)";
const uiMotions=new Set(),panelMotions=new WeakMap();
let workspaceMotion=null,closingInline=null;
function playUiMotion(element,frames,duration){
 if(reducedMotion.matches)return null;
 const animation=element.animate(frames,{duration,easing:motionEase});
 uiMotions.add(animation);
 animation.finished.then(()=>uiMotions.delete(animation),()=>uiMotions.delete(animation));
 return animation;
}
function revealWorkspace(){
 workspaceMotion?.cancel();
 workspaceMotion=playUiMotion($("#app"),[{opacity:.72},{opacity:1}],160);
}
function animatePanel(panel,from,to,done){
 panelMotions.get(panel)?.cancel();
 if(reducedMotion.matches){done?.();return null;}
 const style=getComputedStyle(panel),paddingTop=style.paddingTop,paddingBottom=style.paddingBottom;
 panel.style.overflow="hidden";
 const animation=playUiMotion(panel,[
  {height:from+"px",opacity:to? .75:Number(style.opacity),paddingTop:from<1?"0px":paddingTop,paddingBottom:from<1?"0px":paddingBottom},
  {height:to+"px",opacity:to?1:0,paddingTop:to<1?"0px":paddingTop,paddingBottom:to<1?"0px":paddingBottom}
 ],to?180:140);
 panelMotions.set(panel,animation);
 const clean=()=>{if(panelMotions.get(panel)===animation){panel.style.removeProperty("overflow");panelMotions.delete(panel);}};
 animation.finished.then(()=>{clean();done?.();},clean);
 return animation;
}
function cancelInlineClose(){
 if(!closingInline)return;
 const pending=closingInline;closingInline=null;pending.animation.cancel();
 pending.panel.inert=false;
}
function closeInlinePanel(button,done){
 const panel=button.parentElement.querySelector(".log-detail,.monitor-detail");
 if(!panel||reducedMotion.matches){done();return;}
 cancelInlineClose();
 panel.inert=true;button.setAttribute("aria-expanded","false");button.closest(".log-row")?.classList.remove("is-open");
 const pending={panel,button,view,done};closingInline=pending;
 pending.animation=animatePanel(panel,panel.getBoundingClientRect().height,0,()=>{
  if(closingInline!==pending)return;
  closingInline=null;
  if(view===pending.view&&button.isConnected)done();
 });
}
reducedMotion.addEventListener("change",()=>{
 if(!reducedMotion.matches)return;
 const pending=closingInline;cancelInlineClose();
 uiMotions.forEach(animation=>animation.cancel());
 pending?.done();
});
let highlightFrame=0,reportScrollFrame=0;
function mountSlidingHighlight(group,selector,origin){
 const surface=document.createElement("span");
 surface.className="sliding-highlight";
 surface.setAttribute("aria-hidden","true");
 group.prepend(surface);
 group.classList.add("has-sliding-highlight");
 const items=()=>[...group.querySelectorAll(selector)];
 items().forEach(item=>item.classList.add("highlight-target"));
 let target=null,animation=null,destination=null;
 const active=()=>group.querySelector('[aria-current="page"],[aria-current="location"],[aria-pressed="true"]');
 const pointed=()=>items().find(item=>item.matches(":hover"));
 const focused=()=>items().find(item=>item===document.activeElement&&item.matches(":focus-visible"));
 function move(next,immediate=false){
  if(!next){surface.hidden=true;target=null;animation?.cancel();return;}
  const bounds=group.getBoundingClientRect(),rect=next.getBoundingClientRect();
  const left=rect.left-bounds.left-group.clientLeft+group.scrollLeft;
  const top=rect.top-bounds.top-group.clientTop+group.scrollTop;
  const nextRect={left,top,width:rect.width,height:rect.height};
  if(next===target&&destination&&Object.keys(nextRect).every(key=>Math.abs(nextRect[key]-destination[key])<.5)){
   if(immediate)animation?.cancel();
   return;
  }
  const wasVisible=!surface.hidden&&surface.dataset.placed;
  const previous=wasVisible?surface.getBoundingClientRect():null;
  target=next;destination=nextRect;
  if(previous&&Math.abs(previous.left-rect.left)<.5&&Math.abs(previous.top-rect.top)<.5&&
     Math.abs(previous.width-rect.width)<.5&&Math.abs(previous.height-rect.height)<.5)return;
  animation?.cancel();surface.hidden=false;
  Object.assign(surface.style,{left:left+"px",top:top+"px",width:rect.width+"px",height:rect.height+"px"});
  surface.dataset.placed="true";
  if(previous&&!immediate&&!reducedMotion.matches){
   animation=surface.animate([
    {transform:`translate(${previous.left-rect.left}px,${previous.top-rect.top}px) scale(${previous.width/rect.width},${previous.height/rect.height})`},
    {transform:"translate(0,0) scale(1,1)"}
   ],{duration:200,easing:motionEase});
  }
 }
 function restore(immediate=false){move(focused()||pointed()||active(),immediate);}
 const enter=event=>{
  if(event.type==="pointerover"&&event.pointerType==="touch")return;
  const item=event.target.closest(selector);
  if(item&&group.contains(item))move(item);
 };
 const leave=()=>move(focused()||active());
 const blur=()=>queueMicrotask(()=>restore());
 group.addEventListener("pointerover",enter);
 group.addEventListener("pointerleave",leave);
 group.addEventListener("focusin",enter);
 group.addEventListener("focusout",blur);
 const geometry=()=>items().map(item=>[item.offsetLeft,item.offsetTop,item.offsetWidth,item.offsetHeight].join(",")).join(";");
 let layout=geometry();
 const observer=new ResizeObserver(()=>{
  const next=geometry();if(next!==layout){layout=next;restore(true);}
 });
 observer.observe(group);
 items().forEach(item=>observer.observe(item));
 if(origin){Object.assign(surface.style,{left:origin.left+"px",top:origin.top+"px",width:origin.width+"px",height:origin.height+"px"});surface.dataset.placed="true";}
 restore(!origin);
 return {group,restore,snapshot:()=>{
  if(surface.hidden||!surface.dataset.placed)return null;
  const rect=surface.getBoundingClientRect(),bounds=group.getBoundingClientRect();
  return {left:rect.left-bounds.left-group.clientLeft+group.scrollLeft,top:rect.top-bounds.top-group.clientTop+group.scrollTop,width:rect.width,height:rect.height};
 },settle:()=>{animation?.cancel();restore(true);},destroy:()=>{
  animation?.cancel();observer.disconnect();
  group.removeEventListener("pointerover",enter);group.removeEventListener("pointerleave",leave);
  group.removeEventListener("focusin",enter);group.removeEventListener("focusout",blur);
  surface.remove();group.classList.remove("has-sliding-highlight");
 }};
}
function syncSlidingHighlights(origins=new Map()){
 for(const [group,controller] of slidingHighlights){
  if(!group.isConnected){controller.destroy();slidingHighlights.delete(group);}
 }
 const groups=[["#nav",".tab"],[".kb-directory",".kb-directory-link"],
  [".inbox-toggle",".inbox-filter"],[".report-jump","a"]];
 for(const [selector,items] of groups){
  document.querySelectorAll(selector).forEach(group=>{
   if(!slidingHighlights.has(group))slidingHighlights.set(group,mountSlidingHighlight(group,items,origins.get(selector)));
   else slidingHighlights.get(group).restore();
  });
 }
 updateReportChapter();
}
function updateReportChapter(){
 const navigation=document.querySelector(".report-jump");
 if(!navigation)return;
 const sections=[...document.querySelectorAll(".report-section")];
 const threshold=navigation.getBoundingClientRect().bottom+32;
 const section=sections.filter(item=>item.getBoundingClientRect().top<=threshold).at(-1)||sections[0];
 if(!section)return;
 navigation.querySelectorAll("a").forEach(link=>{
  if(link.hash==="#"+section.id)link.setAttribute("aria-current","location");
  else link.removeAttribute("aria-current");
 });
 slidingHighlights.get(navigation)?.restore();
}
function resizeHighlights(){
 cancelAnimationFrame(highlightFrame);
 highlightFrame=requestAnimationFrame(()=>{
  slidingHighlights.forEach(controller=>controller.restore(true));updateReportChapter();
 });
}
reducedMotion.addEventListener("change",()=>slidingHighlights.forEach(controller=>controller.settle()));
window.addEventListener("resize",resizeHighlights);
window.addEventListener("scroll",()=>{
 if(reportScrollFrame)return;
 reportScrollFrame=requestAnimationFrame(()=>{reportScrollFrame=0;updateReportChapter();});
},{passive:true});
document.fonts.ready.then(resizeHighlights);
function flow(t){
 const data=[...stages,tail];
 return '<ol class="steps">'+data.map(([name,desc,ico],i)=>{
  let label="",col="",css="";
  if(t){
   if(i<5){if(i<t.step){label="已完成";col=css="green";css="done";ico="check";}else if(i===t.step&&t.state==="running"){label="运行中";col="blue";css="run";}else if(i===t.step&&t.state==="clarify"){label="待补充";col="amber";css="warn";}else if(i===t.step&&t.state==="failed"){label="失败待处理";col="red";css="warn";}else {label="未开始";col="light";}}
   else if(t.step===5){label=labels[t.state];col=colors[t.state];if(t.state==="approved"){css="done";ico="check";} else if(t.state==="pending")css="run";}
   else{label="未开始";col="light";}
  }
  return '<li class="step"><span class="step-icon '+css+'">'+ic(ico)+'</span><div><h3>'+name+(i<5?' <span class="sr">Agent</span>':'')+'</h3><p>'+desc+'</p></div>'+(label?pill(label,col):"")+'</li>';
 }).join("")+'</ol>';
}
const menu=(name,caption,options,val)=>'<div class="field"><label for="'+name+'">'+caption+'</label><select id="'+name+'" name="'+name+'">'+options.map(([v,l])=>'<option value="'+v+'" '+(v===val?"selected":"")+'>'+l+'</option>').join("")+'</select></div>';




const messageKinds={
 system_alert:["系统异常需要关注","请在系统监控中查看异常证据和处理建议。","shield","red"],
 system_recovered:["系统异常已恢复","请在系统监控中查看恢复记录。","check","green"],
 approval_pending:["采购审批待处理","请打开报告核对并处理当前审批。","review","blue"],
 approval_reminder:["收到采购催审","请查看当前审批待办。","clock","amber"],
 approval_completed:["两级审批已通过","正式报告已锁定，申请已转交采购部门。","check","green"],
 procurement_ready:["采购任务待办理","两级审批已通过，请更新采购进度。","activity","blue"],
 purchase_question:["需求人追问采购进度","请在采购工作台查看并回复。","mail","blue"],
 purchase_reply:["采购部门已回复","可在采购任务中查看回复。","mail","green"],
 purchase_progress:["采购进度已更新","可在采购任务中查看最新进度和说明。","activity","green"],
 purchase_claim:["采购经办人已确定","可在采购进度查看负责人员。","activity","blue"],
 pending:["有新的采购报告待复核","请核对报告的引用证据并在人工复核工作台处理。","review","blue"],
 clarify:["采购需求需要补充","系统已暂停分析，请补充必要信息。","file","amber"],
 approved:["采购报告已通过复核","正式报告已锁定。本次通过不会触发定标或下单。","check","green"],
 returned:["采购报告已退回","请按复核意见修订需求，再提交分析。","report","amber"],
 withdrawn:["采购申请已撤回","当前复核待办已关闭，此报告只能查看，不能继续审批。","history","light"],
 task_canceled:["采购申请已取消","此申请的后续办理已停止。","history","light"],
 task_deleted:["采购申请已删除","此申请的后续办理已停止，历史记录仍可查看。","history","light"],
 rerun:["采购报告正在重新分析","复核人发起了重新分析，旧报告版本将保留。","activity","blue"]
};

const $ = selector => document.querySelector(selector);
const stagesWithIndex = stages.map(([name],index)=>[String(index),name]);
const roles={
 requester:["需求人","需","new"],leader:["直属领导","领","review"],finance:["财务部门","财","review"],
 procurement:["采购部门","采","purchase"],reviewer:["历史复核人","审","review"],
 admin:["管理员","管","kb"],manager:["管理人员","管","report"]
};
const menus={
 requester:[["new","新建需求","plus"],["tasks","我的采购任务","activity"],["report","采购报告","report"],["history","历史版本","history"],["kb","知识库","layers"],["inbox","站内信","mail"]],
 reviewer:[["review","历史复核","review"],["report","采购报告","report"],["history","历史版本","history"],["kb","知识库","layers"],["inbox","站内信","mail"]],
 admin:[["kb","知识库","layers"],["assignment","审批配置","review"],["accounts","组织账号","shield"],["operations","运行记录","activity"],["logs","运行日志","log"],["monitoring","系统监控","shield"],["inbox","站内信","mail"]],
 procurement:[["purchase","采购办理","activity"],["report","采购报告","report"],["kb","知识库","layers"],["inbox","站内信","mail"]],
 manager:[["report","正式报告","report"],["history","历史版本","history"],["kb","知识库","layers"],["inbox","站内信","mail"]]
};
menus.leader=menus.finance=[["review","我的审批","review"],...menus.reviewer.slice(1)];
Object.keys(menus).forEach(role=>{menus[role]=menus[role].filter(([id])=>id!=="inbox");});
const approvalLabels={leader:"直属领导",finance:"财务部门"};
const approvalStates={waiting:["未开始","light"],pending:["待审批","blue"],approved:["已通过","green"],
 returned:["已退回","amber"],withdrawn:["已撤回","light"],canceled:["已取消","light"],void:["已终止","light"],skipped:["未进入","light"]};
const purchaseStates={queued:"待采购",processing:"采购中",ordered:"已下单",received:"已到货",completed:"已完成"};
const sampleText="采购 100 把办公椅，承重 ≥ 120 kg，带可调腰靠，送到上海仓，含税到货预算 3.6 万元。";
const kbTypes={policy:["采购制度","file"],supplier:["供应商资料","search"],price:["历史报价","chart"],risk:["风险规则","shield"]};
const reasons=[["insufficient_evidence","证据不足"],["invalid_scope","需求口径需修订"],["blocking_risk","阻断风险"],["other","其他"]];
let user=null,data={tasks:[],mail:[],kb:[]},view="",selected="",showing=0,reportCache=null,ops=null;
let dashboardRequests=0,appliedDashboardRequest=0;
let draft="",draftCollection="",submissionKey="",submittedDraft="",loginFeedback="",ready=false,busy=false,toastTimer,toastClearTimer,starting=true;
let demoAccounts=[];
let offlineDemo=false;
let demoPasswordRequest=0;
let openedMail="",mailFilter="all",kindFilter="all",statusFilter="all",kbQuery="",kbCollection="",kbPage=0;
const selectedMail=new Set();
const selectedTasks=new Set();
const deletedMail=new Set();
function forgetDeletedMail(ids){
 ids.forEach(id=>{deletedMail.add(id);selectedMail.delete(id);});
 data.mail=data.mail.filter(message=>!deletedMail.has(message.id));
 if(deletedMail.has(openedMail))openedMail='';
 appliedDashboardRequest=++dashboardRequests;
}
let logs=null,logLevel="all",logDomain="all",logQuery="",logTrace="",logOpen="",logError="",logRequest=0;
let monitoring=null,monitorState="active",monitorOpen="",monitorDetail=null,monitorError="",monitorRequest=0,monitorUpdated=0;
const LOG_DOMAINS=[["all","全部事件"],["auth","登录与账号"],["agent","Agent 阶段"],["kb","知识库"],["http","接口"],["other","其他"]];
const LOG_LEVELS=[["all","全部级别"],["DEBUG","DEBUG"],["INFO","INFO"],["WARNING","WARNING"],["ERROR","ERROR"]];
const logLevels={DEBUG:"light",INFO:"blue",WARNING:"amber",ERROR:"red",CRITICAL:"red"};
const clarificationEntries = new Map();
let agentSelection={task:"",run:"",index:null};
const reportTasks=()=>data.tasks.concat(data.archivedTasks||[]);
const current=()=>(view==="report"?reportTasks():data.tasks).find(t=>t.id===selected);
const latest=t=>t?.versions.at(-1);
const canOpen=name=>Boolean(user&&(name==="inbox"||menus[user.role].some(([id])=>id===name)));
const dateISO=()=>new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Shanghai",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
const inputValue=(name,label,value="",attrs="")=>'<div class="field"><label for="'+name+'">'+label+'</label><input id="'+name+'" name="'+name+'" value="'+esc(value)+'" '+attrs+'></div>';
const paragraph = content => '<p class="sub">'+esc(content)+'</p>';
const empty=(name,text,note="")=>'<section class="card empty"><span class="step-icon">'+ic(name)+'</span><h2>'+esc(text)+'</h2>'+(note?paragraph(note):"")+'</section>';
const taskName=t=>t.input.name+(t.input.lines.length>1?"等 "+t.input.lines.length+" 项":"")||"采购需求";
const taskNumber=t=>t.displayId||t.id;
const unread=()=>data.mail.filter(m=>!m.readAt).length;
const selectedVersion=()=>current()?.versions.find(v=>v.n===showing)||latest(current());
const reportPath=(t,n)=>"/api/tasks/"+encodeURIComponent(t)+"/reports/"+n;
const reportPageURL=()=>reportPath(selected,selectedVersion()?.n);
const detail=()=>$("#detail");

function deletionDetails(url,body){
 const parts=url.split('?')[0].split('/').map(decodeURIComponent),id=parts.at(-1);
 if(url.startsWith('/api/knowledge/categories/'))return {title:'删除整个分类？',description:'「'+body.categoryName+'」及其中全部 '+body.documentCount+' 条资料（含已归档资料）将从知识库和新检索中移除。历史报告及引用版本保留。'};
 if(url.startsWith('/api/history/'))return {title:"删除历史版本？",description:parts[3]+" · V"+id+" 将从你的历史版本列表移除。采购报告和审批记录仍会留档。"};
 if(url==='/api/inbox/read'){
  const count=body.mode==='all_read'?data.mail.filter(m=>m.readAt).length:new Set(body.ids).size;
  return {title:body.mode==='all_read'?"删除全部已读消息？":"删除所选已读消息？",description:"将从你的收件箱移除 "+count+" 条已读消息。未读消息和其他账号的消息保留。"};
 }
 if(url.startsWith('/api/inbox/')){
  const message=data.mail.find(m=>m.id===id);
  return {title:"删除站内信？",description:(message?messageKinds[message.type][0]+" · "+message.taskId+"。":"")+"此消息将从你的收件箱移除。"};
 }
 if(url.startsWith('/api/knowledge/uploads/'))return {title:"移除上传文件？",description:"将取消此上传并移除已上传的临时文件。重新上传时需重新选择文件。"};
 if(url.startsWith('/api/knowledge/'))return {title:"删除知识库资料？",description:(data.kb.find(d=>d.id===id)?.title||id)+"。删除后将从知识库列表和新检索中移除，历史报告引用仍可查阅。"};
 if(url==='/api/approval-settings')return {title:"移除审批配置？",description:"将移除"+(body.stage==='leader'?"需求人 "+body.scope+" 的直属领导配置":"财务审批人配置")+"，后续申请可能需要重新配置审批人。"};
 if(url==='/api/routing')return {title:"移除品类规则？",description:"将移除「"+body.category+"」的复核人分配规则。"};
 if(url==='/api/tasks/bulk-delete')return {title:"删除所选采购申请？",
  description:"将从任务列表删除已选的 "+body.ids.length+" 条申请，并停止后续办理。已生成的报告和采购记录会保留。"};
 if(url.includes('/action/delete')){
  const task=data.tasks.find(t=>t.id===parts[3]);
  const name=task?taskNumber(task)+" · "+taskName(task):parts[3];
  return {title:"删除采购申请？",description:"将从任务列表删除「"+name+"」，并停止后续办理。"+
   (task?.versions.length?"已生成的报告和采购记录会保留。":"该申请及分析记录将无法恢复。")};
 }
 return {title:"确认删除？",description:"请确认要删除所选记录。"};
}
async function confirmDeletion(options){
 const modal=$("#delete-confirmation"),checkbox=$("#delete-acknowledged"),submit=$("#delete-submit");
 if(modal.open)throw new Error("请先处理当前删除确认。");
 $("#delete-title").textContent=options.title;
 $("#delete-description").textContent=options.description;
 checkbox.checked=false;submit.disabled=true;modal.returnValue="";
 const accepted=await new Promise(resolve=>{
  const onChange=()=>{submit.disabled=!checkbox.checked;};
  const onSubmit=event=>{event.preventDefault();event.stopPropagation();if(checkbox.checked)modal.close("confirmed");};
  const onCancel=()=>modal.close();
  checkbox.addEventListener("change",onChange);
  $("#delete-confirmation-form").addEventListener("submit",onSubmit);
  $("#delete-cancel").addEventListener("click",onCancel);
  modal.addEventListener("close",()=>{
   checkbox.removeEventListener("change",onChange);
   $("#delete-confirmation-form").removeEventListener("submit",onSubmit);
   $("#delete-cancel").removeEventListener("click",onCancel);
   const confirmed=modal.returnValue==="confirmed"&&checkbox.checked;
   checkbox.checked=false;submit.disabled=true;resolve(confirmed);
  },{once:true});
  modal.showModal();
 });
 if(!accepted){const error=new Error("已取消删除。");error.cancelled=true;throw error;}
}
async function api(url, body, method=body===undefined?"GET":"POST"){
 const removes=method==='DELETE'||url==='/api/tasks/bulk-delete'||/\/api\/tasks\/[^/]+\/action\/delete$/.test(url)||
  (method==='PUT'&&['/api/approval-settings','/api/routing'].includes(url)&&!body?.account);
 if(removes){
  const identity=user;
  await confirmDeletion(deletionDetails(url,body));
  if(user!==identity){const error=new Error("当前登录已变化。");error.cancelled=true;throw error;}
  body={...body,confirmed:true};
 }
 const response=await fetch(url,{method,headers:body===undefined?{}:{"Content-Type":"application/json"},
  body:body===undefined?undefined:JSON.stringify(body)});
 const result=await response.json();
 if(!response.ok){const error=new Error(result.message||"操作失败，请重试。");error.status=response.status;throw error;}
 return result;
}
function flash(message){
 const box=$("#toast");box.textContent=message;box.classList.add("is-visible");clearTimeout(toastTimer);clearTimeout(toastClearTimer);
 toastTimer=setTimeout(()=>{
  box.classList.remove("is-visible");
  toastClearTimer=setTimeout(()=>{box.textContent="";},reducedMotion.matches?0:140);
 },5500);
}
function closeDialog(){if(detail().open)detail().close();}
function dialog(title,content){
 $("#dialog-title").textContent=title;
 $("#dialog-body").innerHTML=content;
 if(!detail().open)detail().showModal();
}
function clearSession(){
 if($("#delete-confirmation").open)$("#delete-confirmation").close();
 selectedMail.clear();deletedMail.clear();selectedTasks.clear();mailFilter="all";
 user=null;data={tasks:[],mail:[],kb:[]};draft=draftCollection=submissionKey=submittedDraft="";view=selected=openedMail=""; showing=0;
 kbCollection=kbQuery="";kindFilter=statusFilter="all";kbPage=0;
 logs=null;logLevel=logDomain="all";logQuery=logTrace=logOpen=logError="";
 monitoring=monitorDetail=null;monitorState="active";monitorOpen=monitorError="";monitorUpdated=0;monitorRequest++;
 clarificationEntries.clear();
 agentSelection={task:"",run:"",index:null};
 reportCache=ops=null;$("#role-picker").open=false;closeDialog();draw();
}
function refreshSelection(){
 const tasks=view==="report"?reportTasks():data.tasks;
 if(current() || !tasks.length){
  if(!current())selected="";
  return;
 }
 if(view!=="tasks")selected=(tasks.find(t=>view==="report"?t.versions.length:t.canReview)||tasks[0]).id;
}
async function refresh({render=true}={}){
 const identity=user;
 if(!identity)return;
 const request=++dashboardRequests;
 const next=await api("/api/workbench");
 if(user!==identity||request<appliedDashboardRequest)return;
 appliedDashboardRequest=request;
 const old=JSON.stringify(data);
 next.mail=next.mail.filter(message=>!deletedMail.has(message.id));
 data=next;
 const taskIds=new Set(data.tasks.map(t=>t.id));
 for(const id of selectedTasks)if(!taskIds.has(id))selectedTasks.delete(id);
 refreshSelection();
 if(render&&old!==JSON.stringify(data))draw();
}
async function openPage(name,id="",n=0){
 if(!canOpen(name))return;
 const previousView=view,previousSelection=selected,previousVersion=showing;
 if(name==="tasks"||id)selected=id;
 else if(name==="report"&&!latest(current()))selected="";
 if(view==="new"&&$("#raw"))draft=$("#raw").value;
 view=name;showing=n;reportCache=null;
 refreshSelection();
 window.scrollTo({top:0,behavior:"instant"});
 draw();
 if(!starting&&(previousView!==view||previousSelection!==selected||previousVersion!==showing))revealWorkspace();
 try{
  if(name==="kb"||name==="new")await refresh();
  if(name==="report"||name==="review")await fetchReport();
  if(name==="operations"){
   ops=await api("/api/operations");if(view==="operations")draw();
  }
  if(name==="logs")await loadLogs();
  if(name==="monitoring")await loadMonitoring();
 }catch(error){handle(error);}
}
async function loadLogs(){
 const request=++logRequest;
 const params=new URLSearchParams({level:logLevel,domain:logDomain,q:logQuery,trace:logTrace,limit:"400"});
 try{
  const result=await api("/api/runtime-logs?"+params.toString());
  if(request!==logRequest||view!=="logs")return;
  logError="";logs=result;
 }catch(error){
  if(request!==logRequest||view!=="logs")return;
  if(error.status===401)throw error;
  logError=error.message;logs=null;
 }
 draw();
}
async function loadMonitoring(render=true){
 const request=++monitorRequest,account=user?.id;
 try{
  const result=await api("/api/monitoring?state="+encodeURIComponent(monitorState));
  let detail=null;
  if(monitorOpen&&view==="monitoring")detail=await api("/api/monitoring/incidents/"+encodeURIComponent(monitorOpen));
  if(request!==monitorRequest||user?.id!==account)return;
  monitoring=result;monitorDetail=detail;monitorError="";monitorUpdated=Date.now();
 }catch(error){
  if(request!==monitorRequest||user?.id!==account)return;
  if(error.status===401)throw error;
  monitorError=error.message;
 }
 if(render&&view==="monitoring")draw();
 else {
  const item=document.querySelector('#nav [data-id="monitoring"]');
  if(item){item.querySelector("em")?.remove();const count=monitoring?.counts.open||0;if(count){const badge=document.createElement("em");badge.textContent=count;item.append(badge);}}
 }
}
async function fetchReport(){
 if(!current()||!selectedVersion())return;
 const url=reportPageURL(), id=user?.id;
 const report=await api(url);
 if(user?.id===id&&["report","review"].includes(view)&&current()&&url===reportPageURL()){
  reportCache=report;draw();
 }
}
function handle(error){
 if(error.cancelled)return;
 if(error.status===401&&user){clearSession();loginFeedback="登录已过期，请重新登录。";draw();}
 else flash(error.message==="Failed to fetch"?"无法连接服务，请稍后重试。":error.message);
}
async function perform(button,action){
 if(busy)return;
 const monitoringFocus=view==="monitoring"&&button&&document.activeElement===button?{action:button.dataset.action,id:button.dataset.id||""}:null;
 busy=true;if(button)button.disabled=true;
 try{await action();}
 catch(error){
  handle(error);
  if(error.status===409&&user){try{await refresh({render:false});if(["report","review"].includes(view))await fetchReport();else draw();}catch{}}
 }
 finally{
  busy=false;if(button?.isConnected)button.disabled=false;
  if(monitoringFocus&&user&&view==="monitoring"&&document.activeElement===document.body){
   const app=$("#app"),id=CSS.escape(monitoringFocus.id),action=CSS.escape(monitoringFocus.action);
   const target=app.querySelector('[data-action="'+action+'"][data-id="'+id+'"]:not(:disabled)')||
    app.querySelector('[data-action="monitor-toggle"][data-id="'+id+'"]')||app.querySelector("#monitor-state")||app.querySelector('[data-action="monitor-refresh"]');
   target?.focus({preventScroll:true});
  }
 }
}
function renderLogin(){
 const demo = demoAccounts.length
  ? menu("demo-account","演示账号",[["","请选择演示账号"],...demoAccounts.map(({id,role})=>[esc(id),esc(roles[role][0]+"（"+id+"）")])],"")
  : "";
 const instruction=offlineDemo?"选择角色，输入终端显示的演示密码。首次体验建议选择「需求人」。":
  demo?"演示账号会自动填入登录信息，也可手动输入组织账号。":"输入组织分配的工作台账号。";
 $("#login-screen").innerHTML='<section class="login-intro"><div class="brand"><span class="logo">'+ic("brand")+
  '</span><div><strong>智能采购</strong><small>PROCUREMENT AI</small></div></div><h1>一段需求，<br>走完整个采购分析流程</h1>'+
  '<p>Agent 生成报告，直属领导和财务审批后交采购部门办理。</p></section>'+
  '<section class="login-card"><h2 id="login-heading">'+(offlineDemo?"登录离线演示":"登录智能采购工作台")+'</h2><p class="sub">'+instruction+'</p>'+
  '<form id="login-form">'+demo+inputValue("account","账号","","autocomplete=username maxlength=64 required")+
  inputValue("password","密码","","type=password autocomplete=current-password maxlength=128 required")+
  '<p class="error mini" id="login-error" role="alert">'+esc(loginFeedback)+'</p><button type="submit" class="btn primary login-submit">进入工作台</button></form></section>';
}
async function fillDemoPassword(value){
 const request=++demoPasswordRequest;
 const account=$("#account"),password=$("#password"),feedback=$("#login-error");
 feedback.textContent="";
 if(password.dataset.demoAccount||value)password.value="";
 delete password.dataset.demoAccount;
 if(!value)return;
 account.value=value;
 if(offlineDemo)return;
 try{
  const result=await api("/api/demo-accounts/password",{account:value});
  if(request===demoPasswordRequest&&account.isConnected&&account.value===value){
   password.value=result.password;
   password.dataset.demoAccount=value;
  }
 }catch{
  if(request===demoPasswordRequest&&feedback.isConnected)feedback.textContent="演示密码不可用，请手动输入。";
 }
}
let sidebarHidden=false;
let sidebarMotionTimer=0,sidebarMotionViewport=0;
try{sidebarHidden=localStorage.getItem("procurement.sidebar.hidden")==="true";}catch{}
function syncSidebar(){
 const shell=$("#workbench"),sidebar=$("#sidebar"),toggle=$("#sidebar-toggle");
 shell.classList.toggle("sidebar-hidden",sidebarHidden);
 sidebar.hidden=sidebarHidden&&!shell.classList.contains("sidebar-transitioning");
 sidebar.inert=sidebarHidden;
 sidebar.setAttribute("aria-hidden",String(sidebarHidden));
 toggle.setAttribute("aria-expanded",String(!sidebarHidden));
 const label=sidebarHidden?"展开左侧导航栏":"隐藏左侧导航栏";
 toggle.setAttribute("aria-label",label);toggle.title=label;
 $("#breadcrumb-home").setAttribute("aria-expanded",String(!sidebarHidden));
}
function settleSidebarMotion(){
 clearTimeout(sidebarMotionTimer);sidebarMotionTimer=0;sidebarMotionViewport=0;
 $("#workbench").classList.remove("sidebar-transitioning");
 $("#sidebar").hidden=sidebarHidden;
 resizeHighlights();fitLimitedTables();
}
function setSidebarHidden(hidden){
 if(hidden===sidebarHidden)return;
 const shell=$("#workbench"),sidebar=$("#sidebar");
 const animate=Boolean(user)&&!shell.hidden&&!reducedMotion.matches&&window.matchMedia("(min-width: 761px)").matches;
 clearTimeout(sidebarMotionTimer);sidebarMotionTimer=0;
 if(animate&&!shell.classList.contains("sidebar-transitioning")){
  shell.classList.add("sidebar-transitioning");sidebar.hidden=false;
  // Establish the closed geometry before revealing; reversals retain their live position.
  void shell.offsetWidth;
 }else if(!animate)shell.classList.remove("sidebar-transitioning");
 if(hidden&&sidebar.contains(document.activeElement))$("#sidebar-toggle").focus({preventScroll:true});
 sidebarHidden=hidden;
 try{localStorage.setItem("procurement.sidebar.hidden",String(sidebarHidden));}catch{}
 syncSidebar();resizeHighlights();fitLimitedTables();
 if(animate){sidebarMotionViewport=window.innerWidth;sidebarMotionTimer=setTimeout(settleSidebarMotion,420);}
}
$("#workbench").addEventListener("transitionend",event=>{
 if(event.target!==event.currentTarget||event.propertyName!=="grid-template-columns")return;
 const width=parseFloat(getComputedStyle(event.currentTarget).gridTemplateColumns);
 const target=sidebarHidden?0:$("#sidebar").offsetWidth;
 if(Math.abs(width-target)<1)settleSidebarMotion();
});
window.addEventListener("resize",()=>{if(sidebarMotionTimer&&window.innerWidth!==sidebarMotionViewport)settleSidebarMotion();});
reducedMotion.addEventListener("change",()=>{if(reducedMotion.matches)settleSidebarMotion();});
function syncBreadcrumbs(){
 $("#crumb").textContent=view==="inbox"?"站内信":menus[user.role].find(([id])=>id===view)[1];
}
function draw(){
 syncSidebar();
 $("#login-screen").hidden=Boolean(user);
 $("#workbench").hidden=!user;
 if(!user){
  slidingHighlights.forEach(controller=>controller.destroy());slidingHighlights.clear();
  if(!starting)renderLogin();return;
 }
 if(!canOpen(view))view=roles[user.role][2];
 // Keep navigation nodes mounted so the highlight and keyboard focus survive a page change.
 const navigation=$("#nav"),menuKey=JSON.stringify(menus[user.role]);
 if(navigation.dataset.menu!==menuKey){
  navigation.innerHTML=menus[user.role].map(([id,label,icon])=>
   '<button type="button" class="tab" data-action="nav" data-id="'+id+'">'+ic(icon)+'<span>'+label+'</span></button>').join("");
  navigation.dataset.menu=menuKey;
 }
 menus[user.role].forEach(([id])=>{
  const count=id==="inbox"?unread():id==="review"?data.tasks.filter(t=>t.canReview).length:
   id==="monitoring"?(monitoring?.counts.open||0):
   id==="assignment"?(data.queue?.length||0)+(data.approvalQueue?.length||0):0;
  const item=navigation.querySelector('[data-id="'+id+'"]');
  if(id===view)item.setAttribute("aria-current","page");else item.removeAttribute("aria-current");
  let badge=item.querySelector("em");
  if(count){if(!badge){badge=document.createElement("em");item.append(badge);}badge.textContent=count;}
  else badge?.remove();
 });
 syncBreadcrumbs();
 const inboxEntry=$("#inbox-entry"),unreadCount=unread();
 inboxEntry.querySelector(".header-mail-icon").innerHTML=ic("mail");
 inboxEntry.querySelector(".unread-dot").hidden=!unreadCount;
 inboxEntry.setAttribute("aria-label",unreadCount?"站内信，"+unreadCount+" 条未读消息":"站内信，无未读消息");
 if(view==="inbox")inboxEntry.setAttribute("aria-current","page");else inboxEntry.removeAttribute("aria-current");
 const [label,mark]=roles[user.role];
 $("#profile").innerHTML='<span class="avatar" aria-hidden="true">'+mark+'</span><span>'+esc(user.name)+'</span>';
 $("#profile").removeAttribute("aria-label");
 $("#role-options").innerHTML='<div class="profile-info"><strong>'+esc(label)+'</strong><small>'+esc(user.org)+'</small></div>'+
  '<button type="button" class="role-option signout" data-action="logout">'+ic("logout")+'退出登录</button>';
 const app=$("#app"),focusedHighlight=app.dataset.view===view&&document.activeElement?.closest(view==="monitoring"?"#app button, #app select":"#app .highlight-target, #app .agent-node, #app [data-action=agent-follow]");
 const oldPanel=app.dataset.view===view?app.querySelector(".log-detail,.monitor-detail"):null;
 const panelOrigin=oldPanel?{id:oldPanel.parentElement.querySelector("[data-action]")?.dataset.id,height:oldPanel.getBoundingClientRect().height}:null;
 cancelInlineClose();
 const focusKey=focusedHighlight?{action:focusedHighlight.dataset.action,id:focusedHighlight.dataset.id,elementId:focusedHighlight.id,href:focusedHighlight.getAttribute("href")}:null;
 const highlightOrigins=new Map();
 for(const [group,controller] of slidingHighlights){
  for(const selector of [".kb-directory",".inbox-toggle",".report-jump"]){
   if(group.matches(selector))highlightOrigins.set(selector,controller.snapshot());
  }
 }
 $("#app").innerHTML=({new:newPage,tasks:taskPage,report:reportPage,history:historyPage,review:reviewPage,kb:knowledgePage,
   inbox:inboxPage,assignment:assignmentPage,accounts:accountsPage,operations:operationsPage,logs:logsPage,monitoring:monitoringPage,purchase:purchasePage})[view]();
 app.dataset.view=view;
 if(view==="inbox")syncMailSelection();
 if(view==="tasks")syncTaskSelection();
 if(focusKey){
  const selector=focusKey.elementId?'#'+CSS.escape(focusKey.elementId):focusKey.action?'[data-action="'+CSS.escape(focusKey.action)+'"][data-id="'+CSS.escape(focusKey.id)+'"]':
   'a[href="'+CSS.escape(focusKey.href)+'"]';
  const fallback=view==="monitoring"?(app.querySelector('[data-action="monitor-toggle"][data-id="'+CSS.escape(focusKey.id||"")+'"]')||app.querySelector("#monitor-state")||app.querySelector('[data-action="monitor-refresh"]')):null;
  (app.querySelector(selector)||fallback)?.focus({preventScroll:true});
 }
 fitLimitedTables();
 syncSlidingHighlights(highlightOrigins);
 const panel=app.querySelector(".log-detail,.monitor-detail");
 if(panel&&!starting){
  const id=panel.parentElement.querySelector("[data-action]")?.dataset.id,height=panel.getBoundingClientRect().height;
  const from=panelOrigin?.id===id?panelOrigin.height:0;
  if(Math.abs(from-height)>1)animatePanel(panel,from,height);
 }
 if(view==="tasks"&&current()?.clarificationRevision&&$("[data-spec-reference]"))loadSpecificationReferences(current());
}
function newPage(){
 const categories=(data.knowledgeCategories||[]).map(category=>[category.id,esc(kbCategoryLabel(category))]);
 return '<div class="hero"><div><h1>一段需求，开始采购分析</h1><p>报告生成后依次交直属领导和财务审批。</p></div></div>'+
  '<div class="grid"><section class="card pad"><h2>描述你的采购需求</h2>'+
  '<form id="request"><div class="request-category">'+menu("request-collection","需求分类",[["","全部分类"],...categories],draftCollection)+'</div>'+
  '<div class="field"><label class="sr" for="raw">采购需求</label><textarea class="composer" id="raw" name="raw" maxlength="1500" aria-describedby="compose-hint" required placeholder="'+(offlineDemo?"点击下方「填入示例」，试算 100 把办公椅的采购预算。":"例如：我需要购买多少台打印机")+'">'+esc(draft)+'</textarea></div>'+
   '<div class="compose-actions"><div class="actions"><button class="btn primary" type="submit">'+ic("play")+'提交分析</button>'+
  btn("填入示例","sample","ghost","","file")+'</div><span class="mini muted" id="compose-hint">'+(offlineDemo?"仅模拟办公椅采购，请使用虚构数据。":"可以先填写品名。缺少关键规格时，系统会先请你补充。")+'</span></div></form></section>'+
  '<aside class="card pad"><div class="section-head"><h2>分析、审批与采购</h2></div>'+flow()+
  '<div class="flow-note">两级审批均通过后，采购部门接手办理并更新进度。</div></aside></div>';
}
function deleteTaskButton(t,style="danger"){
 return btn('删除申请<span class="sr"> '+esc(taskNumber(t))+'</span>',"delete-task",style,esc(t.id));
}
function syncTaskSelection(){
 const all=$("#task-select-all"),remove=$("#task-delete-selected");
 if(!all||!remove)return;
 const count=selectedTasks.size;
 all.checked=count===data.tasks.length;
 all.indeterminate=count>0&&!all.checked;
 remove.disabled=count===0;
 remove.textContent=count?`删除所选（${count}）`:"删除所选";
 for(const checkbox of document.querySelectorAll("[data-task-select]"))checkbox.checked=selectedTasks.has(checkbox.dataset.taskSelect);
}
function taskLinks(action){
 const ownList=action==="select-task";
 const columns=ownList?['<span class="sr">选择</span>',"采购任务","状态","操作"]:["采购任务","状态"];
 return table(columns,data.tasks.map(t=>{
  const row=[buttonLink(taskNumber(t)+" · "+taskName(t),action,t.id),["canceled","deleted"].includes(t.state)?status(t):t.stage?pill("待"+approvalLabels[t.stage]+"审批","blue"):
   t.purchase?pill(purchaseStates[t.purchase.status],t.purchase.status==="completed"?"green":"light"):status(t)];
  if(ownList){
   row.unshift('<label class="check task-row-select"><input type="checkbox" data-task-select="'+esc(t.id)+'"><span class="sr">选择任务 '+esc(taskNumber(t))+'</span></label>');
   row.push(deleteTaskButton(t));
  }
  return row;
 }));
}
function approvalRemaining(deadline){
 const remaining=Math.ceil(deadline-Date.now()/1000);
 if(remaining<=0)return "已超时";
 return [Math.floor(remaining/3600),Math.floor(remaining/60)%60,remaining%60].map(n=>String(n).padStart(2,"0")).join(":");
}
function approvalSteps(t,canRemind=false){
 if(!t.approvalSteps?.length)return "";
 const rows=t.approvalSteps.map(s=>{
  const [state,color]=s.automatic?["自动通过","green"]:approvalStates[s.state];
  const handler=s.automatic?"系统自动审批":s.assignee||(s.state==="pending"?"待分配审批人":"—");
  return [approvalLabels[s.stage],pill(state,color),esc(handler),esc(stamp(s.decided_at)||"—"),esc(s.note||"—")];
 });
 const pending=t.approvalSteps.find(s=>s.state==="pending");
 const countdown=pending?.deadline_at?'<div class="approval-deadline"><div><span>'+approvalLabels[pending.stage]+
  '审批剩余</span><strong role="timer" data-approval-deadline="'+esc(pending.deadline_at)+'">'+approvalRemaining(pending.deadline_at)+'</strong></div><small>'+
  esc(latest(t)?.blocking?"存在审批阻断项，处理后方可通过。":"48 小时内未处理，当前阶段自动通过。")+'</small></div>':"";
 return '<section class="card pad approval-steps"><div class="section-head"><h2>审批进度</h2>'+
  (canRemind&&pending?.assignee?btn(t.canRemind?"催审":"已催审","remind","ghost",t.id,"clock",!t.canRemind):"")+
  '</div>'+countdown+table(["阶段","状态","处理人","时间","意见"],rows,"审批进度")+'</section>';
}
function purchaseDetails(t,staff=false){
 const purchase=t.purchase;
 if(!purchase)return "";
 const events=purchase.events;
 const questions=events.filter(e=>e.kind==="question"&&!events.some(r=>r.kind==="reply"&&r.subject===e.seq));
 const names={question:"进度追问",reply:"采购回复",progress:"进度更新",claim:"任务认领"};
 const entries=events.length?table(["事项","处理人","时间","说明"],[...events].reverse().map(e=>[
  esc(names[e.kind]+(e.status?' · '+purchaseStates[e.status]:"")),esc(e.name),esc(stamp(e.at)),esc(e.note)
 ]),"采购办理记录",true):
  paragraph("采购部门接手后，更新记录会显示在这里。");
 const note=(id,label)=>'<div class="field"><label for="'+id+'">'+label+'</label><textarea id="'+id+'" name="note" maxlength="800" required></textarea></div>';
 const owned=purchase.assignee===user.id;
 const next={queued:"processing",processing:"ordered",ordered:"received",received:"completed"}[purchase.status];
 let controls="";
 if(t.state==="approved"&&staff&&purchase.status!=="completed"){
  if(!purchase.assignee||!purchase.assignee_active)controls=btn("认领采购任务","purchase-claim","primary",t.id);
  else if(owned&&next)controls='<form id="purchase-progress" class="purchase-form">'+
   '<input type="hidden" name="purchase-status" value="'+next+'">'+purchaseOrderFields(t,next)+note("progress-note","进度说明")+
   '<button type="submit" class="btn primary">'+esc({processing:"开始采购",ordered:"确认下单",received:"登记到货",completed:"完成验收"}[next])+'</button></form>';
 }else if(t.state==="approved"&&!staff)controls='<form id="purchase-question" class="purchase-form">'+note("question-note","向采购部门追问进度")+'<button type="submit" class="btn primary">发送追问</button></form>';
 const order=purchase.order||{};
 const orderInfo=order.number?'<dl class="extracted"><div><dt>采购订单</dt><dd>'+esc(order.number)+'</dd></div><div><dt>最终供应商</dt><dd>'+esc(order.supplier_name)+
  '</dd></div><div><dt>含税到货成交总额</dt><dd>¥'+esc(Number(order.total).toLocaleString("zh-CN",{minimumFractionDigits:2}))+
  '</dd></div><div><dt>预计到货</dt><dd>'+esc(order.expected_on)+'</dd></div><div><dt>合同或正式报价编号</dt><dd>'+esc(order.contract_reference)+
  '</dd></div><div><dt>选择理由</dt><dd>'+esc(order.selection_reason)+'</dd></div><div><dt>到货记录</dt><dd>'+esc([order.received_on,order.receipt_note].filter(Boolean).join(" · ")||"待登记")+
  '</dd></div><div><dt>验收记录</dt><dd>'+esc([order.accepted_on,order.accepted_by,order.acceptance].filter(Boolean).join(" · ")||"待验收")+'</dd></div></dl>':"";
 const reply=t.state==="approved"&&staff&&owned&&questions.length?'<form id="purchase-reply" class="purchase-form">'+
  menu("purchase-subject","待回复问题",questions.map(q=>[String(q.seq),esc(q.note.slice(0,65))]),String(questions[0].seq))+
  note("reply-note","回复内容")+'<button type="submit" class="btn primary">发送回复</button></form>':"";
 return '<section class="card pad" id="purchase-progress-section"><div class="section-head"><h2>采购进度</h2>'+
  pill(purchaseStates[purchase.status],purchase.status==="completed"?"green":"blue")+'</div>'+paragraph("采购经办人 · "+(purchase.assignee_name||"待认领"))+orderInfo+entries+controls+reply+'</section>';
}
function purchaseOrderFields(t,next){
 if(next==="ordered"){
  const options=t.purchase.supplier_options||[];
  return '<h3>采购订单</h3>'+menu("order-supplier","最终供应商",[["","请选择入围供应商"],...options.map(c=>[esc(c.id),esc(c.name)])],"")+(!options.length?notice("当前报告没有可下单的供应商，请补齐资料并提交新的采购分析。","warn"):"")+
   '<div class="fields">'+inputValue("order-number","采购订单号","","maxlength=100 required")+inputValue("order-contract","合同或正式报价编号","","maxlength=240 required")+
   inputValue("order-expected","预计到货日期","","type=date required")+inputValue("order-reason","供应商选择理由","","maxlength=800 required")+'</div>'+t.input.lines.map(line=>
    '<div class="field">'+inputValue("order-price-"+line.id,esc(line.name+" · "+line.quantity+line.unit+" · 人民币含税到货单价"),"","type=number min=0.01 max=1000000000 step=0.01 required")+'</div>').join("");
 }
 const missingOrder=next!=="processing"&&!t.purchase.order?.number;
 const legacy=missingOrder?purchaseOrderFields(t,"ordered")+inputValue("order-original-date","原下单日期","","type=date required"):"";
 const receipt='<div class="fields">'+inputValue("received-on","实际到货日期",dateISO(),"type=date required")+inputValue("receipt-note","到货数量及外观核对","","maxlength=800 required")+'</div>';
 if(next==="received")return legacy+receipt;
 if(next==="completed")return legacy+(missingOrder?receipt:"")+'<div class="fields">'+inputValue("accepted-on","验收日期",dateISO(),"type=date required")+inputValue("acceptance","功能与服务验收结果","","maxlength=800 required")+'</div>';
 return "";
}
function purchasePage(){
 const t=current();
 const head=title("采购办理","跟进审批中的申请，办理已通过的任务并回复需求人。");
 if(!t)return head+empty("activity","暂无采购任务","申请进入审批后会出现在这里。");
 const summary='<section class="card pad"><div class="section-head"><div><div class="task-meta">'+esc(t.id)+'</div><h2>'+
  esc(taskName(t))+'</h2></div>'+status(t)+'</div>'+
  (t.versions.length?btn("查看采购报告","open-report","ghost",t.id,"report"):paragraph("两级审批通过后可查看正式报告。"))+'</section>';
 return head+'<div class="grid"><div>'+summary+approvalSteps(t)+purchaseDetails(t,true)+'</div>'+
  '<aside class="card pad"><h2>采购任务</h2>'+taskLinks("open-purchase")+'</aside></div>';
}
function clarificationEntry(task){
 const key=task.id+":"+task.clarificationRevision;
 if(!clarificationEntries.has(key)){
  const lines=task.input.lines.filter(line=>line.name);
  const steps=[
   {kind:"spec",label:"明细 1 · 采购规格",shortLabel:"1 规格",lines:lines.filter(line=>!line.spec)},
   {kind:"quantity",label:"明细 2 · 采购数量",shortLabel:"2 数量",lines:lines.filter(line=>!line.spec||!line.quantity||!line.unit)},
   {kind:"delivery",label:"明细 3 · 交付时间",shortLabel:"3 交付时间",lines:lines.filter(line=>!line.spec||!line.delivery)},
  ].filter(step=>step.lines.length);
  const missing=task.input.missing.filter(item=>!lines.some(line=>["关键规格","有效数量与单位"].some(field=>
   item===`明细 ${line.id}（${line.name}）：${field}`)));
  if(missing.length||!steps.length)steps.push({kind:"note",label:"其他待确认项",missing});
  steps.push({kind:"budget",label:"明细 4 · 采购预算",shortLabel:"4 预算"});
  const originalBudget=(task.input.budget?.quote||"").replace(/^总预算[：:]\s*/,"").replace(/\s*\r?\n\s*/g,"，").trim();
  const values=new Map([["budget",originalBudget]]);
  for(const {kind,lines:items=[]} of steps){
   for(const line of items){
    if(kind==="quantity"){
     values.set(`quantity-${line.id}`,line.quantity??"");
     values.set(`unit-${line.id}`,line.unit||"");
    }
    if(kind==="delivery")values.set(`delivery-${line.id}`,line.delivery||"");
   }
  }
  clarificationEntries.set(key,{step:0,steps,values,originalBudget});
 }
 return clarificationEntries.get(key);
}
function specificationReferences(entry,line){
 const result=entry.reference,first=line===entry.steps[entry.step].lines[0];
 if(!result){
  if(!first)return "";
  return '<p class="sub" role="status">'+(entry.referenceError?"暂时无法生成规格参考，可以继续手动填写。":"正在根据需求和知识库生成规格参考…")+'</p>'+
   (entry.referenceError?btn("重试生成","retry-spec-reference"):"");
 }
 const questions=first&&result.questions.length?'<ul class="clarification-questions">'+
  result.questions.map(question=>'<li>'+esc(question)+'</li>').join("")+'</ul>':"";
 const rows=result.options.map((option,i)=>String(option.line)!==String(line.id)?"":
  '<li><div><strong>'+esc(option.title)+'</strong><p>'+esc(option.spec)+'</p><small class="muted">参考来源：'+
  esc(option.source)+'</small></div>'+btn("选择此规格","use-spec-reference","ghost",String(i))+'</li>').join("");
 const unavailable=result.model_status==="unavailable"||result.source_status==="unavailable";
 const note=first&&unavailable?"部分规格参考暂不可用，可手动填写。":rows?"":"暂未找到规格参考，请手动填写。";
 return questions+(note?paragraph(note):"")+(rows?'<ul class="clarification-options">'+rows+'</ul>':"")+
  (first&&unavailable?btn("重试生成","retry-spec-reference"):"");
}
function clarificationForm(task,entry){
 const step=entry.steps[entry.step],last=entry.step===entry.steps.length-1;
 const value=name=>entry.values.get(name)??"";
 const progress=entry.steps.length>1?'<ol class="clarification-steps" aria-label="补充步骤">'+entry.steps.map((item,i)=>
  '<li'+(i===entry.step?' aria-current="step"':"")+'>'+esc(item.shortLabel||item.label)+(i<entry.step?'<span class="sr">（已填写）</span>':"")+'</li>').join("")+'</ol>':"";
 const fields=step.kind==="budget"?inputValue("budget","总预算（选填）",value("budget"),
  'maxlength="120" placeholder="填写金额、币种及税运口径"'):
  step.kind==="note"?(step.missing.length?'<ul class="clarification-questions">'+
  step.missing.map(item=>'<li>'+esc(item)+'</li>').join("")+'</ul>':"")+
  '<div class="field"><label for="supplement-text">补充说明</label><textarea id="supplement-text" name="note" maxlength="1500" required>'+esc(value("note"))+'</textarea></div>':
  step.lines.map((line,index)=>{
   const id=esc(line.id),name=step.kind+"-"+id;
   let content;
   if(step.kind==="spec"){
    const question=task.specQuestions?.[index];
    content=(question?'<p class="clarification-question">'+esc(question.replace(/^.*? · /,""))+'</p>':"")+
     '<div class="specification-reference" data-spec-reference="'+id+'">'+specificationReferences(entry,line)+'</div>'+
     '<div class="field"><label for="'+name+'">规格说明</label><textarea id="'+name+'" name="'+name+'" maxlength="400" placeholder="填写所需尺寸、性能、材质或功能" required>'+esc(value(name))+'</textarea></div>';
   }else if(step.kind==="quantity"){
    const unit="unit-"+id;
    content='<div class="fields">'+inputValue(name,"数量",value(name),'type="number" step="any" max="1000000000" required')+
     inputValue(unit,"计量单位",value(unit),'maxlength="30" placeholder="填写计量单位" required')+'</div>';
   }else{
    content=inputValue(name,"交付时间",value(name),'maxlength="400" placeholder="填写到货日期或交付期限" required');
   }
   return '<fieldset class="clarification-line"><legend>'+esc(line.name)+(step.lines.length>1?'（采购项 '+id+'）':"")+'</legend>'+content+'</fieldset>';
  }).join("");
 return progress+'<form id="supplement"><h3 id="clarification-step" tabindex="-1">'+esc(step.label)+'</h3>'+fields+
  '<div class="clarification-actions">'+btn("上一步","clarification-back","ghost","","",!entry.step)+
  '<button type="submit" class="btn ghost">'+(last?"提交补充":"下一步")+'</button>'+
  btn("取消申请","cancel-task","ghost",task.id)+deleteTaskButton(task,"ghost")+'</div></form>';
}
function showClarificationStep(task,entry,step){
 entry.step=step;
 $("#clarification-reference").innerHTML=clarificationForm(task,entry);
 $("#clarification-step").focus();
 if(entry.steps[step].kind==="spec")loadSpecificationReferences(task);
}
function renderSpecificationReferences(entry){
 const step=entry.steps[entry.step];
 if(step.kind!=="spec")return;
 for(const line of step.lines){
  const panel=$('[data-spec-reference="'+CSS.escape(String(line.id))+'"]');
  if(panel)panel.innerHTML=specificationReferences(entry,line);
 }
}
async function loadSpecificationReferences(task,retry=false){
 const entry=clarificationEntry(task);
 if(entry.loadingReference||(!retry&&(entry.reference||entry.referenceError)))return;
 entry.loadingReference=true;
 if(retry){entry.reference=null;entry.referenceError=false;renderSpecificationReferences(entry);}
 try{
  entry.reference=await api("/api/tasks/"+encodeURIComponent(task.id)+"/clarification-reference",{revision:task.clarificationRevision});
 }catch{
  entry.referenceError=true;
 }finally{
  entry.loadingReference=false;
 }
 const active=current();
 if(view==="tasks"&&active?.clarificationRevision&&clarificationEntry(active)===entry)renderSpecificationReferences(entry);
}
function agentStep(t){return Math.max(0,Math.min(5,Number(t.step)||0));}
function agentNode(t,index){
 return (t.nodes||[]).find((node,position)=>(Number.isInteger(node.index)?node.index:position)===index);
}
function agentState(t,index){
 const step=agentStep(t),saved=agentNode(t,index);
 if(index<step)return {key:"done",label:saved?.status==="degraded"?"已完成 · 需复核":"已完成",color:saved?.status==="degraded"?"amber":"green",icon:"check",record:saved,percent:"100%"};
 if(index===step){
  if(t.state==="running")return {key:"running",label:"运行中",color:"blue",icon:"spinner",percent:"进行中"};
  if(t.state==="clarify")return {key:"clarify",label:"待补充",color:"amber",icon:"alert",record:saved,percent:"待补充"};
  if(t.state==="failed")return {key:"failed",label:"执行失败",color:"red",icon:"alert",percent:"已中断"};
  if(t.state==="canceled")return {key:"stopped",label:"已停止",color:"light",icon:"clock",percent:"已停止"};
 }
 return {key:"waiting",label:t.state==="canceled"?"未执行":"等待中",color:"light",icon:stages[index][2],percent:"0%"};
}
function selectedAgent(t){
 if(agentSelection.task!==t.id||agentSelection.run!==(t.runId||""))agentSelection={task:t.id,run:t.runId||"",index:null};
 return agentSelection.index??Math.min(4,agentStep(t));
}
function agentSummary(t){
 const step=agentStep(t);
 if(step===5){
  if(t.state==="failed")return "五个 Agent 已完成，报告送审失败";
  if(t.state==="running")return "五个 Agent 已完成，正在生成报告并送审";
  return "五个 Agent 已完成";
 }
 if(t.state==="canceled")return "分析已停止";
 const name=stages[step][0];
 return name+({running:"中",clarify:"待补充",failed:"执行失败"}[t.state]||"等待中");
}
function agentPipeline(t){
 const selectedIndex=selectedAgent(t),step=agentStep(t),pct=step*20;
 return '<div class="agent-progress-summary"><p><strong>'+esc(agentSummary(t))+'</strong><span>已完成 '+step+' / 5 个 Agent</span></p><div class="agent-overall-number"><span>阶段完成度</span><strong>'+pct+'<small>%</small></strong></div></div>'+
  '<div class="agent-overall-track" role="progressbar" aria-label="分析阶段完成度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="'+pct+'" aria-valuetext="已完成 '+step+' / 5 个 Agent"><span style="width:'+pct+'%"></span></div>'+
  '<div class="agent-pipeline-scroll" role="region" aria-label="五个 Agent 执行流程"><ol class="agent-pipeline">'+stages.map(([name,,stageIcon],index)=>{
   const s=agentState(t,index);
   return '<li class="agent-stage is-'+s.key+'"><button type="button" class="agent-node" data-action="agent-select" data-id="'+index+'" aria-controls="agent-stage-detail" aria-pressed="'+(index===selectedIndex)+'" aria-label="Agent '+(index+1)+' '+name+'，'+s.label+'，查看详情">'+
    '<span class="agent-node-icon">'+ic(s.icon||stageIcon)+'</span><span class="agent-node-number">Agent 0'+(index+1)+'</span><span class="agent-node-name">'+name+'</span><span class="agent-node-status">'+s.label+'</span>'+
    '<span class="agent-node-progress" aria-hidden="true"><span class="agent-mini-track"><span></span></span><span>'+s.percent+'</span></span></button></li>';
  }).join("")+'</ol></div><div class="agent-pipeline-caption"><span>'+ic("activity")+'点击节点查看执行详情</span><span>按已完成阶段计算，运行中不估算百分比</span></div>';
}
function agentDuration(ms){
 if(!Number.isFinite(ms)||ms<0)return "未记录";
 if(ms<1000)return Math.round(ms)+" 毫秒";
 if(ms<60000)return (ms/1000).toFixed(1)+" 秒";
 return Math.floor(ms/60000)+" 分 "+Math.floor(ms%60000/1000)+" 秒";
}
function agentDetail(t){
 const index=selectedAgent(t),[name,description,stageIcon]=stages[index],s=agentState(t,index),record=s.record;
 const failure=s.key==="failed"?t.error:null;
 const explanations={done:"本阶段已完成，结果已交给后续流程。",running:"后台正在执行本阶段，完成后会自动更新。",clarify:"请在下方补充参考中完善需求，再继续分析。",failed:"执行已中断，可在下方重试当前节点。",waiting:t.state==="canceled"?"申请已取消，本阶段不会执行。":index===0?"任务进入执行队列后，自动开始需求分析。":"前序阶段完成后，将自动执行本阶段。",stopped:"申请已取消，本阶段不再继续执行。"};
 const duration=record?.elapsed_ms??failure?.elapsed_ms;
 const warnings=record?.warnings||[];
 const logs=[];
 if(record){
  logs.push([s.key==="clarify"?"等待需求补充":"阶段执行完成",agentDuration(record.elapsed_ms),s.key==="clarify"?"alert":"check"]);
  if(Number.isInteger(record.evidence_count))logs.push(["本阶段引用 "+record.evidence_count+" 条资料","已记录","file"]);
  if(warnings.length)logs.push(["有 "+warnings.length+" 条需复核提示","见阶段详情","alert"]);
 }else if(failure){
  logs.push([failure.message||"节点执行出错",duration==null?"执行中断":agentDuration(duration),"alert"]);
 }else logs.push([explanations[s.key],s.label,s.key==="running"?"activity":"clock"]);
 return '<section class="card pad agent-stage-detail" id="agent-stage-detail" aria-labelledby="agent-detail-title"><div class="agent-detail-heading"><div class="agent-detail-title"><span class="agent-detail-icon">'+ic(stageIcon)+'</span><h2 id="agent-detail-title"><small>Agent 0'+(index+1)+'</small>'+name+'</h2>'+pill(s.label,s.color)+'</div>'+
  (agentSelection.index!==null?btn("跟随当前节点","agent-follow","ghost"):'<span class="agent-follow-note">自动跟随当前节点</span>')+'</div>'+
  '<div class="agent-detail-content"><div><h3>本阶段任务</h3><p class="agent-description">'+description+'</p><p class="agent-stage-message '+(s.key==="failed"?"error":"")+'">'+esc(explanations[s.key])+'</p>'+
  (warnings.length?'<ul class="agent-warnings">'+warnings.map(w=>'<li>'+esc(w)+'</li>').join("")+'</ul>':"")+'</div>'+
  '<div class="agent-stage-result"><h3>阶段记录</h3><dl><dt>执行状态</dt><dd>'+esc(s.label)+'</dd><dt>阶段耗时</dt><dd>'+esc(duration==null?(s.key==="running"?"执行完成后记录":"—"):agentDuration(duration))+'</dd><dt>执行次数</dt><dd>'+esc(record?.attempts??failure?.attempts??"—")+'</dd></dl></div></div>'+
  '<div class="agent-activity"><h3>执行记录</h3><ul>'+logs.map(([text,note,icon])=>'<li><span class="agent-record-icon">'+ic(icon)+'</span><span>'+esc(text)+'</span><small>'+esc(note)+'</small></li>').join("")+'</ul></div></section>';
}
function selectAgent(t,index){
 selectedAgent(t);agentSelection.index=index;
 const chosen=selectedAgent(t),followFocused=document.activeElement?.dataset.action==="agent-follow";
 document.querySelectorAll('.agent-node').forEach(node=>node.setAttribute("aria-pressed",String(Number(node.dataset.id)===chosen)));
 const panel=$("#agent-stage-detail");if(panel)panel.outerHTML=agentDetail(t);
 if(followFocused)$(".agent-node[data-id=\""+chosen+"\"]")?.focus({preventScroll:true});
}
function agentHandoff(t){
 const step=agentStep(t),done=step===5;
 const label=t.state==="failed"&&done?"送审失败":t.state==="running"&&done?"报告生成与送审中":t.state==="pending"?"待人工审批":t.state==="approved"?"审批已通过":labels[t.state]&&["canceled","withdrawn","returned"].includes(t.state)?labels[t.state]:"等待分析完成";
 return '<section class="card agent-handoff" aria-labelledby="agent-handoff-title"><span class="agent-handoff-icon">'+ic("review")+'</span><div><h2 id="agent-handoff-title">后续办理</h2><p>生成采购报告后，进入两级审批与采购办理。</p></div><div class="agent-handoff-stages"><span>两级审批</span>'+ic("chevron")+'<span>采购办理</span>'+pill(label,t.state==="failed"?"red":t.state==="approved"?"green":done?"blue":"light")+'</div></section>';
}
function taskPage(){
 const t=current();
 if(!t){
  const list=title("我的采购任务","选择任务查看执行进度。",btn("新建需求","nav","primary","new","plus"));
  return list+(data.tasks.length?'<section class="card pad request-task-list"><div class="task-list-actions">'+
   '<label class="check"><input type="checkbox" id="task-select-all"><span>全选任务</span></label>'+
   '<button type="button" class="btn danger" id="task-delete-selected" data-action="task-delete-selected" disabled>删除所选</button></div>'+
   taskLinks("select-task")+'</section>':
   empty("activity","暂无采购任务","提交采购需求后，可在这里查看分析进度。"));
 }
 const head=title("执行进度","跟踪分析结果与下一步。",btn("返回任务列表","nav","ghost","tasks"));
 const v=latest(t);
 let next="",mainAction="";
 if(t.state==="clarify"){
  next='<div id="clarification-reference">'+clarificationForm(t,clarificationEntry(t))+'</div>';
 }else if(t.state==="failed"){
  next=notice(esc(t.error?.message||"分析暂停，请重试。"),"block");
  mainAction=btn(agentStep(t)===5?"重试报告送审":"重试当前节点","retry","primary",t.id,"reset");
 }else if(["pending","approved"].includes(t.state)){
  next=paragraph(t.state==="pending"?(t.input.missing.length?"报告已生成，待确认项见需求概况。":"报告已生成，请查看当前审批阶段。"):
   "审批已通过，可查看进度或向采购部门追问。");
  mainAction=btn("查看采购报告","open-report","primary",t.id,"report");
 }else if(["returned","withdrawn"].includes(t.state)){
  next=notice(esc(v?.reason||"请修订申请后重新提交。"),"warn")+
   '<form id="resubmit"><div class="field"><label for="revised">修订后的采购需求</label><textarea id="revised" name="raw" maxlength="12000" required>'+esc(t.input.raw)+
   '</textarea></div></form>';
  mainAction='<button type="submit" form="resubmit" class="btn primary">提交修订并重新送审</button>';
 }else if(t.state==="running"){
  next=paragraph("系统正在自动运行。可离开本页，稍后查看结果。");
 }else{
  next=paragraph("任务已取消。");
  if(v)mainAction=btn("查看采购报告","open-report","ghost",t.id,"report");
 }
 if(t.state!=="clarify"){
  const taskAction=t.state==="pending"?btn("撤回申请","withdraw-task","ghost",t.id):
   t.state==="running"?btn("取消申请","cancel-task","ghost",t.id):"";
  next+='<div class="actions task-action-buttons">'+mainAction+taskAction+deleteTaskButton(t)+'</div>';
 }
 const number=taskNumber(t);
 const meta=number===t.id?number:number+" · 系统编号 "+t.id;
 const approval=approvalSteps(t,true);
 return head+'<div class="task-execution"><section class="card pad agent-pipeline-panel"><div class="section-head"><div><div class="task-meta">'+esc(meta)+'</div><h2>'+
  esc(taskName(t))+'</h2>'+(t.input.category?'<p class="mini muted">需求分类 · '+esc(t.input.category.name)+'</p>':"")+
  '</div>'+status(t)+'</div>'+agentPipeline(t)+'</section>'+agentDetail(t)+agentHandoff(t)+
  '<div class="task-details'+(approval?' has-approval':'')+'"><section class="card pad task-action"><h2>'+(t.state==="clarify"?"补充参考":"下一步")+'</h2>'+next+'</section>'+approval+purchaseDetails(t)+'</div></div>';
}

function reportTable(section){
 if(!section.rows.length)return "";
 const rows=section.rows.map(row=>row.map((value,i)=>{
  if(section.heading==="采购建议"&&["供应商分组","检索分组"].includes(section.columns[i])&&["推荐","备选"].includes(value))
   return pill(value+"供应商",value==="推荐"?"blue":"light");
  if(section.columns[i]==="复核优先级")
   return pill(esc(value),({重点复核:"red",关注:"amber",待核实:"light",常规:"green"})[value]||"light");
  return esc(value);
 }));
 const prose=new Set(["关键规格","规格","公司背景","财务状况","付款条件","风险指标","跟进事项","下一步","建议","处置","依据及缺失处理","待补充及核验事项","售后与安装","耗材成本","归一单价或排除原因","条件检查","供货记录","履约／市场","证据","规则"]);
 const names=new Set(["供应商","候选","来源主体","主体标识","样本编号"]);
 const columnClasses=section.columns.map(name=>prose.has(name)?"col-prose":names.has(name)?"col-name":"");
 return table(section.columns.map(esc),rows,section.heading+"表格",section.heading!=="需求概况",columnClasses);
}

function reportPage(){
 const t=current(),v=selectedVersion();
 const head=title("采购报告",v?t.id+" · V"+v.n+" · "+stamp(v.when):"浏览采购分析与报告版本。",
  v?'<a class="btn primary" href="'+reportPageURL()+'/word'+(v.state==="approved"?"?formal=true":"")+'">'+ic("report")+
  (v.state==="approved"?"导出正式 Word":"导出草稿 Word")+'</a>':"");
 if(!v)return head+empty("report","暂无采购报告","完成自动分析后会生成报告。");
 const report=reportCache?.task===t.id&&reportCache.n===v.n?reportCache:null;
 if(!report)return head+notice("正在加载报告内容。")+btn("重新加载","reload-report");
 const links=report.sections.map((s,i)=>'<a href="#section-'+i+'">'+esc(s.heading)+'</a>').join("");
 const sections=report.sections.map((s,i)=>'<section class="card pad report-section" id="section-'+i+'"><h2>'+esc(s.heading)+'</h2>'+
  s.text.map(x=>'<p class="report-line">'+esc(x)+'</p>').join("")+reportTable(s)+
  (s.scoring?'<div class="supplier-scoring"><h3 class="report-subheading">'+esc(s.scoring.heading)+'</h3>'+s.scoring.text.map(x=>'<p class="report-line">'+esc(x)+'</p>').join("")+reportTable(s.scoring)+'</div>':"")+
  [s.score_details,s.score_candidates].filter(x=>x?.rows.length).map(x=>'<details class="cases score-disclosure"><summary>'+esc(x.heading)+'（'+x.rows.length+' 条）</summary>'+reportTable(x)+'</details>').join("")+
  [s.details].filter(x=>x?.rows.length).map(x=>'<h3 class="report-subheading">'+esc(x.heading)+'</h3>'+reportTable(x)).join("")+'</section>').join("");
 return head+'<div class="report-toolbar">'+status(v)+(t.canReview&&v.n===latest(t)?.n?btn("进入复核","open-review","ghost",t.id,"review"):"")+
  (report.limits?pill("存在检索缺口","amber"):"")+'</div>'+
  '<nav class="report-jump" aria-label="报告章节">'+links+'</nav>'+sections;
}
function historyPage(){
 const removed=new Set(data.removedHistory||[]);
 const rows=reportTasks().flatMap(t=>[...t.versions].reverse().filter(v=>!removed.has(t.id+":"+v.n)).map(v=>{
  const id=t.id+":"+v.n;
  return [esc(t.id+" · "+(v.input.name||"采购需求")),buttonLink("V"+v.n,"history-report",id),status(v),
   esc(stamp(v.decisionAt||v.when)),esc(v.reason||"—"),btn("删除","history-remove","danger",id)];
 }));
 return title("历史版本","查看历史报告和复核决定。")+(rows.length?'<section class="card pad">'+
  table(["采购任务","版本","状态","更新时间","复核意见","操作"],rows,"历史版本",true)+'</section>':empty("history","暂无历史版本"));
}
function reviewPage(){
 const queue=data.tasks.filter(t=>t.canReview);
 const list='<section class="card pad"><div class="section-head"><h2>待办队列</h2>'+pill(queue.length+" 待复核","blue")+'</div>'+
  (queue.length?table(["采购任务","版本","关注"],queue.map(t=>[buttonLink(t.id+" · "+taskName(t),"open-review",t.id),"V"+latest(t).n,
   latest(t).priority?pill("重点复核","amber"):"常规"])):
   paragraph("当前没有待复核报告。"))+'</section>';
 const head=title(approvalLabels[user.role]?approvalLabels[user.role]+"审批":"历史人工复核",
  user.role==="leader"?"核查采购需求与报告。通过后转交财务部门。":"核查报告结论、证据及风险处置。");
 const t=current(),v=latest(t);
 if(!t||!v)return head+list;
 const report=reportCache?.task===t.id&&reportCache.n===v.n?reportCache:null;
 let form="";
 if(t.canReview){
  form=(v.blocking?notice(v.blockingReason||"存在未处置阻断项。可按规则补证，或退回、发起重分析。","block"):
   v.priority?notice("重点复核。请核对报告中的证据缺口与风险项。","warn"):"")+
   '<form id="review-form" class="review-fields"><label class="check"><input type="checkbox" id="checked" name="checked"><span>已核对采购报告及待核实事项</span></label>'+
   '<div class="field"><label for="review-reason">复核意见</label><textarea id="review-reason" name="reason" maxlength="800" placeholder="通过时可选，退回和重分析必填"></textarea></div>'+
   menu("reason_code","退回原因",[["","选择退回原因"],...reasons],"")+
   menu("from","重分析起点",stagesWithIndex,"2")+
   '<div class="actions"><button class="btn primary" id="approve" value="approve" type="submit" disabled>'+ic("check")+
   (t.stage==="leader"?"通过并转财务":"通过并锁定")+'</button>'+
   '<button class="btn danger" value="return" type="submit">退回补证</button><button class="btn ghost" value="rerun" type="submit">重新分析</button></div></form>';
  if(report?.clearable.length){
   form+='<details class="cases"><summary>按规则解除阻断</summary><form id="clear-risk">'+
    menu("risk","待处置风险",report.clearable.map(r=>[r.id,esc(r.id+" · "+r.title)]),report.clearable[0].id)+
    inputValue("clear-proof","补证资料编号","","maxlength=80 required")+
    '<div class="field"><label for="clear-reason">解除依据</label><textarea id="clear-reason" name="reason" maxlength="800" required></textarea></div>'+
    '<button type="submit" class="btn ghost">提交风险处置</button></form></details>';
  }
 }else{
  form=paragraph(v.reason||"此版本没有可执行的复核操作。");
 }
 return head+'<div class="grid"><section class="card pad"><div class="section-head"><div><div class="task-meta">'+t.id+' · V'+v.n+
  '</div><h2>'+esc(taskName(t))+'</h2></div>'+status(v)+'</div><div class="actions compact">'+
  btn("查看采购报告","open-report","ghost",t.id,"report")+'</div>'+form+'</section><div>'+list+approvalSteps(t)+'</div></div>';
}
function reopenMessage(m){
 if(m.type==="system_alert"||m.type==="system_recovered")return user.role==="admin"?["monitoring","",0,"查看系统监控"]:null;
 const t=reportTasks().find(t=>t.id===m.taskId);
 if(!t)return null;
 const v=t.versions.find(v=>v.n===m.n);
 if(t.state==="deleted")return v?["report",t.id,v.n,"查看关联报告"]:null;
 if(["pending","approval_pending","approval_reminder"].includes(m.type)&&t.canReview&&v&&latest(t)===v)return ["review",t.id,0,"前往审批"];
 if(m.type.startsWith("purchase_")||["approval_completed","procurement_ready"].includes(m.type)){
  if(user.role==="requester")return ["tasks",t.id,0,"查看采购进度"];
  if(user.role==="procurement")return ["purchase",t.id,0,"查看采购办理"];
 }
 if(v)return ["report",t.id,v.n,"查看关联报告"];
 if(user.role==="requester")return ["tasks",t.id,0,"查看申请"];
 return null;
}
const visibleMail=()=>data.mail.filter(m=>mailFilter==="all"||(mailFilter==="read"?Boolean(m.readAt):!m.readAt));
function syncMailSelection(){
 const readIds=new Set(data.mail.filter(m=>m.readAt).map(m=>m.id));
 for(const id of selectedMail)if(!readIds.has(id))selectedMail.delete(id);
 const selectAll=$("#mail-select-all"),visibleRead=visibleMail().filter(m=>m.readAt);
 if(selectAll){
  const count=visibleRead.filter(m=>selectedMail.has(m.id)).length;
  selectAll.checked=Boolean(visibleRead.length)&&count===visibleRead.length;
  selectAll.indeterminate=count>0&&count<visibleRead.length;
 }
 const button=$("#mail-delete-selected");
 if(button){button.disabled=!selectedMail.size;button.textContent="删除所选"+(selectedMail.size?"（"+selectedMail.size+"）":"");}
}
function inboxPage(){
 const list=visibleMail().sort((a,b)=>b.at.localeCompare(a.at));
 const active=data.mail.find(m=>m.id===openedMail);
 const rows=list.map(m=>{
  const [title,,icon,color]=messageKinds[m.type];
  return '<li class="message-item"><label class="message-select"><input type="checkbox" data-mail-select="'+esc(m.id)+'" '+(selectedMail.has(m.id)?"checked ":"")+(m.readAt?"":"disabled ")+'><span class="sr">'+esc(m.readAt?"选择已读消息："+title+" · "+m.taskId:"未读消息不可批量删除："+title)+'</span></label><button type="button" class="message-row" data-action="read-mail" data-id="'+esc(m.id)+'" aria-pressed="'+(m===active)+
   '"><span class="step-icon">'+ic(icon)+'</span><span class="message-copy"><b>'+title+'</b><span class="message-meta">'+
   esc(m.taskId+" · "+m.name)+'</span><span class="message-meta">'+esc(stamp(m.at))+'</span></span>'+pill(m.readAt?"已读":"未读",m.readAt?"light":color)+'</button></li>';
 }).join("");
 let description=empty("mail","选择一条消息","打开后会自动标记为已读。");
 if(active){
  const [headline,body]=messageKinds[active.type];
  const target=reopenMessage(active);
  description='<section class="card pad message-card" aria-label="消息详情"><h2>'+esc(headline)+'</h2>'+
   paragraph(active.taskId+" · "+active.name+" · "+stamp(active.at))+paragraph(body)+(active.note?'<p class="source-text">'+esc(active.note)+'</p>':"")+
   (target?"":paragraph("关联记录当前无法访问。"))+'<div class="actions compact">'+
   (target?btn(target[3],"mail-open","primary",esc(active.id)):"")+btn("删除消息","mail-remove","danger",esc(active.id))+'</div></section>';
 }
 return title("站内信","查看与你相关的采购流程提醒。",'<div class="inbox-actions">'+btn("全部标为已读","mail-all","ghost","","check",!unread())+btn("删除全部已读","mail-delete-read","danger","","",!data.mail.some(m=>m.readAt))+'</div>')+
  '<div class="inbox-grid"><section class="card pad"><div class="section-head"><h2>收件箱</h2>'+pill(unread()+" 条未读",unread()?"blue":"light")+
  '</div><div class="inbox-toggle" role="group" aria-label="消息筛选">'+["all","unread","read"].map((name,i)=>'<button type="button" class="btn ghost inbox-filter" data-action="mail-filter" data-id="'+name+
  '" aria-pressed="'+(mailFilter===name)+'">'+["全部","未读","已读"][i]+'</button>').join("")+'</div>'+
  '<div class="mail-bulk-actions"><label class="check"><input type="checkbox" id="mail-select-all" '+(list.some(m=>m.readAt)?"":"disabled")+'><span>全选已读</span></label><button type="button" id="mail-delete-selected" class="btn danger" data-action="mail-delete-selected" disabled>删除所选</button></div>'+
  (rows?'<ul class="message-list">'+rows+'</ul>':paragraph(mailFilter==="all"?"暂无站内信。":mailFilter==="read"?"没有已读消息。":"没有未读消息。"))+'</section>'+description+'</div>';
}
const optionSets={
 registry:[["unknown","无可用数据"],["pending","待核验"],["verified","已核验"]],
 operation:[["unknown","未知"],["active","正常"],["inactive","非正常"]],
 qualification:[["unknown","未知"],["valid","有效"],["invalid","无效"]],
 delivery:[["unknown","未知"],["pending","待核验"],["verified","已核验"]],
 price_type:[["offer","报价"],["deal","成交价"],["list","公开标价"]],
 verification:[["verified","已核验"],["pending","待核验"]],
 tax_included:[["","待核验"],["yes","含税"],["no","未含税"]],
 freight_mode:[["unknown","未知"],["included","已含运费"],["separate","另计运费"]],
 currency:[["","待核验"],...["CNY","USD","EUR","JPY","HKD","GBP","KRW"].map(x=>[x,x])],
 trigger:[["invalid_qualification","资质无效"],["inactive_supplier","经营异常"],["single_source","候选不足"],
  ["delivery_unverified","交付待核验"],["price_gap","同口径价格离散"],["budget_over","估算超预算"],["policy_conflict","制度品类限制"]]
};
const sourcingFields=[["model_name","完整型号","optional"],["available_qty","可供数量","number optional"],
 ["availability_unit","可供数量单位","optional"],["lead_time_days","交期（工作日）","integer optional"]];
const metadataFields={
 policy:[],
 supplier:[["entity_id","主体标识"],["name","供应商名称"],["products","供货产品"],["region","供货区域","optional"],["capability","供货能力","optional"],
  ["registry","登记核验"],["operation","经营状态"],["qualification","资质"],["qualification_until","资质有效期","date optional"],
  ["company_background","公司背景","optional"],["financial_status","财务状况","optional"],
  ["payment_terms","付款条件","optional"],["risk_indicators","风险指标","optional"],
  ["warranty_months","质保月数","integer optional"],["service_terms","安装与售后服务条款","optional"],["consumable_cost","耗材或单页成本说明","optional"],
  ["delivery","交付核验"],["performance","合作履约","optional"],["market","市场记录","optional"],...sourcingFields],
 price:[["entity_id","样本主体标识"],["name","供应商名称"],["sample_id","原始样本编号"],["price_type","样本类型"],["product","品名"],
  ["spec","关键规格"],["verification","报价核验状态"],["payment_terms","报价付款条件","optional"],...sourcingFields,
  ["unit","报价单位","verified"],["target_unit","标准单位","verified"],["units_per_quote","1 报价单位对应的标准数量","number verified"],
  ["min_qty","适用数量下限","number verified"],["max_qty","适用数量上限","number verified"],["quote_date","报价日期","date optional"],["valid_until","有效期","date verified"],
  ["amount","报价原值","number verified"],["currency","币种","verified"],["tax_included","含税口径","verified"],
  ["stated_tax_rate","原文税率（如 0.13）","number optional"],["tax_rate","未含税时适用税率（如 0.13）","number optional"],
  ["freight_mode","运费口径"],["freight","另计的含税整单运费（原币）","number optional"],["fx","原币折人民币汇率","number optional"],
  ["fx_date","汇率日期","date optional"],["fx_source","汇率来源","optional"]],
 risk:[["trigger","触发条件"],["match","适用品类（制度限制必填）","optional"],["threshold","价格离散阈值（如 0.30）","number optional",0.30],
  ["action","处置建议"],["blocking","阻断复核通过","check"],["clearance","允许按补证规则解除","check"]]
};
const pendingQuote=doc=>doc.kind==="price"&&doc.metadata?.verification==="pending";
const kbCategoryLabel=category=>category.group?category.group+" / "+category.name:category.name;
const kbSection=doc=>doc.collection||(["policy","risk"].includes(doc.kind)?"general":"other");
const KB_PAGE_SIZE=25;
function kbRows(){
 const docs=data.kb.filter(d=>kbSection(d)===kbCollection&&(kindFilter==="all"||kindFilter===d.kind)&&
  (statusFilter==="all"||(statusFilter==="pending-price"?pendingQuote(d):d.active===(statusFilter==="active")))&&
  [d.id,d.title,d.tags,d.body,d.source,d.metadata?.background_snapshot?.fields?.registration?.operating_status,
   d.metadata?.background_snapshot?.source_file].some(s=>s?.toLowerCase().includes(kbQuery.toLowerCase())));
 const columns=user.role==="procurement"?["资料","类型","标签","状态","操作"]:["资料","类型","标签","状态"];
 const pageCount=Math.ceil(docs.length/KB_PAGE_SIZE);
 const page=Math.max(0,Math.min(kbPage,pageCount-1));
 return docs.length?table(columns,docs.slice(page*KB_PAGE_SIZE,(page+1)*KB_PAGE_SIZE).map(d=>[
  buttonLink(d.title,"kb-detail",d.id)+'<div class="kb-id">'+esc(d.id)+" · V"+d.rev+'</div>',kbTypes[d.kind][0],esc(d.tags),
  pill(d.active?"已启用":"已归档",d.active?"green":"light")+(pendingQuote(d)?" "+pill("报价待核验","amber"):""),
  ...(user.role==="procurement"?['<div class="row-actions">'+buttonLink("编辑","kb-edit",d.id)+
   buttonLink(d.active?"归档":"启用","kb-toggle",d.id)+buttonLink("删除","kb-remove",d.id)+'</div>']:[])
 ]),"知识库资料",true)+(pageCount>1?'<div class="kb-pager"><span class="mini muted">共 '+docs.length+' 条 · 第 '+(page+1)+' / '+pageCount+' 页</span><div>'+
  btn("上一页","kb-page","ghost",String(page-1),"",page===0)+btn("下一页","kb-page","ghost",String(page+1),"",page+1===pageCount)+'</div></div>':""):
  paragraph("没有符合条件的资料。");
}
function knowledgePage(){
 const write=user.role==="procurement";
 const managed=(data.knowledgeCategories||[]).map(category=>({...category}));
 const sections=[...managed,{id:"general",name:"通用制度与规则",group:""},{id:"other",name:"未分类资料",group:""}]
  .filter(section=>!(data.removedKnowledgeCategories||[]).includes(section.id));
 if(!sections.length)return title('知识库','新增分类或上传资料以开始维护知识库。',write?'<div class="inline-actions">'+btn('新增分类','kb-add-category')+btn('上传知识库','kb-add','primary','','plus')+'</div>':'')+empty('layers','暂无知识库分类');
 const totals=Object.fromEntries(sections.map(section=>[section.id,data.kb.filter(doc=>kbSection(doc)===section.id).length]));
 if(!sections.some(section=>section.id===kbCollection))
  kbCollection=sections.find(section=>totals[section.id])?.id||sections[0].id;
 const categories=sections.filter(section=>totals[section.id]||section.id===kbCollection||managed.some(item=>item.id===section.id));
 const link=section=>'<button type="button" class="kb-directory-link'+(section.group?' is-child':'')+
  '" aria-pressed="'+(section.id===kbCollection)+'" data-action="kb-collection" data-id="'+esc(section.id)+'"><span>'+
  esc(section.name)+'</span><span class="mini muted">'+totals[section.id]+'</span></button>';
 const grouped=new Map(), renderedGroups=new Set();
 for(const section of categories){
  if(!section.group)continue;
  if(!grouped.has(section.group))grouped.set(section.group,[]);
  grouped.get(section.group).push(link(section));
 }
 const directory=categories.map(section=>{
  if(!section.group)return link(section);
  if(renderedGroups.has(section.group))return "";
  renderedGroups.add(section.group);
  return '<div class="kb-category-group"><h3 class="kb-category">'+esc(section.group)+'</h3>'+
   grouped.get(section.group).join("")+'</div>';
 }).join("");
 const heading=sections.find(section=>section.id===kbCollection).name;
 const kinds=Object.entries(kbTypes).filter(([key])=>data.kb.some(d=>kbSection(d)===kbCollection&&d.kind===key));
 return title("知识库",write?"维护采购资料，报告保留当时引用的版本。":"查阅本组织可访问的采购资料。",
  write?'<div class="inline-actions">'+btn("新增分类","kb-add-category")+btn("上传知识库","kb-add","primary","","plus")+'</div>':"")+
  '<div class="kb-layout"><nav class="card pad kb-directory" aria-label="知识库分类"><h2>资料分类</h2>'+directory+'</nav>'+
  '<section class="card pad" aria-labelledby="kb-heading"><div class="section-head kb-category-heading"><div><h2 id="kb-heading">'+esc(heading)+'</h2><p class="mini muted">共 '+totals[kbCollection]+' 条资料</p></div>'+
  (write?btn('删除整个分类','kb-delete-category','danger',esc(kbCollection)):'')+'</div><div class="kb-controls">'+
  inputValue("kb-search","搜索资料",kbQuery,'placeholder="标题、标签或正文"')+
  menu("kb-kind-select","资料类型",[["all","全部类型"],...kinds.map(([key,[value]])=>[key,value])],kindFilter)+
  menu("kb-status","状态",[["all","全部状态"],["active","已启用"],["archived","已归档"],["pending-price","报价待核验"]],statusFilter)+
  '</div><div id="kb-results">'+kbRows()+'</div></section></div>';
}
const scoreChecks=[["identity","主体经营"],["supply_service","供货与售后"],["finance_payment","财务与付款"]];
function renderScoringEvidence(entry){
 const value=entry?.scoring_evidence||{};
 return '<fieldset class="score-verification"><legend>评分资料核验</legend><p class="sub">仅在完成核验后填写凭证编号与核验日期。导入成功不代表已经核验。</p><div class="kb-metadata">'+
  inputValue("score-issued","原始资料出具日期",value.issued_on||"",'type="date" max="'+dateISO()+'"')+
  inputValue("score-period","财务资料所属期末",value.finance_period||"",'type="date" max="'+dateISO()+'"')+
  scoreChecks.map(([key,label])=>inputValue("score-ref-"+key,label+"核验凭证",value[key]?.reference||"",'maxlength="240"')+
   inputValue("score-date-"+key,label+"核验日期",value[key]?.verified_on||"",'type="date" max="'+dateISO()+'"')).join("")+'</div></fieldset>';
}
function renderMetadata(kind,entry){
 const values=entry??(kind==="price"?{units_per_quote:1,currency:"CNY",tax_included:true}:{});
 return metadataFields[kind].map(([key,label,type="",initial])=>{
  const name="meta-"+key,value=values[key]??initial??"";
  if(key==="tax_included")return menu(name,label,optionSets[key],value===true?"yes":value===false?"no":"");
  if(optionSets[key])return menu(name,label,optionSets[key],value||optionSets[key][0][0]);
  if(type==="check")return '<label class="check"><input type="checkbox" name="'+name+'" '+(value?"checked":"")+'><span>'+label+'</span></label>';
  const attrs=(type.includes("date")?'type="date"':type.includes("integer")?'type="number" min="0" step="1"':
   type.includes("number")?'type="number" min="0" step="any"':'maxlength="500"')+
   (type.includes("optional")||type.includes("verified")?"":" required");
  return inputValue(name,label,value,attrs);
 }).join("")+(kind==="supplier"?renderScoringEvidence(entry):"");
}
function syncPriceRequirements(form){
 if(form.dataset.kind!=="price")return;
 const verified=form.elements["meta-verification"].value==="verified";
 for(const [key,,type=""] of metadataFields.price){
  if(type.includes("verified"))form.elements["meta-"+key].required=verified;
 }
 $("#quote-pending-note").hidden=verified;
}
function editDoc(doc){
 const categories=(data.knowledgeCategories||[]).map(category=>[category.id,esc(kbCategoryLabel(category))]);
 const currentCollection=categories.some(([id])=>id===kbCollection)?kbCollection:"";
 const kind=doc?.kind||(kindFilter==="all"?(currentCollection?"supplier":"policy"):kindFilter);
 dialog(doc?"编辑资料":"新增知识库资料",'<form id="kb-form" data-doc="'+esc(doc?.id||"")+'" data-kind="'+kind+'">'+
  paragraph(kbTypes[kind][0]+" · V"+doc.rev)+
  menu("kb-collection","所属分类",[["","默认分类"],...categories],doc?.collection??currentCollection)+
  inputValue("kb-title","标题",doc?.title,'maxlength="100" required')+
  '<div class="kb-metadata">'+inputValue("kb-tags","标签",doc?.tags,'maxlength="100" required')+
  inputValue("kb-date",pendingQuote(doc||{})?"资料归档日期":"资料日期",doc?.date||dateISO(),'type="date" required')+'</div>'+
  inputValue("kb-source","来源定位",doc?.source,'maxlength="240" placeholder="例如：文件编号、合同号或授权链接" required')+
  '<div class="field"><label for="kb-body">资料正文</label><textarea id="kb-body" maxlength="18000" name="kb-body" required>'+esc(doc?.body||"")+'</textarea></div>'+
  menu("kb-visibility","访问范围",[["shared","同组织共享"],["admin","仅资料维护及组织管理员"]],doc?.visibility||"shared")+
  '<label class="check"><input type="checkbox" name="kb-model" '+(doc?.model_allowed?"checked":"")+'><span>允许把命中的资料片段提供给 DeepSeek</span></label>'+
  '<div class="kb-metadata" id="kb-metadata">'+renderMetadata(kind,doc?.metadata)+'</div>'+
  '<p class="mini muted" id="quote-pending-note" hidden>待核验报价可保留空项，暂不纳入参考价。</p>'+
  '<p class="error mini dialog-error" role="alert"></p><div class="actions"><button class="btn primary" type="submit">保存资料</button>'+
  btn("取消","close-dialog")+'</div></form>');
 syncPriceRequirements($("#kb-form"));
}
const uploadSplitDescriptions={
 current:"沿用当前规则：每段 850 字符，相邻片段重叠 100 字符。",
 paragraph:"优先按自然段落切分，适合说明文档与供应商介绍；过长段落再按长度拆分。",
 heading:"优先按标题与章节切分，适合有清晰层级的制度、规范与手册；过长章节再按长度拆分。"
};
const uploadWatchers=new Map();
const uploadPrefix=()=>`procurement-upload:${user?.org}:${user?.id}:`;
function uploadRecord(key,value){
 try{
  if(value===null)localStorage.removeItem(key);
  else if(value!==undefined)localStorage.setItem(key,JSON.stringify(value));
  else return JSON.parse(localStorage.getItem(key)||"null");
 }catch{}
 return null;
}
function uploadMessage(job){
 const pages=job.total_pages?`（${job.completed_pages}/${job.total_pages} 页）`:"";
 return {queued:"上传完成，正在排队处理。可关闭弹窗，后台会继续。",
  extracting:`上传完成，正在提取正文${pages}。可关闭弹窗，后台会继续。`,
  ocr:`上传完成，正在本地识别扫描页${pages}。可关闭弹窗，后台会继续。`,
  indexing:"正文提取完成，正在建立本地 BGE 索引。可关闭弹窗，后台会继续。"}[job.stage]||"正在处理文件…";
}
function sendUploadPart(url,blob,signal,onProgress){
 return new Promise((resolve,reject)=>{
  const xhr=new XMLHttpRequest();
  const abort=()=>xhr.abort();
  const fail=(message,status=0)=>{const error=new Error(message);error.status=status;reject(error);};
  xhr.open("PUT",url);xhr.timeout=120000;xhr.setRequestHeader("Content-Type","application/octet-stream");
  xhr.upload.onprogress=event=>onProgress(event.loaded);
  xhr.onload=()=>{
   let result;try{result=JSON.parse(xhr.responseText);}catch{result={message:"服务返回异常，请重试。"};}
   if(xhr.status>=200&&xhr.status<300)resolve(result);
   else fail(result.message||"分片上传失败，请重试。",xhr.status);
  };
  xhr.onerror=()=>fail("网络连接中断，已完成分片会保留，请继续上传。");
  xhr.ontimeout=()=>fail("分片上传超时，已完成分片会保留，请继续上传。");
  xhr.onabort=()=>{const error=new Error("上传已暂停。点击继续上传即可从已完成分片恢复。");error.name="AbortError";reject(error);};
  xhr.onloadend=()=>signal.removeEventListener("abort",abort);
  signal.addEventListener("abort",abort,{once:true});
  if(signal.aborted){const error=new Error("上传已暂停。");error.name="AbortError";reject(error);return;}
  xhr.send(blob);
 });
}
async function watchUpload(job,key,form=null){
 if(uploadWatchers.has(job.id)){if(form)uploadWatchers.get(job.id).form=form;return;}
 const observer={form};uploadWatchers.set(job.id,observer);
 const identity=user;
 try{
  while(user===identity){
   form=observer.form;
   const status=form?.querySelector(".upload-status");
   if(status)status.textContent=uploadMessage(job);
   if(job.state==="completed"){
    uploadRecord(key,null);
    const result=job.result;
    if(form?.isConnected&&$("#markdown-upload-form")===form){
     kbCollection=result.category.id;kindFilter="all";statusFilter="all";kbQuery="";kbPage=0;closeDialog();
    }
    await refresh({render:!detail().open});
    flash((result.ocr_pages?`已自动识别 ${result.ocr_pages} 个扫描页。`:"")+(result.status==="unchanged"?"文件内容未变化，无需重复导入。":
     `已导入 ${result.documents_inserted} 条资料${result.suppliers?"、"+result.suppliers+" 家供应商":""}，建立 ${result.vectors} 个本地 BGE 向量片段。`));
    return;
   }
   if(job.state==="failed"){
    uploadRecord(key,{id:job.id,submitted:false});
    if(form?.isConnected){
     form.querySelector(".dialog-error").textContent=job.error?.message||"处理失败，请重试。";
     status.textContent="文件已保留，可直接重试处理。";
     form.uploading=false;
     form.classList.remove("is-uploading");
     form.querySelectorAll("input,select,button").forEach(control=>{control.disabled=false;});
     form.querySelector('[type="submit"]').textContent="重试处理";
    }else flash(`${job.filename}：${job.error?.message||"处理失败，请重新选择此文件重试。"}`);
    return;
   }
   if(job.state==="cancelled"){uploadRecord(key,null);throw new Error("上传已取消，请重新选择文件。");}
   await new Promise(resolve=>setTimeout(resolve,1200));
   try{job=await api("/api/knowledge/uploads/"+job.id);}
   catch(error){
    if([401,403,404,410].includes(error.status))throw error;
    if(status)status.textContent="暂时无法连接服务。后台任务会继续，连接恢复后自动更新。";
    await new Promise(resolve=>setTimeout(resolve,4000));
   }
  }
 }catch(error){
  if([404,410].includes(error.status))uploadRecord(key,null);
  if(user===identity){
   if(form?.isConnected){
    form.querySelector(".dialog-error").textContent=error.message;
    form.uploading=false;
    form.classList.remove("is-uploading");
    form.querySelector('[type="submit"]').textContent="重新上传";
    form.querySelectorAll("input,select,button").forEach(control=>{control.disabled=false;});
   }
   handle(error);
  }
 }finally{uploadWatchers.delete(job.id);}
}
function resumeUploadWatchers(){
 const identity=user;
 try{
  const prefix=uploadPrefix();
  for(const key of Object.keys(localStorage).filter(key=>key.startsWith(prefix))){
   const record=uploadRecord(key);
   if(record?.submitted)api("/api/knowledge/uploads/"+record.id).then(job=>{if(user===identity)return watchUpload(job,key);}).catch(error=>{
    if([404,410].includes(error.status))uploadRecord(key,null);
   });
  }
 }catch{}
}
async function transferKnowledgeFile(file,options,form){
 const key=uploadPrefix()+JSON.stringify([file.name,file.size,file.lastModified,options]);
 form.uploadKey=key;
 let job,record=uploadRecord(key);
 if(record){
  try{job=await api("/api/knowledge/uploads/"+record.id);}
  catch(error){if(![404,410].includes(error.status))throw error;uploadRecord(key,null);}
 }
 if(!job||job.state==="cancelled")job=await api("/api/knowledge/uploads",{filename:file.name,size:file.size,...options});
 uploadRecord(key,{id:job.id,submitted:["queued","processing","completed"].includes(job.state)});
 const url="/api/knowledge/uploads/"+job.id;
 const status=form.querySelector(".upload-status"),bar=form.querySelector(".kb-upload-progress");
 bar.hidden=false;bar.value=0;
 if(["receiving","failed"].includes(job.state)){
  const count=Math.ceil(file.size/job.chunk_size),loaded=new Array(count).fill(0);
  let next=0,failed=false;
  const started=performance.now(),signal=form.uploadAbort.signal;
  const display=()=>{
   const sent=loaded.reduce((sum,size)=>sum+size,0),percent=Math.floor(sent/file.size*100);
   bar.value=percent;
   status.textContent=`正在上传 ${percent}% · ${(sent/1024/1024).toFixed(1)} / ${(file.size/1024/1024).toFixed(1)} MiB · ${(sent/1024/1024/Math.max(1,(performance.now()-started)/1000)).toFixed(1)} MiB/s`;
  };
  const worker=async()=>{
   while(next<count&&!failed){
    const number=next++,blob=file.slice(number*job.chunk_size,Math.min(file.size,(number+1)*job.chunk_size));
    try{
     if(signal.aborted)throw new Error("上传已暂停。");
     if(job.parts[String(number)]){
      const digest=Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256",await blob.arrayBuffer())),byte=>byte.toString(16).padStart(2,"0")).join("");
      if(digest!==job.parts[String(number)]){
       uploadRecord(key,null);throw new Error("文件内容与上次上传不同。请移除文件后重新选择上传。");
      }
      loaded[number]=blob.size;display();continue;
     }
     for(let attempt=0;;attempt++){
      try{await sendUploadPart(`${url}/parts/${number}`,blob,signal,size=>{loaded[number]=size;display();});break;}
      catch(error){
       loaded[number]=0;display();
       if(signal.aborted||error.name==="AbortError"||attempt>=2||(error.status&&error.status<500&&error.status!==429))throw error;
       status.textContent=`网络波动，正在重试第 ${number+1} 个分片…`;
       await new Promise(resolve=>setTimeout(resolve,500*2**attempt));
      }
     }
     loaded[number]=blob.size;display();
    }catch(error){failed=true;throw error;}
   }
  };
  const results=await Promise.allSettled(Array.from({length:Math.min(3,count)},worker));
  const failure=results.find(result=>result.status==="rejected");
  if(failure)throw failure.reason;
 }
 if(form.uploadAbort.signal.aborted){const error=new Error("上传已暂停，可继续上传。");error.name="AbortError";throw error;}
 job=await api(url+"/complete",{});
 uploadRecord(key,{id:job.id,submitted:true});
 form.querySelector("#kb-upload-size").textContent=(file.size/1024/1024).toFixed(2)+" MiB · 上传完成";
 bar.value=100;
 return {job,key};
}
function openMarkdownUpload(){
 const categories=(data.knowledgeCategories||[]).map(category=>[category.id,esc(kbCategoryLabel(category))]);
 const selected=categories.some(([id])=>id===kbCollection)?kbCollection:categories[0]?.[0]||"__new__";
 dialog("上传知识库",'<form id="markdown-upload-form"><button type="button" class="kb-upload-close" data-action="close-dialog" aria-label="关闭上传弹窗"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg></button>'+
  '<div class="markdown-intro"><p><strong>支持多种格式的采购资料</strong><br>提取文档内容，按所选方式切分并建立本地 BGE 索引。符合供应商模板的资料继续解析供应商与报价；其他文档归入采购制度资料。</p></div>'+
  menu("md-collection","所属分类",[...categories,["__new__","新建分类"]],selected)+
  '<div id="md-new-category" '+(selected==="__new__"?"":"hidden")+'>'+
   inputValue("md-group","分类分组","办公用品",'maxlength="40"')+
   inputValue("md-category","新分类名称（必填）","",'maxlength="40" placeholder="例如：扫描仪"')+'</div>'+
  '<p id="md-category-hint" class="mini muted" '+(selected==="__new__"?"":"hidden")+'>上传时一并创建分类，并将文件归入该分类。</p>'+
  '<div class="field md-file-field"><span class="upload-file-label">知识库文件</span><input id="md-file" name="file" type="file" accept=".docx,.pdf,.md,.txt,.xlsx,.csv,.pptx" hidden aria-label="选择知识库文件">'+
  '<button type="button" id="kb-upload-zone" class="kb-upload-zone" aria-describedby="kb-file-help">'+ic("upload")+'<strong><span>点击选择文件</span>，或拖拽文件到此处</strong><small>支持文档、表格与演示文稿</small></button>'+
  '<small class="muted" id="kb-file-help">支持 DOCX、PDF、MD、TXT、XLSX、CSV、PPTX<br>PDF 最大 <strong>512 MiB</strong>，其他格式最大 100 MiB。支持暂停续传，已完成分片保留 24 小时。扫描版 PDF 自动进行本地 OCR 文字识别。</small>'+
  '<div id="kb-selected-file" class="kb-selected-file" hidden><div><p id="kb-upload-name"></p><small id="kb-upload-size" class="muted"></small></div><button type="button" class="btn ghost" id="kb-remove-file">移除</button></div></div>'+
  menu("kb-split-method","切分方式",[["current","固定长度（当前知识库规则）"],["paragraph","按自然段落"],["heading","按标题章节"]],"current")+
  '<p class="mini muted kb-split-hint" id="kb-split-hint" aria-live="polite">'+uploadSplitDescriptions.current+'</p>'+
  '<progress class="kb-upload-progress" max="100" value="0" aria-label="文件上传进度" hidden></progress><p class="mini muted upload-status" role="status"></p><p class="error mini dialog-error" role="alert"></p>'+
  '<div class="actions kb-upload-actions"><button class="btn primary" type="submit" disabled>上传并建立索引</button>'+btn("取消","close-dialog")+'</div></form>');
 const form=$("#markdown-upload-form"),zone=$("#kb-upload-zone"),fileInput=$("#md-file");
 const selectFiles=files=>{
  if(form.uploading)return;
  form.uploadFile=null;fileInput.value="";$("#kb-selected-file").hidden=true;
  form.querySelector(".kb-upload-progress").hidden=true;
  form.querySelector(".upload-status").textContent="";
  form.querySelector('[type="submit"]').textContent="上传并建立索引";
  form.querySelector('[type="submit"]').disabled=true;
  const errorBox=form.querySelector(".dialog-error");errorBox.textContent="";
  if(!files.length)return;
  if(files.length!==1){errorBox.textContent="请每次选择一个文件。";return;}
  const file=files[0];
  if(!/\.(docx|pdf|md|txt|xlsx|csv|pptx)$/i.test(file.name)){errorBox.textContent="文件格式不支持，请选择提示中的文件格式。";return;}
  const limit=/\.pdf$/i.test(file.name)?512:100;
  if(file.size>limit*1024*1024){errorBox.textContent=`文件超过 ${limit} MiB，请压缩或拆分后上传。`;return;}
  if(!file.size){errorBox.textContent="文件内容为空，请重新选择。";return;}
  form.uploadFile=file;$("#kb-selected-file").hidden=false;
  $("#kb-upload-name").textContent=file.name;
  $("#kb-upload-size").textContent=(file.size>=1024*1024?(file.size/1024/1024).toFixed(2)+" MiB":Math.max(1,Math.ceil(file.size/1024))+" KiB")+" · 待上传";
  form.querySelector('[type="submit"]').disabled=false;
 };
 zone.addEventListener("click",()=>fileInput.click());
 fileInput.addEventListener("change",()=>selectFiles(Array.from(fileInput.files)));
 zone.addEventListener("dragover",event=>{event.preventDefault();if(!zone.disabled)zone.classList.add("dragover");});
 zone.addEventListener("dragleave",()=>zone.classList.remove("dragover"));
 zone.addEventListener("drop",event=>{event.preventDefault();zone.classList.remove("dragover");if(!zone.disabled)selectFiles(Array.from(event.dataTransfer.files));});
 $("#kb-remove-file").addEventListener("click",async()=>{
  const key=form.uploadKey,record=key&&uploadRecord(key);
  try{
   if(record&&!record.submitted){await api("/api/knowledge/uploads/"+record.id,undefined,"DELETE");uploadRecord(key,null);}
   else await confirmDeletion({title:"移除所选文件？",description:(form.uploadFile?.name||"所选文件")+" 将从上传表单中移除。"});
  }catch(error){if(error.cancelled)return;if(![404,410].includes(error.status)){form.querySelector(".dialog-error").textContent=error.message;return;}}
  form.uploadKey=null;selectFiles([]);zone.focus();
 });
 $("#kb-split-method").setAttribute("aria-describedby","kb-split-hint");
 $("#kb-split-method").addEventListener("change",event=>{$("#kb-split-hint").textContent=uploadSplitDescriptions[event.target.value];});
}
function showDoc(doc){
 const source=doc.retrieved?" · 检索 "+stamp(doc.retrieved):"";
 const date=(pendingQuote(doc)?"资料归档日期 ":"")+doc.date;
 const snapshot=doc.metadata?.background_snapshot;
 const background=snapshot?'<section aria-labelledby="registry-heading"><h3 id="registry-heading">登记状态（演练）</h3><p>'+
  pill(esc(snapshot.fields.registration.operating_status),snapshot.fields.registration.operating_status==="存续"?"green":"amber")+' '+
  '<span class="mini muted">'+esc(stamp(snapshot.observed_at))+'</span></p><p class="mini muted">'+esc(snapshot.source_file)+'</p>'+
  '<details class="cases"><summary>查看挡板档案</summary><dl class="extracted">'+
  [["registration","登记"],["qualifications","资质"],["performance","履约"],["legal_risks","司法与合规"]]
   .filter(([key])=>snapshot.fields[key]).map(([key,label])=>{
    const item=snapshot.fields[key];
    return '<div><dt>'+label+'</dt><dd>'+esc(item.excerpt)+(item.valid_until?' · '+esc(item.valid_until):'')+'</dd></div>';
   }).join("")+'</dl></details></section>':"";
 dialog(doc.title,'<p class="mini muted">'+esc(doc.id+" · V"+doc.rev+" · "+date+source)+'</p>'+paragraph(doc.source)+
  (pendingQuote(doc)?notice("报价待核验，暂不纳入参考价。","warn"):"")+
  background+'<p class="source-text">'+esc(doc.body)+'</p>'+(doc.excerpt?'<h3>引用片段</h3><p class="source-text">'+esc(doc.excerpt)+'</p>':"")+
  '<div class="actions">'+btn("关闭","close-dialog")+'</div>');
}
function assignmentPage(){
 const accounts=data.accounts.filter(a=>a.active);
 const people=role=>accounts.filter(a=>a.role===role).map(a=>[esc(a.id),esc(a.name+"（"+a.id+"）")]);
 const names=Object.fromEntries(data.accounts.map(a=>[a.id,a.name]));
 const settings=data.approvalConfig||[], queue=data.approvalQueue||[];
 const finance=settings.find(r=>r.stage==="finance")?.assignee||"";
 const requesters=people("requester"), leaders=people("leader"), financial=people("finance");
 const setup='<section class="card pad"><h2>直属领导与财务审批人</h2>'+
  (settings.length?table(["审批阶段","适用需求人","审批人"],settings.map(r=>[
   approvalLabels[r.stage],r.scope==="*"?"本组织":esc(names[r.scope]||r.scope),esc(names[r.assignee]||r.assignee)
  ])):paragraph("还没有配置审批人。"))+
  '<form id="approval-leader-form" class="purchase-form">'+menu("approval-requester","需求人",requesters,requesters[0]?.[0])+
  menu("approval-leader","直属领导",[["","移除直属领导"],...leaders],settings.find(r=>r.scope===requesters[0]?.[0])?.assignee||"")+
  '<button type="submit" class="btn primary">保存直属领导</button>'+
  '</form><form id="approval-finance-form" class="purchase-form">'+menu("approval-finance","财务审批人",[["","移除财务审批人"],...financial],finance)+
  '<button type="submit" class="btn primary">保存财务审批人</button></form></section>';
 const awaiting='<section class="card pad"><h2>待配置的审批</h2>'+
  (queue.length?table(["采购任务","需求人","当前阶段"],queue.map(q=>[
   esc(q.id+" · V"+q.version),esc(names[q.owner]||q.owner),approvalLabels[q.stage]
  ])):paragraph("当前没有因审批人缺失而等待的任务。"))+'</section>';
 const options=data.reviewers.map(r=>[esc(r.id),esc(r.name+"（"+r.id+"）")]);
 const pending=data.queue.length?table(["待分配报告","指派复核人"],data.queue.map(item=>[
  esc(item.id+" · V"+item.version),
  options.length?'<form class="inline-actions" data-assignment="'+item.id+'" data-version="'+item.version+'"><select aria-label="复核人" name="account">'+
   options.map(([key,name])=>'<option value="'+key+'">'+name+'</option>').join("")+'</select><button type="submit" class="btn primary">分配</button></form>':'<span class="muted">本组织还没有可用的复核人。</span>'
 ])):paragraph("当前没有待分配报告。");
 const legacy=data.queue.length?'<div class="grid"><section class="card pad"><h2>历史待分配报告</h2>'+
  pending+'</section><section class="card pad"><h2>自动分配规则</h2>'+
  (data.routing.length?table(["品类","复核人"],data.routing.map(r=>[esc(r.category==="*"?"默认":r.category),esc(r.reviewer)])):"")+
  '<form id="routing-form">'+inputValue("routing-category","品类","","placeholder=输入品类或星号* maxlength=70 required")+
  menu("reviewer-account","复核人",[["","移除此品类规则"],...options],"")+
  '<button type="submit" class="btn primary">保存规则</button></form></section></div>':"";
 return title("审批配置","为需求人设置直属领导，并指定本组织的财务审批人。")+
  '<div class="grid">'+setup+awaiting+'</div>'+legacy;
}
function operationsPage(){
 if(!ops)return title("运行记录","查看流程状态和审计事件。")+notice("正在读取运行记录。");
 const models=ops.models;
 return title("运行记录","查看本组织积压、运行失败和模型用量。",btn("刷新","nav","ghost","operations","reset"))+
  '<div class="grid"><section class="card pad"><h2>运行状态</h2>'+
  table(["状态","任务数"],ops.states.map(r=>[esc(labels[r.state]||r.state),r.count]))+
  paragraph("最近 "+ops.runs+" 次运行 · 已送审 "+ops.complete+" · 数据源失败 "+ops.source_errors+" · 补充等待 "+ops.clarification_seconds+" 秒")+
  paragraph("已完成运行节点耗时中位数 "+(ops.analysis_ms_median===null?"暂无":(ops.analysis_ms_median/1000).toFixed(2)+" 秒"))+
  paragraph("受理 P95 "+(ops.acceptance_p95===null?"暂无":ops.acceptance_p95+" 毫秒")+" · 送审 P95 "+
   (ops.review_ready_p95===null?"暂无":(ops.review_ready_p95/1000).toFixed(2)+" 秒"))+
  '<h3>模型</h3>'+paragraph(models.chat+"（"+(models.configured?"已配置密钥":"待配置密钥")+"） · "+models.embedding)+
  paragraph("合计 "+ops.token_usage+" 令牌")+
  (Object.keys(ops.failures).length?table(["错误类型","次数"],Object.entries(ops.failures).map(([id,n])=>[esc(id),n])):"")+
  '</section><section class="card pad"><h2>最近审计事件</h2>'+
  (ops.events.length?table(["时间","操作者","事件","对象"],ops.events.map(e=>[esc(stamp(e.at)),esc(e.actor||"系统"),esc(e.action),esc(e.target||"—")])):paragraph("暂无审计事件。"))+
  '</section></div>';
}
const LOG_KEYS=["status","reason","code","method","path","filename","kind","account","org","task","run","elapsed_ms","hits","documents","vectors","tokens","error"];
const logValue=v=>Array.isArray(v)||(v&&typeof v==="object")?JSON.stringify(v):String(v);
const logStageName=v=>{const n=Number(v);return Number.isInteger(n)?(stages[n]?stages[n][0]:n===5?"送审":String(v)):String(v);};
function logSummary(r){
 const f=r.fields||{},parts=[],skip=new Set();
 if(r.domain==="agent"&&f.stage!==undefined&&f.stage!==null){parts.push("阶段 "+logStageName(f.stage));skip.add("stage");skip.add("name");}
 for(const key of LOG_KEYS){
  if(parts.length>=5)break;
  if(skip.has(key))continue;
  const value=f[key];
  if(value===undefined||value===null||value==="")continue;
  parts.push(key+" "+logValue(value));
 }
 return parts.join(" · ")||r.msg||"";
}
function logDetail(r){
 const fields=Object.entries(r.fields||{});
 const list=fields.length?'<dl class="log-fields">'+fields.map(([key,value])=>
  '<div><dt>'+esc(key)+'</dt><dd>'+esc(logValue(value))+'</dd></div>').join("")+'</dl>':"";
 return '<div class="log-meta"><span>记录器 '+esc(r.logger||"—")+'</span><span>trace_id '+esc(r.trace_id||"—")+
  '</span><span>来源 '+esc(r.source||"—")+'</span></div>'+list+
  (r.msg?'<p class="log-msg">'+esc(r.msg)+'</p>':"")+
  (r.detail?.length?'<pre class="log-raw">'+esc(r.detail.join("\n"))+'</pre>':"")+
  (r.trace_id&&r.trace_id!=="-"?btn("按此 trace_id 筛选","log-trace","ghost",esc(r.trace_id),"search"):"");
}
function logRow(r,i){
 const key=i+":"+r.ts+":"+r.trace_id+":"+r.event,open=logOpen===key,level=r.level||"INFO";
 return '<li class="log-row'+(open?" is-open":"")+'"><button type="button" class="log-head" data-action="log-toggle" data-id="'+
  esc(key)+'" aria-expanded="'+open+'"><span class="log-ts">'+esc(r.ts||"—")+'</span>'+
  pill(esc(level),logLevels[level]||"light")+'<span class="log-event">'+esc(r.event||r.logger||"—")+'</span>'+
  '<span class="log-summary">'+esc(logSummary(r))+'</span>'+
  '<span class="log-chevron">'+ic("chevron")+'</span></button>'+
  (open?'<div class="log-detail">'+logDetail(r)+'</div>':"")+'</li>';
}
function logResults(){
 if(logError)return notice(esc(logError),"block");
 if(!logs)return notice("正在读取运行日志。");
 const meta='<p class="sub">已扫描 '+logs.scanned+' 行，命中 '+logs.matched+' 条 · '+(logs.format==="json"?"JSON":"文本")+
  ' 格式 · 文件 '+esc(logs.available.join("、")||"无")+'</p>'+
  (logs.truncated?notice("已显示最新 "+logs.matched+" 条，更早的记录请缩小筛选范围。","warn"):"");
 if(!logs.lines.length)return meta+empty("log","没有符合条件的日志","调整级别、事件域或关键字后重试。");
 return meta+'<ul class="log-list">'+logs.lines.map(logRow).join("")+'</ul>';
}
function logsPage(){
 return title("运行日志","查看登录、五类 Agent 阶段、知识库上传与检索的运行记录。",
   btn("刷新","log-refresh","ghost","","reset"))+
  notice("日志取自服务进程的运行记录，覆盖全部组织，仅管理员可见。查看不会修改任何数据。")+
  '<section class="card pad"><div class="log-controls">'+
  menu("log-level","级别",LOG_LEVELS,logLevel)+menu("log-domain","事件域",LOG_DOMAINS,logDomain)+
  inputValue("log-query","关键字",logQuery,'placeholder="账号、文件名、事件或错误码" maxlength="200"')+
  inputValue("log-trace","trace_id",logTrace,'placeholder="串联一次请求或运行" maxlength="64"')+
  '</div><div class="actions">'+btn("查询","log-refresh","primary","","search")+btn("清除筛选","log-clear","ghost")+
  '</div></section><div id="log-results">'+logResults()+'</div>';
}

const monitorNames={backend:"采购服务",database:"业务数据库",deepseek:"DeepSeek 模型",ollama_bge:"本地 BGE 模型",qdrant:"向量检索",disk:"磁盘空间",worker_heartbeat:"后台工作器",api:"接口",workflow:"采购 Agent",frontend:"浏览器",backend_runtime:"后端运行",collector:"日志采集",monitor:"监控服务"};
const incidentStates={open:["待处理","red"],acknowledged:["已关注","amber"],resolved:["已处理 / 恢复","green"]};
const diagnosisStates={pending:"等待诊断",complete:"Agent 诊断",failed:"诊断暂不可用",unavailable:"规则诊断"};
const repairStates={queued:["等待执行","amber"],starting:["核查中","amber"],verifying:["等待复查","amber"],verified:["已确认恢复","green"],failed:["需人工处理","red"],skipped:["已跳过","light"]};
const monitorStamp=value=>value?stamp(new Date(value*1000).toISOString()):"尚无记录";
function codeRepairReport(item){
 const job=item.code_repair;
 if(!job)return "";
 const states={queued:["等待复现","light"],working:["隔离验证中","amber"],manual:["需人工排查","amber"],
  review:["待审核","amber"],installing:["正在发布","amber"],staged:["等待加载","amber"],verifying:["上线复查中","amber"],
  verified:["复查通过","green"],rolling_back:["正在回滚","amber"],rolled_back:["已回滚","amber"],conflict:["版本冲突","red"]};
 const location=job.site.file+" · "+job.site.function+" · 第 "+job.site.line+" 行";
 return '<h3>代码修复</h3>'+pill(...(states[job.state]||["待确认","light"]))+
  paragraph(location)+paragraph(job.site.exception+(job.attempt?" · 第 "+job.attempt+" 轮":"")+" · "+monitorStamp(job.updated))+
  (job.reason?paragraph(job.reason):"")+paragraph(job.note)+
  (job.tests?paragraph("原版复现成功，修复后用例通过。"+job.tests):"")+
  (job.diff?'<h4>代码差异</h4><pre class="log-raw" tabindex="0">'+esc(job.diff)+'</pre>'+
    paragraph("修复记录 "+item.id+" / "+item.generation+" · 版本 "+job.sha.slice(0,12)):"")+
  (job.state==="review"?paragraph("请由本机维护人员核对代码差异和复现用例后批准发布。"):"");
}
function monitoringDetail(row){
 if(!monitorDetail||monitorDetail.id!==row.id)return '<div class="monitor-detail" role="status">正在读取异常证据…</div>';
 const item=monitorDetail,diagnosis=item.diagnosis,repair=item.repair;
 const progress=repair?'<h4>自动修复</h4>'+pill(...(repairStates[repair.state]||["状态待确认","light"]))+
  paragraph(repair.operation+" · "+monitorStamp(repair.updated))+paragraph(repair.note):"";
 const evidence=item.samples.slice(0,5).map(sample=>'<li><time>'+esc(monitorStamp(sample.at))+'</time><pre class="log-raw">'+esc(JSON.stringify(sample.data,null,2))+'</pre></li>').join("");
 const list=values=>'<ul class="monitor-suggestions">'+values.map(value=>'<li>'+esc(value)+'</li>').join("")+'</ul>';
 return '<div class="monitor-detail"><div class="monitor-detail-grid"><section><h3>'+esc(diagnosisStates[item.diagnosis_state]||"诊断")+'</h3>'+
  (diagnosis?paragraph(diagnosis.summary)+(diagnosis.possible_causes?.length?'<h4>可能原因</h4>'+list(diagnosis.possible_causes):"")+
   (diagnosis.evidence?.length?'<h4>诊断依据</h4>'+list(diagnosis.evidence):"")+
   (diagnosis.recommendations?.length?'<h4>建议处理</h4>'+list(diagnosis.recommendations):""):paragraph("规则告警已保存，监控 Agent 将按顺序读取证据并诊断。"))+
  progress+'<div class="actions compact">'+(row.state==="open"?btn("标记关注","monitor-acknowledge","ghost",row.id):"")+
  (row.state!=="resolved"?btn("标记已处理","monitor-resolve","ghost",row.id):"")+
  btn("重新诊断","monitor-diagnose","ghost",row.id,"reset",item.diagnosis_state==="pending"||monitoring?.monitor_status!=="running"||!monitoring?.ai_enabled)+
  '</div>'+paragraph("首次发现 "+monitorStamp(item.first_seen)+(item.resolved_at?" · 处理 / 恢复 "+monitorStamp(item.resolved_at):""))+
  (item.actions.length?'<h4>处理记录</h4>'+list(item.actions.map(action=>monitorStamp(action.at)+" · "+(action.actor==="monitor"?"监控服务":action.actor)+" · "+({resolve:"处理 / 恢复",acknowledge:"标记关注",diagnose:"请求诊断"}[action.action]||action.action))):"")+
  '</section><section>'+codeRepairReport(item)+'<h3>最近异常证据</h3><ol class="monitor-evidence">'+evidence+'</ol></section></div></div>';
}
function monitoringPage(){
 const heading=title("系统监控","持续检查系统依赖与异常，关联证据并跟进处理。",btn("刷新","monitor-refresh","ghost","","reset"));
 if(!monitoring)return heading+(monitorError?notice(esc(monitorError),"block"):notice("正在读取监控状态…"));
 const data=monitoring,active=(data.counts.open||0)+(data.counts.acknowledged||0);
 const status=data.monitor_status==="running"?pill("监控运行中","green"):pill(data.monitor_status==="stale"?"监控心跳中断":"监控尚未启动","red");
 const probes=data.probes.map(probe=>{
  const okay=probe.status==="healthy",detail=probe.detail||{};
  return [esc(monitorNames[probe.name]||probe.name),pill(okay?"正常":"检查失败",okay?"green":"red"),
   esc(detail.elapsed_ms!==undefined?detail.elapsed_ms+" 毫秒":detail.free_mb!==undefined?"剩余 "+detail.free_mb+" MB":detail.running_tasks!==undefined?detail.running_tasks+" 个运行任务":detail.worker_count!==undefined?detail.worker_count+" 个工作器":"—"),
   esc(okay?"—":"连续失败 "+probe.failures+" 次"),esc(monitorStamp(probe.checked_at))];
 });
 const rows=data.incidents.map(row=>{
  const open=monitorOpen===row.id,[state,color]=incidentStates[row.state]||[row.state,"light"];
  return '<li class="monitor-incident"><button type="button" class="monitor-incident-head" data-action="monitor-toggle" data-id="'+row.id+'" aria-expanded="'+open+'">'+
   '<span class="monitor-incident-title"><strong>'+esc(row.title)+'</strong><span class="muted">'+esc(monitorNames[row.component]||row.component)+' · '+esc(row.code)+'</span></span>'+pill(state,color)+
   '<span class="monitor-occurrences">'+row.count+' 次</span><time>'+esc(monitorStamp(row.last_seen))+'</time><span class="log-chevron">'+ic("chevron")+'</span></button>'+
   (open?monitoringDetail(row):"")+'</li>';
 }).join("");
 return heading+(monitorError?notice(esc(monitorError),"block"):"")+
  '<section class="card pad monitor-overview" aria-label="监控状态"><div class="section-head"><h2>系统状态</h2>'+status+'</div>'+
  paragraph(active+" 项未处理异常 · "+(data.counts.resolved||0)+" 项已处理 / 恢复 · 最近检查 "+monitorStamp(data.heartbeat.at))+
  (data.monitor_status!=="running"?notice("监控服务尚未运行或心跳已中断，请联系系统维护人员检查。已有异常记录仍可查看。","warn"):"")+
  (data.probes.length?table(["检查对象","状态","检查结果","连续失败","最近检查"],probes,"系统依赖检查"):paragraph("监控启动后将展示依赖检查结果。"))+
  paragraph("异常覆盖全部组织，仅管理员可见。"+(data.monitor_status!=="running"?"监控恢复后才能继续诊断和复查。":
    data.repair_enabled?"已开启自动修复。"+(data.code_repair_enabled?"Agent 会在隔离环境中验证支持的代码修复，展开异常可查看差异和测试结果。":"当前仅修复服务和工作器故障。"):
    data.ai_enabled?"已开启智能诊断，自动修复未启用。":"当前仅执行规则检查。"))+'</section>'+
  '<section class="card pad monitor-events"><div class="section-head"><h2>异常与告警</h2>'+menu("monitor-state","记录范围",[["active","未处理"],["resolved","已处理 / 恢复"],["all","全部记录"]],monitorState)+'</div>'+
  (rows?'<ul class="monitor-incident-list">'+rows+'</ul>':paragraph(monitorState==="active"?"当前没有待处理异常。监控会持续检查，发现异常后将在这里提示。":"当前范围没有异常记录。"))+
  (data.pending_notifications?paragraph("有 "+data.pending_notifications+" 条通知等待投递，通道恢复后会自动重试。"):'')+'</section>';
}

function accountsPage(){
 const options=Object.entries(roles).map(([role,[name]])=>[role,name]);
 const rows=data.accounts.map(account=>[
  esc(account.name),esc(account.id),esc(roles[account.role][0]),pill(account.active?"有效":"已停用",account.active?"green":"light"),
  account.id===user.id?'<span class="muted">当前账号</span>':buttonLink("维护","account-edit",esc(account.id))
 ]);
 return title("组织账号","管理本组织的工作台角色和登录状态。")+'<div class="grid"><section class="card pad"><h2>账号列表</h2>'+
  table(["姓名","账号","角色","状态","操作"],rows)+'</section><section class="card pad"><h2>新增账号</h2><form id="account-add">'+
  inputValue("new-account","账号","","maxlength=64 required")+
  inputValue("account-name","姓名","","maxlength=80 required")+
  menu("account-role","角色",options,"requester")+
  inputValue("account-password","初始密码","","type=password autocomplete=new-password minlength=12 maxlength=128 aria-describedby=account-password-hint required")+
  '<p id="account-password-hint" class="field-hint">密码长度为 12–128 个字符。</p>'+
  '<div class="actions"><button class="btn primary" type="submit">创建账号</button></div></form></section></div>';
}

async function mutateTask(action,id,body={}){
 const fromList=view==="tasks"&&!selected;
 await api("/api/tasks/"+encodeURIComponent(id)+"/action/"+action,body);
 await refresh({render:false});closeDialog();
 await openPage("tasks",!fromList&&data.tasks.some(t=>t.id===id)?id:"");
}
async function reviewAction(action,body){
 const id=selected;
 const stage=current()?.stage;
 const result=await api("/api/tasks/"+encodeURIComponent(id)+"/review/"+action,{...body,stage});
 await refresh({render:false});
 await openPage("review",id);
 flash({approve:result.state==="pending"?"直属领导已通过，转交财务审批。":
  stage?"两级审批通过，已通知需求人并交采购办理。":"正式报告已锁定。",
  return:"已退回并通知需求人。",rerun:"已安排重分析。",clear:"已记录风险解除依据。"}[action]);
}
document.addEventListener("click",event=>{
 const el=event.target.closest("[data-action]");if(!el)return;
 const action=el.dataset.action,id=el.dataset.id;
 if(action==="pause-upload"){$("#markdown-upload-form")?.uploadAbort?.abort();return;}
 if(action==="close-dialog"){closeDialog();return;}
 if(!user)return;
 if(action==="show-sidebar"){
  setSidebarHidden(false);return;
 }
 if(action==="toggle-sidebar"){
  setSidebarHidden(!sidebarHidden);return;
 }
 if(action==="nav"){openPage(id);return;}
 if(action==="agent-select"||action==="agent-follow"){
  const task=view==="tasks"?current():null,index=action==="agent-follow"?null:Number(id);
  if(task&&(index===null||Number.isInteger(index)&&index>=0&&index<5))selectAgent(task,index);
  return;
 }
 if(action==="monitor-refresh"){perform(el,()=>loadMonitoring());return;}
 if(action==="monitor-toggle"){
  const closing=monitorOpen===id;
  monitorOpen=closing?"":id;monitorDetail=null;
  if(closing)closeInlinePanel(el,draw);
  else {draw();perform(null,()=>loadMonitoring());}
  return;
 }
 if(["monitor-acknowledge","monitor-resolve","monitor-diagnose"].includes(action)){
  perform(el,async()=>{
   await api("/api/monitoring/incidents/"+encodeURIComponent(id)+"/actions",{action:action.slice(8)});
   await loadMonitoring();flash(action==="monitor-diagnose"?"已加入诊断队列。":"已更新异常处理状态。");
  });return;
 }
 if(action==="log-toggle"){
  const closing=logOpen===id;logOpen=closing?"":id;
  if(closing)closeInlinePanel(el,draw);else draw();return;
 }
 if(action==="log-refresh"){
  const query=$("#log-query"),trace=$("#log-trace");
  if(query)logQuery=query.value.trim();
  if(trace)logTrace=trace.value.trim();
  logOpen="";perform(el,loadLogs);return;
 }
 if(action==="log-clear"){
  logLevel=logDomain="all";logQuery=logTrace=logOpen="";
  perform(el,loadLogs);return;
 }
 if(action==="log-trace"){logTrace=id;logOpen="";perform(el,loadLogs);return;}
 if(action==="retry-spec-reference"){
  const task=current();
  if(task?.clarificationRevision)loadSpecificationReferences(task,true);
  return;
 }
 if(action==="use-spec-reference"){
  const task=current(),form=$("#supplement");
  if(!task?.clarificationRevision||!form||busy)return;
  const entry=clarificationEntry(task),step=entry.steps[entry.step];
  const option=entry.reference?.options[Number(id)];
  if(step.kind!=="spec"||!option)return;
  const field=form.elements.namedItem("spec-"+option.line);
  if(!field)return;
  field.value=option.spec.slice(0,field.maxLength);
  field.setCustomValidity("");
  entry.values.set(field.name,field.value);
  if(step.lines.length===1)form.requestSubmit();
  else field.focus();
  return;
 }
 if(action==="clarification-back"){
  const task=current();
  if(!task?.clarificationRevision||busy)return;
  const entry=clarificationEntry(task);
  if(entry.step)showClarificationStep(task,entry,entry.step-1);
  return;
 }
 if(action==="sample"){
  draft=sampleText;$("#raw").value=draft;$("#raw").focus();return;
 }
 if(action==="select-task"){openPage("tasks",id);return;}
 if(action==="open-report"){openPage("report",id);return;}
 if(action==="open-review"){openPage("review",id);return;}
 if(action==="open-purchase"){openPage("purchase",id);return;}
 if(action==="purchase-claim"){
  const t=current();if(!t?.purchase)return;
  perform(el,async()=>{
   await api("/api/tasks/"+encodeURIComponent(t.id)+"/purchase/claim",{revision:t.purchase.revision,idempotency_key:crypto.randomUUID()});
   await refresh({render:false});draw();flash("已认领采购任务。");
  });return;
 }
 if(action==="remind"){
  const t=data.tasks.find(row=>row.id===id);if(!t?.canRemind)return;
  dialog("催审",paragraph(taskNumber(t)+" · "+taskName(t)+" · "+approvalLabels[t.stage])+
   '<form id="approval-reminder" data-task="'+esc(t.id)+'" data-stage="'+esc(t.stage)+'" data-version="'+esc(t.approvalVersion)+'">'+
   '<div class="field"><label for="reminder-reason">催审原因（选填）</label><textarea id="reminder-reason" name="reason" maxlength="800" placeholder="说明希望尽快审批的原因"></textarea></div>'+
   '<div class="actions">'+btn("取消","close-dialog")+'<button type="submit" class="btn primary">发送催审</button></div></form>');
  return;
 }
 if(action==="history-report"){
  const [task,version]=id.split(":");openPage("report",task,Number(version));return;
 }
 if(action==="history-remove"||action==="mail-remove"){
  const history=action==="history-remove";
  const [taskId,version]=history?id.split(":"):[];
  const path=history?"/api/history/"+encodeURIComponent(taskId)+"/"+encodeURIComponent(version):"/api/inbox/"+encodeURIComponent(id);
  perform(el,async()=>{
   await api(path,{confirmed:true},"DELETE");
   if(!history){forgetDeletedMail([id]);draw();}
   await refresh({render:false});closeDialog();draw();flash(history?"历史版本已移除。":"站内信已删除。");
  });return;
 }
 if(action==="reload-report"){perform(el,fetchReport);return;}
 if(action==="delete-task"||action==="task-delete-selected"){
  const batch=action==="task-delete-selected";
  const ids=batch?[...selectedTasks]:[id];
  const owned=new Set(data.tasks.filter(t=>t.owner===user.id).map(t=>t.id));
  if(!ids.length||ids.some(id=>!owned.has(id))||busy)return;
  perform(el,async()=>{
   if(batch){
    const result=await api("/api/tasks/bulk-delete",{ids});
    await refresh({render:false});await openPage("tasks");
    flash("已删除 "+result.removed+" 条采购申请。");
   }else{
    await mutateTask("delete",id);
    flash("已删除采购申请。");
   }
  }).then(()=>{
   if(view==="tasks"&&document.activeElement===document.body){
    (el.isConnected?el:$("#app [data-action=select-task]")||$("#app [data-action=nav][data-id=new]"))?.focus({preventScroll:true});
   }
  });
  return;
 }
 if(action==="cancel-task"||action==="confirm-task-cancel"){
  const task=data.tasks.find(t=>t.id===id&&t.owner===user.id);
  if(!task||!["running","clarify"].includes(task.state)||busy)return;
  if(action==="cancel-task"){
   dialog("确认取消申请？",paragraph(taskNumber(task)+" · "+taskName(task))+
    paragraph("停止当前分析。已经送审的历史版本会保留。")+'<div class="actions">'+
    btn("返回","close-dialog")+btn("确认取消申请","confirm-task-cancel","danger",esc(task.id))+'</div>');
  }else perform(el,async()=>{await mutateTask("cancel",task.id);flash("采购任务已取消。");});
  return;
 }
 if(action==="withdraw-task"){
  const task=current();if(!task||task.state!=="pending")return;
  dialog("确认撤回申请？",paragraph(taskNumber(task)+" · "+taskName(task))+
   paragraph("关闭当前复核待办。旧报告保留，修订后可重新提交。")+'<div class="actions">'+
   btn("返回","close-dialog")+btn("确认撤回申请","confirm-withdraw","danger",task.id)+'</div>');
  return;
 }
 if(action==="confirm-withdraw"||action==="retry"){
  const t=current();if(!t)return;
  if(action==="confirm-withdraw"&&t.id!==id)return;
  perform(el,()=>mutateTask(action==="retry"?"retry":"withdraw",t.id,{version:latest(t)?.n}));return;
 }
 if(action==="kb-collection"){kbCollection=id;kindFilter=statusFilter="all";kbQuery="";kbPage=0;draw();return;}
 if(action==="kb-page"){kbPage=Number(id);draw();return;}
 if(action==="kb-add"){if(user.role==="procurement")openMarkdownUpload();return;}
 if(action==="kb-add-category"){
  if(user.role==="procurement")dialog("新增知识库分类",'<form id="kb-category-form">'+
   '<div class="kb-metadata">'+inputValue("kb-category-group","分类分组","办公用品",'maxlength="40"')+
   inputValue("kb-category-name","分类名称","",'maxlength="40" required')+'</div>'+
   '<p class="error mini dialog-error" role="alert"></p><div class="actions"><button type="submit" class="btn primary">保存分类</button>'+
   btn("取消","close-dialog")+'</div></form>');
  return;
 }
 if(action==="account-edit"){
  const account=data.accounts.find(a=>a.id===id);if(!account)return;
  const options=Object.entries(roles).map(([role,[name]])=>[role,name]);
  dialog("维护组织账号",'<form id="account-edit" data-account="'+esc(account.id)+'">'+paragraph(account.name+" · "+account.id)+
   menu("maintained-role","角色",options,account.role)+
   menu("maintained-state","状态",[["on","有效"],["off","停用"]],account.active?"on":"off")+
   paragraph("停用或移除复核角色时，当前待办会回到待分配队列。")+
   '<div class="actions"><button type="submit" class="btn primary">保存账号</button>'+btn("取消","close-dialog")+'</div></form>');return;
 }
 if(action==='kb-delete-category'){
  if(user.role!=='procurement')return;
  perform(el,async()=>{
   const path='/api/knowledge/categories/'+encodeURIComponent(id);
   const preview=await api(path+'/deletion-preview');
   const result=await api(path,{revision:preview.revision,categoryName:preview.category.name,documentCount:preview.count},'DELETE');
   kbCollection='';kindFilter=statusFilter='all';kbQuery='';kbPage=0;
   await refresh({render:false});draw();flash('已删除分类及 '+result.removed+' 条资料。');
  });return;
 }
 if(action.startsWith("kb-")){
  const doc=data.kb.find(d=>d.id===id);if(!doc)return;
  if(action==="kb-detail"){showDoc(doc);return;}
  if(user.role!=="procurement")return;
  if(action==="kb-remove"){
   perform(el,async()=>{
    await api("/api/knowledge/"+encodeURIComponent(doc.id)+"?rev="+doc.rev,undefined,"DELETE");
    closeDialog();await refresh({render:false});draw();flash("资料已删除。");
   });return;
  }
  if(action==="kb-edit")editDoc(doc);
  if(action==="kb-toggle")perform(el,async()=>{
   await api("/api/knowledge/"+doc.id+"/state",{rev:doc.rev,active:!doc.active});
   await refresh();flash(doc.active?"资料已归档。":"资料已启用。");
  });
  return;
 }
 if(action==="mail-filter"){mailFilter=id;draw();return;}
 if(action==="mail-delete-read"||action==="mail-delete-selected"){
  const all=action==="mail-delete-read",ids=all?data.mail.filter(message=>message.readAt).map(message=>message.id):[...selectedMail];
  if(!all&&!ids.length)return;
  perform(el,async()=>{
   const result=await api("/api/inbox/read",{confirmed:true,mode:all?"all_read":"selected",ids:all?[]:ids},"DELETE");
   forgetDeletedMail(result.ids||ids);draw();
   selectedMail.clear();
   await refresh({render:false});
   if(!data.mail.some(m=>m.id===openedMail))openedMail="";
   draw();flash("已删除 "+result.removed+" 条已读消息。");
  });return;
 }
 if(action==="mail-all"||action==="read-mail"){
  perform(el,async()=>{
   await api("/api/inbox/read",action==="mail-all"?{all:true}:{id});
   if(action==="read-mail")openedMail=id;
   await refresh({render:false});draw();
  });return;
 }
 if(action==="mail-open"){
  const m=data.mail.find(m=>m.id===id);
  const target=m&&reopenMessage(m);
  if(target)openPage(...target.slice(0,3));return;
 }
 if(action==="logout"){
  perform(el,async()=>{
   await api("/api/logout",{});clearSession();
   ($("#demo-account")||$("#account")).focus();
  });
 }
});

document.addEventListener("input",event=>{
 if(event.target.form?.id==="supplement"&&current()?.clarificationRevision){
  event.target.setCustomValidity("");
  clarificationEntry(current()).values.set(event.target.name,event.target.value);
 }
 if(event.target.id==="account"&&$("#demo-account")){
  demoPasswordRequest++;
  const value=event.target.value.trim();
  const password=$("#password");
  if(password.dataset.demoAccount&&password.dataset.demoAccount!==value){
   password.value="";
   delete password.dataset.demoAccount;
  }
  $("#demo-account").value=demoAccounts.some(account=>account.id===value)?value:"";
 }
 if(event.target.id==="password"){
  demoPasswordRequest++;
  delete event.target.dataset.demoAccount;
 }
 if(event.target.id==="kb-search"){
  kbQuery=event.target.value.trim();kbPage=0;$("#kb-results").innerHTML=kbRows();
  fitLimitedTables();
 }
 if(event.target.id==="log-query")logQuery=event.target.value.trim();
 if(event.target.id==="log-trace")logTrace=event.target.value.trim();
 if(event.target.id==="raw")draft=event.target.value;
});
document.addEventListener("change",event=>{
 const taskSelection=event.target.dataset.taskSelect;
 if(taskSelection||event.target.id==="task-select-all"){
  if(taskSelection){
   if(event.target.checked)selectedTasks.add(taskSelection);
   else selectedTasks.delete(taskSelection);
  }else{
   selectedTasks.clear();
   if(event.target.checked)data.tasks.forEach(t=>selectedTasks.add(t.id));
  }
  syncTaskSelection();return;
 }
 if(event.target.matches('[data-mail-select]')||event.target.id==="mail-select-all"){
  const input=event.target;
  const ids=input.id==="mail-select-all"?visibleMail().filter(m=>m.readAt).map(m=>m.id):
   data.mail.filter(m=>m.id===input.dataset.mailSelect&&m.readAt).map(m=>m.id);
  ids.forEach(id=>{if(input.checked)selectedMail.add(id);else selectedMail.delete(id);});
  document.querySelectorAll('[data-mail-select]').forEach(box=>{box.checked=selectedMail.has(box.dataset.mailSelect);});
  syncMailSelection();return;
 }
 const {id,value,checked}=event.target;
 if(id==="monitor-state"){monitorState=value;monitorOpen="";monitorDetail=null;perform(null,()=>loadMonitoring());return;}
 if(id==="demo-account")fillDemoPassword(value);
 if(id==="log-level"){logLevel=value;logOpen="";perform(null,loadLogs);return;}
 if(id==="log-domain"){logDomain=value;logOpen="";perform(null,loadLogs);return;}
 if(id==="request-collection")draftCollection=value;
 if(id==="order-supplier"){
  const supplier=current()?.purchase?.supplier_options?.find(c=>c.id===value);
  for(const line of current()?.input.lines||[]){
   const field=$("#order-price-"+line.id);if(field)field.value=supplier?.prices?.[line.id]??"";
  }
 }
 if(id==="kb-kind-select"){kindFilter=value;kbPage=0;draw();}
 if(id==="kb-status"){statusFilter=value;kbPage=0;draw();}
 if(id==="md-collection"){$("#md-new-category").hidden=value!=="__new__";$("#md-category-hint").hidden=value!=="__new__";}
 if(id==="approval-requester"){
  $("#approval-leader").value=data.approvalConfig.find(r=>r.stage==="leader"&&r.scope===value)?.assignee||"";
 }
 if(id==="kb-type"){
  $("#kb-form").dataset.kind=value;
  $("#kb-metadata").innerHTML=renderMetadata(value);
  $("#quote-pending-note").hidden=true;
  syncPriceRequirements($("#kb-form"));
 }
 if(id==="meta-verification")syncPriceRequirements($("#kb-form"));
 if(id==="checked")$("#approve").disabled=!checked||Boolean(latest(current())?.blocking);
});

document.addEventListener("submit",event=>{
 const form=event.target;
 event.preventDefault();
 const fields=new FormData(form), read=key=>String(fields.get(key)??"").trim();
 const button=event.submitter;
 if(form.id==="login-form"){
  perform(button,async()=>{
   try{
    const identity=await api("/api/login",{account:read("account"),password:read("password")});
    user=identity;loginFeedback="";resumeUploadWatchers();
    await refresh({render:false});
    await openPage(roles[user.role][2]);$("#profile").focus();
   }catch(error){
    if(user){clearSession();}
    $("#login-error").textContent=error.message==="Failed to fetch"?"无法连接采购服务。":error.message;
   }
  });return;
 }
 if(!user)return;
 if(form.id==="approval-reminder"){
  const {task,stage,version}=form.dataset;
  perform(button,async()=>{
   await api("/api/tasks/"+encodeURIComponent(task)+"/remind",{version:Number(version),stage,reason:read("reason")});
   closeDialog();await refresh({render:false});draw();flash("已提醒当前审批人。");
  });return;
 }
 if(form.id==="request"){
  const raw=read("raw"),collection=read("request-collection");if(!raw)return;
  const signature=JSON.stringify([raw,collection]);
  if(!submissionKey||submittedDraft!==signature){
   submissionKey=globalThis.crypto.randomUUID?.()||Array.from(globalThis.crypto.getRandomValues(new Uint32Array(4))).join("-");
   submittedDraft=signature;
  }
  perform(button,async()=>{
   const result=await api("/api/tasks",{raw,collection:collection||null,idempotency_key:submissionKey});
   draft=draftCollection=submissionKey=submittedDraft="";
   if($("#raw"))$("#raw").value="";
   await refresh({render:false});
   await openPage("tasks",result.id);
  });return;
 }
 if(form.id==="supplement"){
  const task=current();
  if(!task?.clarificationRevision||busy)return;
  const entry=clarificationEntry(task);
  for(const [name] of fields){
   const value=read(name);
   const message=!value&&name!=="budget"?"请填写此项。":name.startsWith("quantity-")&&Number(value)<=0?"请输入大于 0 的数量。":"";
   if(message){const field=form.elements.namedItem(name);field.setCustomValidity(message);field.reportValidity();return;}
   entry.values.set(name,value);
  }
  if(entry.step<entry.steps.length-1){showClarificationStep(task,entry,entry.step+1);return;}
  const labels={spec:"关键规格",quantity:"采购数量",delivery:"交付时间"};
  const raw=entry.steps.flatMap(({kind,lines})=>{
   if(kind==="note")return [entry.values.get("note")];
   if(kind==="budget"){
    const budget=entry.values.get("budget");
    return budget&&budget!==entry.originalBudget?[`总预算：${budget}`]:[];
   }
   return lines.map(line=>{
    const value=entry.values.get(kind+"-"+line.id).replace(/\s*\r?\n\s*/g,"，");
    const unit=kind==="quantity"?" "+entry.values.get("unit-"+line.id):"";
    return `明细 ${line.id}（${line.name}） · ${labels[kind]}：${value}${unit}`;
   });
  }).join("\n");
  if(raw.length>1500){flash("补充说明超过 1500 字，请返回上一步精简内容。");return;}
  perform(button,()=>mutateTask("supplement",task.id,{raw}));return;
 }
 if(form.id==="resubmit"){
  if(current())perform(button,()=>mutateTask("resubmit",selected,{raw:read("raw")}));
  return;
 }
 if(form.id==="review-form"){
  if(!current()?.canReview)return;
  const action=button?.value, reason=read("reason");
  if(!action)return;
  if(action!=="approve"&&!reason){flash("请填写复核意见。");$("#review-reason").focus();return;}
  if(action==="return"&&!read("reason_code")){flash("请选择退回原因。");$("#reason_code").focus();return;}
  perform(button,()=>reviewAction(action,{version:latest(current()).n,checked:fields.has("checked"),reason,
   reason_code:read("reason_code"),from:Number(read("from"))}));return;
 }
 if(form.id==="clear-risk"){
  perform(button,()=>reviewAction("clear",{version:latest(current()).n,risk:read("risk"),evidence:read("clear-proof"),reason:read("reason")}));
  return;
 }
 if(["purchase-progress","purchase-question","purchase-reply"].includes(form.id)){
  const t=current();if(!t?.purchase)return;
  const action=form.id.slice("purchase-".length), subject=read("purchase-subject");
  perform(button,async()=>{
   const payload={note:read("note"),status:read("purchase-status"),subject:subject?Number(subject):null,revision:t.purchase.revision,
    idempotency_key:form.dataset.submissionKey||(form.dataset.submissionKey=crypto.randomUUID())};
   if(payload.status==="ordered"||(["received","completed"].includes(payload.status)&&!t.purchase.order?.number))payload.order={supplier_id:read("order-supplier"),number:read("order-number"),contract_reference:read("order-contract"),ordered_on:read("order-original-date"),
    expected_on:read("order-expected"),selection_reason:read("order-reason"),items:t.input.lines.map(line=>({line:line.id,quantity:line.quantity,unit_price:Number(read("order-price-"+line.id))}))};
   if(payload.status==="received"||(payload.status==="completed"&&!t.purchase.order?.number))Object.assign(payload,{received_on:read("received-on"),receipt_note:read("receipt-note")});
   if(payload.status==="completed")Object.assign(payload,{accepted_on:read("accepted-on"),acceptance:read("acceptance")});
   const signature=JSON.stringify({...payload,idempotency_key:null});
   if(form.dataset.signature&&form.dataset.signature!==signature)payload.idempotency_key=form.dataset.submissionKey=crypto.randomUUID();
   form.dataset.signature=signature;
   await api("/api/tasks/"+encodeURIComponent(t.id)+"/purchase/"+action,payload);
   await refresh({render:false});draw();flash({progress:"采购进度已更新。",question:"已向采购部门发送追问。",reply:"已回复需求人。"}[action]);
  });return;
 }
 if(form.id==="approval-leader-form"||form.id==="approval-finance-form"){
  const leader=form.id==="approval-leader-form";
  const scope=leader?read("approval-requester"):"*";
  if(!scope){flash("请先创建需求人账号。");return;}
  perform(button,async()=>{
   await api("/api/approval-settings",{stage:leader?"leader":"finance",scope,
    account:read(leader?"approval-leader":"approval-finance")||null},"PUT");
   await refresh({render:false});draw();flash("审批配置已保存。");
  });return;
 }
 if(form.id==="kb-category-form"){
  perform(button,async()=>{
   try{
    const category=await api("/api/knowledge/categories",{name:read("kb-category-name"),
     group:read("kb-category-group")});
    kbCollection=category.id;kindFilter=statusFilter="all";kbQuery="";kbPage=0;
    await refresh({render:false});closeDialog();draw();flash("分类已新增，加入启用的共享资料后其他账号即可查看。");
   }catch(error){
    if(error.status===401)handle(error);
    else form.querySelector(".dialog-error").textContent=error.message;
   }
  });return;
 }
 if(form.id==="markdown-upload-form"){
  const category=read("md-collection"), file=form.uploadFile, status=form.querySelector(".upload-status");
  const errorBox=form.querySelector(".dialog-error");
  if(category==="__new__"&&!read("md-category")){errorBox.textContent="请输入新分类名称。";return;}
  if(!file){errorBox.textContent="请选择知识库文件。";return;}
  if(form.uploading)return;
  const options={split_method:read("kb-split-method")};
  if(category==="__new__"){
   options.category_name=read("md-category");options.group_name=read("md-group")||"办公用品";
  }else options.category_id=category;
  form.uploading=true;form.classList.add("is-uploading");form.uploadAbort=new AbortController();errorBox.textContent="";
  const controls=Array.from(form.querySelectorAll("input,select,button"));
  controls.forEach(control=>{control.disabled=true;});
  const pause=form.querySelector('.kb-upload-actions [data-action="close-dialog"]');
  pause.disabled=false;pause.dataset.action="pause-upload";pause.textContent="暂停上传";
  const preventClose=event=>event.preventDefault();detail().addEventListener("cancel",preventClose);
  void (async()=>{
   let submitted=false;
   try{
    status.textContent="正在准备上传，可随时暂停…";
    const {job,key}=await transferKnowledgeFile(file,options,form);
    submitted=true;
    button.textContent="后台处理中…";
    form.querySelectorAll('[data-action="close-dialog"],.kb-upload-close').forEach(control=>{control.disabled=false;});
    pause.dataset.action="close-dialog";pause.textContent="关闭，后台继续";pause.disabled=false;
    void watchUpload(job,key,form);
   }catch(error){
    status.textContent=error.name==="AbortError"||form.uploadAbort.signal.aborted?"上传已暂停，已完成分片保留 24 小时。":"";
    if(error.status===401)handle(error);
    else errorBox.textContent=error.name==="AbortError"||form.uploadAbort.signal.aborted?"":error.message;
    button.textContent="继续上传";
   }finally{
    detail().removeEventListener("cancel",preventClose);
    if(!submitted){
     form.uploading=false;form.classList.remove("is-uploading");controls.forEach(control=>{control.disabled=false;});
     pause.dataset.action="close-dialog";pause.textContent="关闭";
    }
   }
  })();return;
 }

 if(form.id==="kb-form"){
  const {doc,kind}=form.dataset;
  const base={kind,collection:read("kb-collection"),title:read("kb-title"),tags:read("kb-tags"),date:read("kb-date"),source:read("kb-source"),body:read("kb-body"),
   visibility:read("kb-visibility"),model_allowed:fields.has("kb-model"),split_method:data.kb.find(item=>item.id===doc)?.split_method||"current",metadata:{}};
  for(const [name,,type=""] of metadataFields[kind]){
   const key="meta-"+name,text=read(key);
   if(type==="check")base.metadata[name]=fields.has(key);
   else if(text)base.metadata[name]=name==="tax_included"?text==="yes":
    (type.includes("number")||type.includes("integer"))?Number(text):text;
  }
  if(kind==="supplier"){
   const evidence={issued_on:read("score-issued")||null,finance_period:read("score-period")||null};
   for(const [key,label] of scoreChecks){
    const reference=read("score-ref-"+key),verified_on=read("score-date-"+key);
    if(Boolean(reference)!==Boolean(verified_on)){form.querySelector(".dialog-error").textContent=label+"核验凭证和日期须同时填写。";return;}
    evidence[key]=reference?{reference,verified_on}:null;
   }
   base.metadata.scoring_evidence=evidence;
  }
  if(doc)base.rev=data.kb.find(d=>d.id===doc)?.rev;
  perform(button,async()=>{
   try{
    const saved=await api("/api/knowledge"+(doc?"/"+doc:""),base,doc?"PUT":"POST");
    kbCollection=kbSection(base);kindFilter="all";kbQuery="";statusFilter="all";kbPage=0;closeDialog();await refresh({render:false});draw();flash(saved.verification_reset?.length?"资料已保存。变更内容涉及原核验凭证，相关项已转为待核验。":"资料已保存。");
   }catch(error){
    if(error.status===401)handle(error);
    else form.querySelector(".dialog-error").textContent=error.message;
   }
  });return;
 }
 if(form.dataset.assignment){
  perform(button,async()=>{
   await api("/api/tasks/"+form.dataset.assignment+"/assignment",{version:Number(form.dataset.version),account:read("account")});
   await refresh();flash("已分配并通知复核人。");
  });return;
 }
 if(form.id==="routing-form"){
  perform(button,async()=>{
   await api("/api/routing",{category:read("routing-category"),account:read("reviewer-account")||null},"PUT");
   await refresh({render:false});draw();flash("规则已保存。");
  });
 }
 if(form.id==="account-add"||form.id==="account-edit"){
  perform(button,async()=>{
   if(form.id==="account-add"){
    await api("/api/accounts",{account:read("new-account"),name:read("account-name"),role:read("account-role"),password:String(fields.get("account-password"))});
   }else{
    await api("/api/accounts/"+encodeURIComponent(form.dataset.account),{role:read("maintained-role"),active:read("maintained-state")==="on"},"PATCH");
   }
   closeDialog();await refresh({render:false});draw();flash("组织账号已保存。");
  });
 }
});

document.querySelectorAll("[data-icon]").forEach(el=>{el.innerHTML=ic(el.dataset.icon);});
async function bootstrap(){
 const demo=api("/api/demo-accounts").catch(()=>[]);
 try{
  user=await api("/api/session");resumeUploadWatchers();
  await refresh({render:false});
  await openPage(roles[user.role][2]);
 }catch(error){
  if(error.status!==401)loginFeedback="当前无法连接采购服务。";
  user=null;
 }finally{
  demoAccounts=await demo;
  offlineDemo=demoAccounts.some(account=>account.offline);
  if(offlineDemo){
   document.title="离线演示 · 智能采购工作台";
   $(".version small").textContent="离线演示 · 模拟数据";
   $("#breadcrumb-home").textContent="离线演示";
  }
  starting=false;$("#loading-screen").hidden=true;draw();ready=true;
 }
}

async function syncWorkbench(){
 if(!ready||!user||busy||detail().open)return;
 // Polling must not replace the active form or reset the applicant's caret.
 if(document.activeElement?.closest("form"))return;
 const old=current(), oldReport=selectedVersion();
 try{
  await refresh({render:!['logs','monitoring'].includes(view)});
  if(user.role==="admin"&&Date.now()-monitorUpdated>(view==="monitoring"?15000:30000))await loadMonitoring(view==="monitoring");
  const currentReport=selectedVersion();
  if((view==="review"||view==="report")&&currentReport&&
     (!reportCache||old?.id!==current()?.id||oldReport?.n!==currentReport.n||oldReport?.state!==currentReport.state||oldReport?.blocking!==currentReport.blocking)){
   await fetchReport();
  }
 }catch(error){if(error.status===401)handle(error);}
}
setInterval(syncWorkbench,2400);
setInterval(()=>{
 for(const element of document.querySelectorAll("[data-approval-deadline]")){
  const remaining=approvalRemaining(Number(element.dataset.approvalDeadline));
  if(element.textContent!==remaining)element.textContent=remaining;
 }
},1000);
window.addEventListener("resize",fitLimitedTables);
document.addEventListener("visibilitychange",()=>{if(!document.hidden)syncWorkbench();});
bootstrap();
