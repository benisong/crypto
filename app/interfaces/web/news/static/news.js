(function(){
"use strict";
var STATE={mode:localStorage.getItem("crypto_strategy_mode")||"4h",doc:null,version:0,plan:null,trades:{},articles:{},calcSeq:0,aiManual:{},planAi:null};
function $(id){return document.getElementById(id);}
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function fmtPrice(v){if(v==null||isNaN(v))return "—";var n=Number(v);if(n>=1000)return "$"+n.toLocaleString("en-US",{maximumFractionDigits:2});if(n>=1)return "$"+n.toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:3});return "$"+n.toPrecision(4);}
function fmtN(v,d){if(v==null||isNaN(v))return "—";return Number(v).toFixed(d==null?2:d);}
function fmtTime(iso){if(!iso)return "";var m=String(iso).match(/T(\d{2}:\d{2})/);return m?m[1]:"";}
function dirInfo(d){if(d==="bullish"||d==="long")return {c:"bull",l:"多头"};if(d==="bearish"||d==="short")return {c:"bear",l:"空头"};return {c:"neut",l:"震荡"};}
function block(mode){var d=STATE.doc||{};var s=d.strategies||{};var b=s[mode]||{};if(!b.signals&&mode==="4h"){b={signals:d.signals||{},ai_analyses:d.ai_analyses||{},ai_status:{}};}return b;}
function activeSignals(){return block(STATE.mode).signals||{};}
function getPrice(sig){if(!sig)return null;if(sig.realtime&&sig.realtime.price!=null)return sig.realtime.price;if(sig.timing_1h&&sig.timing_1h.close!=null)return sig.timing_1h.close;if(sig.current_price!=null)return sig.current_price;return null;}
function aiStatusText(st){return {pending:"AI 排队中",running:"AI 分析中",done:"AI 已完成",error:"AI 失败",skipped:"AI 跳过"}[st]||"";}

function renderSignals(){
  var sigs=activeSignals(),syms=Object.keys(sigs);
  var title=$("signalsTitle");
  title.innerHTML="📈 "+(STATE.mode==="1h"?"1H 短线":"4H 波段")+"信号"+(STATE.doc&&STATE.doc.quick_refreshed_at?' <span class="pill" style="font-size:10px">快速刷新 '+esc(fmtTime(STATE.doc.quick_refreshed_at))+' · AI 基于旧信号</span>':"")+'<span class="line"></span>';
  if(!syms.length){$("signalCards").innerHTML='<div class="card msg">暂无信号数据，请点击刷新触发流水线。</div>';return;}
  var blockObj=block(STATE.mode),ai=blockObj.ai_analyses||{},aiSt=blockObj.ai_status||{};
  $("signalCards").innerHTML=syms.map(function(sym){
    var s=sigs[sym]||{};
    if(s.error){
      return '<div class="card sig"><div class="head"><div class="sym">'+esc(sym)+'</div><span class="badge neut">不可用</span></div><div class="errbox">'+esc(s.status==="stale_data"||s.status==="no_realtime"?s.error:"数据异常："+s.error)+'</div></div>';
    }
    var d=s.direction||s.direction_4h||{},t=s.timing_1h||{},rl=s.risk_levels||{},rt=s.realtime||{},dv=s.derivatives||{};
    var di=dirInfo(d.direction),price=getPrice(s);
    var reasons=(d.reasons||[]).concat(s.warnings||[]);
    if(s.conflict_reason)reasons.push(s.conflict_reason);
    var html='<div class="card sig">'
      +'<div class="head"><div><span class="sym">'+esc(sym)+'</span><span class="badge '+di.c+'">'+di.l+'</span>'+(s.trend_conflict?'<span class="badge bear">趋势冲突</span>':'')+'</div><span class="price">'+fmtPrice(price)+'</span></div>'
      +'<div class="row">'
      +'<div class="kv"><div class="k">ADX</div><div class="v">'+fmtN(d.adx,1)+'</div></div>'
      +'<div class="kv"><div class="k">RSI(1H)</div><div class="v">'+fmtN(t.rsi,1)+'</div></div>'
      +'<div class="kv"><div class="k">趋势强度</div><div class="v">'+esc(d.trend_strength||"—")+'</div></div>'
      +'<div class="kv"><div class="k">止损</div><div class="v" style="color:#dc2626">'+fmtPrice(rl.stop_loss)+'</div></div>'
      +'<div class="kv"><div class="k">止盈1</div><div class="v" style="color:#16a34a">'+fmtPrice(rl.take_profit_1)+'</div></div>'
      +'<div class="kv"><div class="k">止盈2</div><div class="v" style="color:#16a34a">'+fmtPrice(rl.take_profit_2)+'</div></div>'
      +'</div>';
    if(rt.price!=null){html+='<div class="msg">实时价 '+fmtPrice(rt.price)+' · 来源 '+esc(rt.exchange||"—")+' · 30m '+esc(rt.kline_range||"")+(s.data_source?' · K线 '+esc(s.data_source):"")+'</div>';}
    if(dv&&dv.available){
      var ins=dv.insights||{},insItems=ins.items||[],insSum=ins.summary||{};
      if(insItems.length){
        html+='<div class="dvbox"><div class="dvhead">衍生品解读 <span class="cnt">仅辅助参考</span></div>'
          +(insSum.text?'<div class="dvsum '+(insSum.tone||"neutral")+'">'+esc(insSum.text)+'</div>':'');
        insItems.forEach(function(it){
          html+='<div class="dvi"><div class="dvl">'+esc(it.label||"")+' <span class="dvv">'+esc(it.value||"")+'</span></div>'
            +'<div class="dvm">'+esc(it.meaning||"")+'</div>'
            +'<div class="dvr '+(it.tone||"neutral")+'">'+esc(it.reading||"")+'</div></div>';
        });
        html+='</div>';
      }
      html+='<div class="msg">原始：资金费率 '+fmtN(dv.funding_rate_pct,4)+'% · OI '+fmtN(dv.open_interest,0)+' · OI短周期 '+fmtN(dv.open_interest_change_pct,2)+'%'
        +(dv.basis_pct!=null?' · 基差 '+fmtN(dv.basis_pct,3)+'%':'')+(dv.volume_ratio!=null?' · 量比 '+fmtN(dv.volume_ratio,2):'')
        +(dv.long_short_ratio!=null?' · 多空比 '+fmtN(dv.long_short_ratio,2):'')
        +(dv.crowding_label&&dv.crowding_label!=="neutral"?' · <b>'+esc(dv.crowding_label==="short_crowded"?"空头拥挤":"多头拥挤")+'</b>':'')+'</div>';
    }
    if(!(dv&&dv.available)&&dv&&dv.disabled===undefined){html+='<div class="msg">衍生品数据不可用（测试版）</div>';}
    if(reasons.length)html+='<div class="warn">'+reasons.map(esc).join("；")+'</div>';
    if(s.derivatives_veto)html+='<div class="warn">⛔ '+esc(s.veto_reason||"衍生品否决")+'</div>';
    var st=aiSt[sym],a=ai[sym],mkey=STATE.mode+":"+sym,man=STATE.aiManual[mkey];
    if(man&&man.expires&&man.expires<=Date.now()){delete STATE.aiManual[mkey];man=null;}
    if(man&&man.loading){html+='<div class="ai"><b>AI 分析</b><br>⏳ AI 分析中，请稍候…</div>';}
    else if(man&&man.error){html+='<div class="ai"><b>AI 分析</b><br><span class="err">⚠ '+esc(man.error)+'</span></div>';}
    else if(man&&man.text){html+='<div class="ai"><b>AI 点评</b><br>'+esc(man.text)+'</div>';}
    else{
      if(st)html+='<div class="msg">'+esc(aiStatusText(st))+'</div>';
      if(a&&!a.error){html+='<div class="ai"><b>AI 点评</b><br>'+esc((a.coins&&a.coins[sym])||a.macro_and_fed||"")+'</div>';}
    }
    html+='<div class="actions" style="justify-content:flex-start"><button type="button" class="aiBtn" data-aisym="'+esc(sym)+'">🤖 AI 分析</button></div>';
    return html+'</div>';
  }).join("");
  $("signalCards").querySelectorAll("[data-aisym]").forEach(function(btn){
    btn.onclick=function(){runSymbolAi(btn.getAttribute("data-aisym"));};
  });
}

async function runSymbolAi(sym){
  var mkey=STATE.mode+":"+sym;
  STATE.aiManual[mkey]={loading:true,ts:Date.now()};
  renderSignals();
  try{
    var res=await fetch("/api/ai/analyze/symbol",{method:"POST",credentials:"include",headers:{"Content-Type":"application/json"},body:JSON.stringify({symbol:sym,mode:STATE.mode})});
    if(res.status===401){location.href="/manage-panel?next=/news";return;}
    var j=await res.json().catch(function(){return {};});
    if(!res.ok)throw new Error(j.detail||("HTTP "+res.status));
    STATE.aiManual[mkey]={text:j.text||"(AI 未返回内容)",ts:Date.now(),expires:Date.now()+600000};
  }catch(e){
    STATE.aiManual[mkey]={error:String(e.message||e),ts:Date.now(),expires:Date.now()+600000};
  }
  renderSignals();
  var entry=STATE.aiManual[mkey];
  setTimeout(function(){ if(STATE.aiManual[mkey]===entry){delete STATE.aiManual[mkey];renderSignals();} },600000);
}

function fngColor(v){return v<=25?"#dc2626":v<=45?"#f97316":v<=55?"#eab308":v<=75?"#84cc16":"#16a34a";}
function renderIntel(){
  var d=STATE.doc||{},intel=d.intelligence||{},fg=d.fear_greed||{};
  var chs=[{k:"fed_macro",l:"🏦 美联储 · 宏观"},{k:"wall_street",l:"📊 华尔街 · 机构"},{k:"crypto_giants",l:"🪙 加密巨头 · 监管"},{k:"custom",l:"📡 自定义 RSS"}];
  var html="";
  if(fg&&fg.today){
    var v=Number(fg.today.value),col=fngColor(v);
    var yv=(fg.yesterday&&fg.yesterday.value!=null)?Number(fg.yesterday.value):null;
    var delta=yv!=null?(v-yv):null;
    var dstr=delta==null?"":(delta>=0?"▲ +"+delta:"▼ "+delta);
    var dcol=delta==null?"var(--dim)":(delta>=0?"#16a34a":"#dc2626");
    html+='<div class="fng"><div class="big"><div class="val" style="color:'+col+'">'+fmtN(v,0)+'</div><div><div class="cls" style="color:'+col+'">'+esc(fg.today.classification||"")+'</div>'
      +'<div class="yest">较昨日 '+(yv!=null?yv:"—")+' <span style="color:'+dcol+'">'+dstr+'</span></div></div></div>'
      +'<div class="bar"><div class="marker" style="left:'+Math.max(0,Math.min(100,v))+'%"></div></div>'
      +'<div class="scale"><span>0 极度恐慌</span><span>25</span><span>50 中性</span><span>75</span><span>100 极度贪婪</span></div></div>';
  } else {
    html+='<div class="card"><b>恐慌贪婪指数</b><div class="msg">暂无数据</div></div>';
  }
  html+='<div class="newsgrid">';
  chs.forEach(function(ch){
    var items=intel[ch.k]||[];
    var lis=items.length?items.map(function(it){
      var link=it.link||"";
      var title=esc(it.title||"(无标题)");
      var aid=link?STATE.articles[link]:null;
      var a=aid?'<a class="item" href="#" data-aid="'+aid+'" data-link="'+esc(link)+'" title="点击查看本地全文">'+title+'</a>':(link?'<a class="item" href="'+esc(link)+'" target="_blank" rel="noopener" title="打开原文">'+title+'</a>':'<div class="item">'+title+'</div>');
      return '<li>'+a+'<div class="meta">'+(it.tag?'<span class="tag">'+esc(it.tag)+'</span>':'')+(it.published?'<span class="time">'+esc(fmtTime(it.published))+'</span>':'')+'</div></li>';
    }).join(""):'<div class="empty">暂无快讯</div>';
    html+='<div class="feed"><h4>'+ch.l+' <span class="cnt">'+items.length+' 条</span></h4><ul>'+lis+'</ul></div>';
  });
  html+='</div>';
  $("intelCards").innerHTML=html;
  $("intelCards").querySelectorAll("a[data-aid]").forEach(function(el){
    el.onclick=function(ev){ev.preventDefault();openArticle(parseInt(el.getAttribute("data-aid")),el.getAttribute("data-link"));};
  });
}
function renderDoc(){
  renderSignals();renderIntel();
  document.querySelectorAll("#modeTabs button").forEach(function(b){b.classList.toggle("on",b.getAttribute("data-mode")===STATE.mode);});
  $("calcMode").textContent=STATE.mode==="1h"?"1H 短线":"4H 波段";
}
function renderPlan(plan){
  var out=$("calcOut"),msg=$("calcMsg");
  msg.className="msg";
  msg.textContent=(plan.warnings||[]).join("；")+" · 信号 v"+(plan.signal_version||"—")+(plan.source==="quick_refresh"?" · 快速刷新（不落盘）":"");
  var b=plan.best;
  if(b){
    out.innerHTML='<div class="card plan ok" style="margin-top:12px">'
      +'<b>✅ 今天可以做 1 单：'+esc(b.symbol)+' '+esc(dirInfo(b.direction).l)+' · '+(b.entry_type==="limit"?"限价挂单":"现价")+'</b>'
      +'<div class="row">'
      +'<div class="kv"><div class="k">入场价</div><div class="v">'+fmtPrice(b.entry_price)+'</div></div>'
      +'<div class="kv"><div class="k">保证金</div><div class="v">'+fmtN(b.margin,2)+'</div></div>'
      +'<div class="kv"><div class="k">数量</div><div class="v">'+fmtN(b.qty,4)+'</div></div>'
      +'<div class="kv"><div class="k">止损</div><div class="v" style="color:#dc2626">'+fmtPrice(b.stop_loss)+'</div></div>'
      +'<div class="kv"><div class="k">止盈1</div><div class="v" style="color:#16a34a">'+fmtPrice(b.take_profit_1)+'</div></div>'
      +'<div class="kv"><div class="k">盈亏比 / 最大亏损</div><div class="v">'+fmtN(b.rr,2)+' / '+fmtN(b.max_loss,2)+'</div></div>'
      +'</div>'
      +(b.notes||[]).map(function(n){return '<div class="msg">'+esc(n)+'</div>';}).join("")
      +'<div class="actions" style="justify-content:flex-start"><button class="pri" type="button" id="saveTradeBtn">📝 按此计划下单（编辑保存）</button><button type="button" id="planAiBtn">🤖 AI 分析本建议</button></div></div><div id="planAiOut"></div>';
    $("saveTradeBtn").onclick=function(){openTradeForm(b);};
    $("planAiBtn").onclick=runPlanAi;
    renderPlanAiOut();
  }else{
    out.innerHTML='<div class="card plan no" style="margin-top:12px"><b>⛔ 今天不做</b><div class="msg">'+esc((plan.warnings||[]).join("；")||"当前没有适合下单的信号")+'</div></div>';
  }
}
var VERDICT_META={support:{l:"✅ 支持执行",c:"bull"},caution:{l:"⚠️ 谨慎执行",c:"neut"},oppose:{l:"⛔ 不建议执行",c:"bear"}};
function renderPlanAiOut(){
  var out=$("planAiOut"); if(!out)return;
  var pa=STATE.planAi;
  if(!pa){out.innerHTML="";return;}
  if(pa.expires&&pa.expires<=Date.now()){STATE.planAi=null;out.innerHTML="";return;}
  if(pa.loading){out.innerHTML='<div class="ai planai"><b>AI 复核</b><br>⏳ AI 正在复核本建议，请稍候…</div>';return;}
  if(pa.error){out.innerHTML='<div class="ai planai"><b>AI 复核</b><br><span class="err">⚠ '+esc(pa.error)+'</span></div>';return;}
  var r=pa.review||{},vm=VERDICT_META[r.verdict]||{l:r.verdict||"—",c:"neut"};
  var html='<div class="ai planai"><b>AI 复核：</b><span class="badge '+vm.c+'">'+vm.l+'</span>';
  html+='<div class="aitext">'+esc(r.text||"")+'</div>';
  var checks=r.checks||[];
  if(checks.length){html+='<div class="aichecks">'+checks.map(function(c){return '<span class="chip" title="'+esc(c.detail||"")+'">'+esc(c.key)+' '+(c.status==="pass"?"✅":(c.status==="fail"?"❌":"⚠️"))+'</span>';}).join("")+'</div>';}
  if(r.risks&&r.risks.length){html+='<div class="msg"><b>风险：</b>'+r.risks.map(esc).join("；")+'</div>';}
  if(r.execution_condition)html+='<div class="msg"><b>执行条件：</b>'+esc(r.execution_condition)+'</div>';
  if(r.invalidation)html+='<div class="msg"><b>失效条件：</b>'+esc(r.invalidation)+'</div>';
  html+='</div>';
  out.innerHTML=html;
}
async function runPlanAi(){
  var plan=STATE.plan,b=plan&&plan.best; if(!b)return;
  STATE.planAi={loading:true}; renderPlanAiOut();
  try{
    var sym=b.symbol,sb=(STATE.doc&&STATE.doc.strategies&&STATE.doc.strategies[STATE.mode])||{},sigs=sb.signals||{};
    var payload={mode:STATE.mode,plan:plan,signal:sigs[sym]||null};
    if(sym!=="BTC/USDT")payload.btc_signal=sigs["BTC/USDT"]||null;
    var res=await fetch("/api/plans/ai-review",{method:"POST",credentials:"include",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
    if(res.status===401){location.href="/manage-panel?next=/news";return;}
    var j=await res.json().catch(function(){return {};});
    if(!res.ok)throw new Error(j.detail||("HTTP "+res.status));
    var rv=j.review||{};
    if(rv.error)throw new Error(rv.error);
    STATE.planAi={review:rv,ts:Date.now(),expires:Date.now()+600000};
  }catch(e){
    STATE.planAi={error:String(e.message||e),ts:Date.now(),expires:Date.now()+600000};
  }
  renderPlanAiOut();
  var entry=STATE.planAi;
  setTimeout(function(){ if(STATE.planAi===entry){STATE.planAi=null;renderPlanAiOut();} },600000);
}
async function submitCalc(){
  var bal=parseFloat($("calcBal").value),lev=parseFloat($("calcLev").value),pct=parseFloat($("calcPct").value)||0;
  if(!(bal>0)||!(lev>0)){ $("calcMsg").className="msg err";$("calcMsg").textContent="请先填入有效的账户余额和杠杆倍数。";return;}
  STATE.aiManual={};STATE.planAi=null;
  var btn=$("calcGo");btn.disabled=true;var seq=++STATE.calcSeq;
  $("calcMsg").className="msg";$("calcMsg").textContent="⏳ 正在拉取最新数据并计算…";
  try{
    var res=await fetch("/api/plans/compute",{method:"POST",credentials:"include",headers:{"Content-Type":"application/json"},body:JSON.stringify({balance:bal,leverage:lev,margin_pct:pct,strategy:STATE.mode})});
    if(res.status===401){location.href="/manage-panel?next=/news";return;}
    var data=await res.json();
    if(seq!==STATE.calcSeq)return;
    if(!res.ok){$("calcMsg").className="msg err";$("calcMsg").textContent="⚠ "+(data.detail||("HTTP "+res.status));$("calcOut").innerHTML="";return;}
    STATE.plan=data.plan;STATE.doc=data.signal_doc||STATE.doc;STATE.version=STATE.doc.version||STATE.version;
    renderDoc();renderPlan(data.plan);
  }catch(e){$("calcMsg").className="msg err";$("calcMsg").textContent="⚠ 计算请求失败，请稍后重试";}
  finally{if(seq===STATE.calcSeq)btn.disabled=false;}
}

function fld(id,label,val,hint){return '<label>'+label+(hint?' <span style="color:#93a0b4">'+esc(hint)+'</span>':'')+'<input id="'+id+'" type="number" step="any" value="'+(val==null?"":esc(val))+'"></label>';}
function numOrNull(v){var f=parseFloat(v);return isFinite(f)?f:null;}
function openTradeForm(b){
  var plan=STATE.plan||{};
  var body='<h3>记录实际开仓</h3><div class="sub">系统原始计划会一并保存用于回测；下面请填实际成交数据。</div><div class="form">'
    +fld("fPrice","成交均价",b.entry_price,"计划 "+fmtPrice(b.entry_price))
    +fld("fQty","成交数量",b.qty,"计划 "+fmtN(b.qty,4))
    +fld("fSl","止损价",b.stop_loss,"计划 "+fmtPrice(b.stop_loss))
    +fld("fTp1","止盈1",b.take_profit_1,"计划 "+fmtPrice(b.take_profit_1))
    +fld("fTp2","止盈2",b.take_profit_2,"计划 "+fmtPrice(b.take_profit_2))
    +fld("fLev","杠杆",parseFloat($("calcLev").value)||null,"")
    +fld("fFee","开仓手续费",null,"可不填")
    +'</div><label style="display:block;margin-top:8px;font-size:11px;color:#5b6779">备注<input id="fNote" type="text" placeholder="为什么这样下 / 与计划不同的原因"></label><div id="tradeErr" class="msg err"></div><div class="actions"><button type="button" id="tradeCancel">取消</button><button type="button" class="pri" id="tradeOk">保存交易</button></div>';
  $("tradeBox").innerHTML=body;$("tradeOverlay").classList.remove("hidden");
  $("tradeCancel").onclick=function(){ $("tradeOverlay").classList.add("hidden"); };
  $("tradeOk").onclick=async function(){
    var err=$("tradeErr");err.textContent="";this.disabled=true;
    var open={price:numOrNull($("fPrice").value),qty:numOrNull($("fQty").value),stop_loss:numOrNull($("fSl").value),take_profit_1:numOrNull($("fTp1").value),take_profit_2:numOrNull($("fTp2").value),fee:numOrNull($("fFee").value)};
    Object.keys(open).forEach(function(k){if(open[k]==null&&k!=="price"&&k!=="qty")delete open[k];});
    var payload={symbol:b.symbol,direction:b.direction==="bearish"?"short":"long",leverage:numOrNull($("fLev").value),note:$("fNote").value||null,open:open,plan:STATE.plan,plan_created_at:STATE.plan&&STATE.plan.created_at};
    try{
      var res=await fetch("/api/trades",{method:"POST",credentials:"include",headers:{"Content-Type":"application/json"},body:JSON.stringify(payload)});
      var j=await res.json().catch(function(){return {};});
      if(!res.ok)throw new Error(j.detail||("HTTP "+res.status));
      $("tradeOverlay").classList.add("hidden");await loadTrades();
    }catch(e){err.textContent="⚠ "+(e.message||e);}
    finally{this.disabled=false;}
  };
}

function tradeStatusText(tr){
  if(tr.status==="closed"){
    if(tr.auto_closed){return tr.sim_status==="tp1"?"已止盈 TP1（自动）":(tr.sim_status==="sl"?"已止损（自动）":"已平仓（自动）");}
    return "已平仓";
  }
  if(tr.sim_status==="uncertain")return "震荡熔断";
  return "持仓中";
}
function renderTradeList(list){
  STATE.trades={};
  if(!list.length){$("tradeList").innerHTML="暂无记录";return;}
  $("tradeList").innerHTML='<table><thead><tr><th>#</th><th>币种</th><th>方向</th><th>状态</th><th>计划</th><th>盈亏</th><th>操作</th></tr></thead><tbody>'+list.map(function(tr){STATE.trades[tr.id]=tr;var closed=tr.status==="closed",st=tr.state||{};
    return '<tr><td>#'+tr.id+'</td><td>'+esc(tr.symbol)+'</td><td>'+(tr.direction==="long"?"多":"空")+'</td><td>'+esc(tradeStatusText(tr))+'</td><td>'+(tr.plan_id?esc(tr.plan_id):"—")+'</td><td>'+(closed?fmtN(st.net_pnl,2):"—")+'</td><td>'+(tr.plan_id?'<button type="button" data-bt="'+tr.plan_id+'" data-sym="'+esc(tr.symbol)+'">回测</button>':"—")+'</td></tr>';
  }).join("")+'</tbody></table>';
  $("tradeList").querySelectorAll("[data-bt]").forEach(function(b){b.onclick=function(){runBacktest(parseInt(b.getAttribute("data-bt")),b.getAttribute("data-sym"));};});
}
async function loadTrades(limit,status){
  limit=parseInt(limit)||10; status=status||"";
  try{
    var q="/api/trades?limit="+encodeURIComponent(limit)+(status?"&status="+encodeURIComponent(status):"");
    var res=await fetch(q,{credentials:"include",cache:"no-store"});if(!res.ok)return;
    var j=await res.json();
    renderTradeList(j.trades||[]);
  }catch(e){}
}
function openTradesQuery(){
  var box=$("tradesBox");
  box.innerHTML='<h3>查询下单记录</h3><div class="sub">默认只显示最近 10 条，需要更多可在这里查询（最多 500 条）</div>'
    +'<div class="form"><label>状态<select id="tqStatus"><option value="">全部</option><option value="open">持仓中</option><option value="closed">已平仓</option></select></label>'
    +'<label>显示条数<input id="tqLimit" type="number" min="1" max="500" value="50"></label></div>'
    +'<div class="actions"><button type="button" id="tqCancel">取消</button><button type="button" class="pri" id="tqGo">查询</button></div>';
  $("tradesOverlay").classList.remove("hidden");
  $("tqCancel").onclick=function(){ $("tradesOverlay").classList.add("hidden"); };
  $("tqGo").onclick=function(){
    var lim=parseInt($("tqLimit").value)||10; if(lim<1)lim=1; if(lim>500)lim=500;
    var st=$("tqStatus").value;
    $("tradesOverlay").classList.add("hidden");
    loadTrades(lim, st);
  };
}

async function runBacktest(planId,symbol){
  $("backtestBox").innerHTML='<h3>回测 #'+planId+'</h3><div class="sub">正在计算…</div>';
  $("backtestOverlay").classList.remove("hidden");
  try{
    var res=await fetch("/api/plans/"+planId+"/backtest",{method:"POST",credentials:"include",headers:{"Content-Type":"application/json"},body:JSON.stringify(symbol?{symbol:symbol}:{})});
    var j=await res.json();if(!res.ok)throw new Error(j.detail||("HTTP "+res.status));
    var r=j.result||j;    var statusMap={tp1:"止盈 TP1",sl:"止损",uncertain:"结果不确定（同根30m同时触及SL/TP1）",unfilled:"未成交",open:"进行中/未结束",data_not_ready:"K线尚未更新",insufficient_history:"K线历史不足（超过90天）",error:"错误"};
    var html='<h3>回测结果 · 计划 #'+planId+'</h3><div class="sub">'+esc(r.symbol||symbol||"")+' · '+(r.strategy_mode||"")+' · '+esc(r.direction||"")+' · '+(r.entry_type||"")+(j.cached?' · 缓存命中':'')+'</div>';
    html+='<div class="row"><div class="kv"><div class="k">状态</div><div class="v">'+esc(statusMap[r.status]||r.status)+'</div></div><div class="kv"><div class="k">是否成交</div><div class="v">'+(r.filled?"是":"否")+'</div></div><div class="kv"><div class="k">成交用时</div><div class="v">'+(r.fill_elapsed_minutes!=null?fmtN(r.fill_elapsed_minutes,1)+" 分钟":"—")+'</div></div><div class="kv"><div class="k">成交价</div><div class="v">'+fmtPrice(r.entry_price)+'</div></div><div class="kv"><div class="k">最大回撤 MAE</div><div class="v">'+(r.mae_pct!=null?fmtN(r.mae_pct,2)+"%":"—")+'</div></div><div class="kv"><div class="k">MAE 金额 / R</div><div class="v">'+(r.mae_amount!=null?fmtN(r.mae_amount,2):"—")+' / '+(r.mae_r!=null?fmtN(r.mae_r,2):"—")+'</div></div></div>';
    if(r.message)html+='<div class="warn">'+esc(r.message)+'</div>';
    if(r.scenarios&&r.scenarios.length){html+='<div class="warn"><b>两种可能：</b><br>'+r.scenarios.map(function(s){return esc(s.outcome==="sl"?"先止损：-1R":"先止盈TP1：+"+s.r_multiple+"R")+"（"+fmtPrice(s.exit_price)+"）";}).join("<br>")+'</div>';}
    html+='<div class="actions"><button type="button" id="btClose" class="pri">确定</button></div>';
    $("backtestBox").innerHTML=html;
    $("btClose").onclick=function(){$("backtestOverlay").classList.add("hidden");};
  }catch(e){$("backtestBox").innerHTML='<h3>回测失败</h3><div class="warn">'+esc(e.message||e)+'</div><div class="actions"><button type="button" id="btClose">确定</button></div>';$("btClose").onclick=function(){$("backtestOverlay").classList.add("hidden");};}
}

function openPlansModal(){
  var now=new Date();var today=now.getFullYear()+"-"+String(now.getMonth()+1).padStart(2,"0")+"-"+String(now.getDate()).padStart(2,"0");
  $("plansBox").innerHTML='<h3>策略建议查询</h3><div class="sub">按 UTC+8 日期范围查询已保存（点击进入并保存过交易）的计划</div><div class="form"><label>开始日期<input id="pStart" type="date" value="'+today+'"></label><label>结束日期<input id="pEnd" type="date" value="'+today+'"></label></div><div class="actions" style="justify-content:flex-start"><button type="button" id="pQuery" class="pri">查询</button><button type="button" id="pClose">关闭</button></div><div id="pList" class="msg"></div>';
  $("plansOverlay").classList.remove("hidden");
  $("pClose").onclick=function(){$("plansOverlay").classList.add("hidden");};
  $("pQuery").onclick=async function(){
    var st=$("pStart").value,en=$("pEnd").value;var box=$("pList");box.textContent="查询中…";
    try{
      var res=await fetch("/api/plans?start_date="+encodeURIComponent(st)+"&end_date="+encodeURIComponent(en),{credentials:"include"});
      var j=await res.json();if(!res.ok)throw new Error(j.detail||("HTTP "+res.status));
      var plans=j.plans||[];
      if(!plans.length){box.textContent="该日期范围没有已保存的计划";return;}
      box.innerHTML='<table><thead><tr><th>ID</th><th>时间</th><th>币种</th><th>模式</th><th>方向</th><th>入场</th><th>操作</th></tr></thead><tbody>'+plans.map(function(p){
        return '<tr><td>#'+p.id+'</td><td>'+esc(String(p.created_at||"").replace("T"," ").slice(0,19))+'</td><td>'+esc(p.symbol)+'</td><td>'+esc(p.strategy_mode||"4h")+'</td><td>'+esc(dirInfo(p.direction).l)+'</td><td>'+fmtPrice(p.entry_price)+'</td><td><button type="button" data-pbt="'+p.id+'" data-sym="'+esc(p.symbol)+'">回测</button></td></tr>';
      }).join("")+'</tbody></table>';
      box.querySelectorAll("[data-pbt]").forEach(function(b){b.onclick=function(){runBacktest(parseInt(b.getAttribute("data-pbt")),b.getAttribute("data-sym"));};});
    }catch(e){box.textContent="查询失败："+(e.message||e);}
  };
}

async function loadArticleIndex(){
  try{
    var res=await fetch("/api/news/articles",{credentials:"include",cache:"no-store"});
    if(!res.ok) return;
    var j=await res.json(); STATE.articles={};
    (j.articles||[]).forEach(function(a){ if(a.link) STATE.articles[a.link]=a.id; });
  }catch(e){}
}
async function openArticle(aid, fallbackLink){
  var box=$("articleBox"), ov=$("articleOverlay");
  box.innerHTML='<h3>加载中…</h3>'; ov.classList.remove("hidden");
  try{
    var res=await fetch("/api/news/articles/"+aid,{credentials:"include",cache:"no-store"});
    var a=await res.json(); if(!res.ok) throw new Error(a.detail||("HTTP "+res.status));
    var paras=String(a.content_text||"").split(/\n+/).map(function(p){return p.trim();}).filter(Boolean).map(function(p){return '<p>'+esc(p)+'</p>';}).join('');
    var meta=esc(a.source_tag||"")+(a.published?' · '+esc(String(a.published).replace("T"," ").slice(0,16)):"");
    box.innerHTML='<h3>'+esc(a.title||"")+'</h3><div class="sub">'+meta+'</div><div class="artbody">'+(paras||'<p>（正文为空）</p>')+'</div>'
      +'<div class="actions"><button type="button" id="artOpen">打开原文</button><button type="button" class="pri" id="artClose">关闭</button></div>';
    $("artOpen").onclick=function(){ var u=a.final_url||a.link||fallbackLink; if(u) window.open(u,"_blank","noopener"); };
    $("artClose").onclick=function(){ ov.classList.add("hidden"); };
  }catch(e){
    box.innerHTML='<h3>全文加载失败</h3><div class="msg err">'+esc(e.message||e)+'</div><div class="actions"><button type="button" class="pri" id="artClose2">关闭</button></div>';
    $("artClose2").onclick=function(){ ov.classList.add("hidden"); };
  }
}
async function loadDoc(){
  try{
    var res=await fetch("/api/signals",{credentials:"include",cache:"no-store"});
    if(res.status===401){location.href="/manage-panel?next=/news";return;}
    if(res.status===404){$("conn").className="pill err";$("conn").textContent="无数据";return;}
    if(!res.ok){$("conn").className="pill err";$("conn").textContent="HTTP "+res.status;return;}
    STATE.doc=await res.json();STATE.version=STATE.doc.version||0;
    $("conn").className="pill ok";$("conn").textContent="● 已连接";$("genPill").classList.remove("hidden");$("genPill").textContent="生成 "+fmtTime(STATE.doc.generated_at);
    await loadArticleIndex();
    renderDoc();await loadTrades();
  }catch(e){$("conn").className="pill err";$("conn").textContent="连接失败";}
}
async function poll(){
  try{
    var res=await fetch("/api/signals/status",{credentials:"include",cache:"no-store"});
    if(res.status===401){location.href="/manage-panel?next=/news";return;}
    if(!res.ok)return;var s=await res.json();
    if(s.is_running)$("conn").className="pill run",$("conn").textContent="⏳ "+(s.current_step||"运行中");
    else if($("conn").textContent.indexOf("⏳")>=0)$("conn").className="pill ok",$("conn").textContent="● 已连接";
    if(s.ai_queue){var q=s.ai_queue;var txt="AI 队列 待"+q.pending+" 跑"+q.running+" 完"+q.done+" 错"+q.error;$("aiPill").classList.remove("hidden");$("aiPill").textContent=txt; }
    if(s.version>STATE.version && STATE.version){STATE.version=s.version;loadDoc();}
  }catch(e){}
}
function setup(){
  document.querySelectorAll("#modeTabs button").forEach(function(b){b.onclick=function(){STATE.mode=b.getAttribute("data-mode");localStorage.setItem("crypto_strategy_mode",STATE.mode);renderDoc();};});
  $("calcGo").onclick=submitCalc;
  $("refreshBtn").onclick=async function(){this.disabled=true;try{await fetch("/api/signals/refresh",{method:"POST",credentials:"include"});}catch(e){}this.disabled=false;};
  $("plansBtn").onclick=openPlansModal;
  $("tradesQueryBtn").onclick=openTradesQuery;
  loadDoc();setInterval(poll,15000);
}
setup();
})();
