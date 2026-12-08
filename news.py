"""
数据看板 /news —— 只读展示页面（不改动任何既有代码）

设计原则：
- 复用现有 FastAPI 应用（`from server import app`），所有既有路由与业务逻辑原样保留。
- 仅“附加”两个只读端点：/news（HTML 页面）与 /news/history（历史序列 JSON）。
- 数据来源与既有 /manage-panel 完全一致：前端页面用同源 Cookie 调用现有受保护接口
  /api/signals、/api/signals/status、/api/signals/refresh，不新增数据暴露面。
- 因此 2FA / 登录鉴权模型保持不变：未登录访问时页面提示先去 /manage-panel 登录。

启动方式（见 docker-compose.override.yml）：
    uvicorn news:app --host 0.0.0.0 --port 8000
其中 news:app 即 server.app（同一个 app 对象），故 /health、/manage-panel、/api/* 全部不受影响。
"""
from typing import Optional

from fastapi import Cookie, HTTPException
from fastapi.responses import HTMLResponse

# 复用既有应用：server.py 一行未改
from server import app
import auth
from pipeline.runner import HISTORY_FILE


# ============ 只读数据端点（附加，不影响既有接口）============

@app.get("/news/history")
async def news_history(session_id: Optional[str] = Cookie(None)):
    """历史信号序列（受同样的 2FA 会话保护）。"""
    if not auth.verify_session(session_id):
        raise HTTPException(status_code=401, detail="未登录")

    if not HISTORY_FILE.exists():
        return {"history": []}

    entries = []
    import json as _json
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(_json.loads(line))
            except Exception:
                continue
    return {"history": entries}


@app.get("/news", response_class=HTMLResponse)
async def news_page():
    """数据看板页面（页面外壳公开；具体数据由前端携带 Cookie 调用既有接口获取）。"""
    return HTMLResponse(NEWS_HTML)


# ============ 页面 HTML ============

NEWS_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover">
<meta name="theme-color" content="#f2f5fa">
<title>数据看板 · Crypto Signal</title>
<style>
  :root{
    --bg:#f2f5fa; --card:#ffffff; --line:#e6eaf2; --line2:#eef1f7;
    --txt:#1a2230; --dim:#5b6779; --dim2:#93a0b4;
    --accent:#4f6bff; --accent2:#7c3aed;
    --green:#16a34a; --red:#dc2626; --orange:#ea580c; --blue:#2563eb;
    --shadow:0 1px 2px rgba(20,30,60,.04), 0 8px 24px rgba(20,30,60,.06);
    --shadow-sm:0 1px 2px rgba(20,30,60,.05);
    --mono:ui-monospace,'SF Mono',Menlo,Consolas,monospace;
    --r:16px;
  }
  *{margin:0;padding:0;box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  html{-webkit-text-size-adjust:100%}
  body{
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
    background:var(--bg); color:var(--txt); min-height:100vh;
    padding-bottom:calc(56px + env(safe-area-inset-bottom));
    line-height:1.5;
  }
  a{color:inherit;text-decoration:none}
  .hidden{display:none!important}

  /* ---------- top bar ---------- */
  .topbar{
    position:sticky; top:0; z-index:30; display:flex; align-items:center; gap:10px;
    padding:12px 18px; background:rgba(255,255,255,.86); backdrop-filter:saturate(180%) blur(14px);
    -webkit-backdrop-filter:saturate(180%) blur(14px); border-bottom:1px solid var(--line);
    flex-wrap:wrap;
  }
  .brand{font-weight:800; font-size:15px; letter-spacing:.3px; display:flex; align-items:center; gap:8px; color:#111827}
  .brand .logo{width:22px;height:22px;border-radius:7px;background:linear-gradient(135deg,var(--accent),var(--accent2));
    display:flex;align-items:center;justify-content:center;color:#fff;font-size:12px;font-weight:900}
  .brand .sub{font-weight:500;color:var(--dim2);font-size:11px;letter-spacing:1px;border-left:1px solid var(--line);padding-left:8px}
  .topmeta{display:flex;gap:7px;flex-wrap:wrap;margin-left:auto;align-items:center}
  .pill{font-size:11.5px; padding:4px 10px; border-radius:999px; border:1px solid var(--line);
    background:#fff; color:var(--dim); font-family:var(--mono); white-space:nowrap; box-shadow:var(--shadow-sm)}
  .pill.ok{color:#15803d; border-color:#c8e8d3; background:#eefaf2}
  .pill.run{color:#3b53d6; border-color:#cfd8ff; background:#eef1ff}
  .pill.err{color:#b91c1c; border-color:#f3cccc; background:#fdeeee}
  button,.btn{
    cursor:pointer; border:1px solid var(--line); background:#fff; color:var(--txt);
    padding:8px 14px; border-radius:10px; font-size:12.5px; font-weight:700; transition:.15s; box-shadow:var(--shadow-sm);
  }
  button:hover,.btn:hover{border-color:var(--accent); color:var(--accent); box-shadow:0 2px 10px rgba(79,107,255,.15)}
  button:active{transform:translateY(1px)}
  button:disabled{opacity:.55;cursor:not-allowed}
  .actions{margin-left:4px}

  .banner{margin:12px 18px 0; padding:11px 15px; border-radius:12px; display:flex; align-items:center; gap:12px;
    background:#eef1ff; border:1px solid #cfd8ff; color:#33409e; font-size:13.5px; font-weight:600}
  .banner button{padding:6px 13px; border-color:#cfd8ff; color:#33409e}

  .content{max-width:1400px; margin:0 auto; padding:18px 18px 8px}
  .section{margin-top:24px}
  .section:first-child{margin-top:6px}
  .sec-title{display:flex; align-items:center; gap:9px; margin-bottom:13px; font-size:14.5px; font-weight:800; letter-spacing:.2px}
  .sec-title .cnt{font-size:11.5px;color:var(--dim2);font-weight:600;font-family:var(--mono)}
  .sec-title .line{flex:1;height:1px;background:var(--line)}

  /* ---------- overview ---------- */
  .overview{display:grid; grid-template-columns:repeat(4,1fr); gap:12px}
  .stat{background:var(--card); border:1px solid var(--line); border-radius:var(--r); padding:15px 16px; box-shadow:var(--shadow)}
  .stat .k{font-size:11.5px;color:var(--dim);font-weight:600}
  .stat .v{font-size:21px;font-weight:800;margin-top:6px;font-family:var(--mono);letter-spacing:-.5px}
  .stat .s{font-size:11.5px;color:var(--dim2);margin-top:4px}

  /* ---------- signal cards ---------- */
  .sgrid{display:grid; grid-template-columns:repeat(auto-fill,minmax(320px,1fr)); gap:14px}
  .sigcard{background:var(--card); border:1px solid var(--line); border-radius:var(--r); padding:17px 17px 15px;
    position:relative; overflow:hidden; box-shadow:var(--shadow)}
  .sigcard:before{content:"";position:absolute;inset:0 0 auto 0;height:3px;background:var(--accent);border-radius:var(--r) var(--r) 0 0}
  .sighead{display:flex;justify-content:space-between;align-items:flex-start;gap:8px}
  .sym{font-size:16px;font-weight:800;letter-spacing:.2px;color:#111827}
  .sym .src{font-size:9.5px;font-weight:600;color:var(--dim2);border:1px solid var(--line);border-radius:5px;padding:1px 5px;margin-left:6px;vertical-align:middle;font-family:var(--mono)}
  .score{font-size:28px;font-weight:900;font-family:var(--mono);line-height:1;letter-spacing:-1px}
  .statusrow{display:flex;align-items:center;gap:9px;margin-top:10px}
  .badge{font-size:11.5px;font-weight:800;padding:4px 10px;border-radius:8px;border:1px solid}
  .price{margin-left:auto;font-family:var(--mono);font-size:15px;font-weight:800;color:#111827}
  .sparkwrap{margin:12px 0 3px;height:56px}
  .sparkline{width:100%;height:100%;display:block}
  .sparkcap{display:flex;justify-content:space-between;font-size:10px;color:var(--dim2);font-family:var(--mono);margin-top:2px}
  .riskrow{display:grid;grid-template-columns:repeat(3,1fr);gap:7px;margin-top:11px}
  .riskrow.two{grid-template-columns:1fr 1fr}
  .risk{background:#f7f9fc;border:1px solid var(--line2);border-radius:9px;padding:8px 9px}
  .risk .rk{font-size:10px;color:var(--dim2);font-weight:600}
  .risk .rv{font-size:13px;font-weight:800;font-family:var(--mono);margin-top:2px;color:#111827}
  .dims{display:grid;grid-template-columns:repeat(4,1fr);gap:7px;margin-top:11px}
  .dim{background:#f7f9fc;border:1px solid var(--line2);border-radius:9px;padding:8px 4px;text-align:center}
  .dim .dk{font-size:9.5px;color:var(--dim2);margin-bottom:4px;font-weight:600}
  .dim .dv{font-size:14px;font-weight:900;font-family:var(--mono)}
  .dim .dsub{font-size:9px;color:var(--dim2);margin-top:2px;font-family:var(--mono)}
  .entry{margin-top:11px;padding:9px 12px;border-radius:9px;font-size:12.5px;
    background:#eef4ff;border:1px solid #cfe0ff;color:#2b4d9e;font-family:var(--mono);font-weight:600}
  .errbox{margin-top:13px;padding:11px 12px;border-radius:10px;background:#fff7ed;border:1px solid #fed7aa;color:#9a3412;font-size:12.5px;font-weight:600}

  /* ---------- briefing ---------- */
  .brief{display:grid;grid-template-columns:repeat(3,1fr);gap:13px}
  .briefcard{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:15px 16px;box-shadow:var(--shadow)}
  .briefcard h4{font-size:12.5px;color:var(--accent);letter-spacing:.2px;margin-bottom:8px;display:flex;align-items:center;gap:6px;font-weight:800}
  .briefcard p{font-size:13px;line-height:1.7;color:#3a4658;white-space:pre-wrap}
  .briefcard.full{grid-column:1/-1}
  .cointips{margin-top:2px;display:flex;flex-direction:column;gap:7px}
  .cointip{font-size:12.5px;line-height:1.6;color:#3a4658;padding:9px 12px;background:#f7f9fc;border:1px solid var(--line2);border-radius:9px}
  .cointip b{color:#111827}
  .briefwarn{border-color:#fed7aa;background:#fff7ed}
  .briefwarn p{color:#9a3412}

  /* ---------- news feed ---------- */
  .newsgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:13px}
  .feed{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:14px 15px;box-shadow:var(--shadow)}
  .feed h4{font-size:12.5px;font-weight:800;margin-bottom:9px;display:flex;align-items:center;gap:7px;color:#111827}
  .feed h4 .cnt{font-size:10.5px;color:var(--dim2);font-family:var(--mono);font-weight:600}
  .feed ul{list-style:none;display:flex;flex-direction:column;gap:1px;max-height:430px;overflow:auto;-webkit-overflow-scrolling:touch}
  .feed li{padding:9px 0;border-bottom:1px solid var(--line2)}
  .feed li:last-child{border-bottom:none}
  .feed a.item{display:block;font-size:13px;line-height:1.5;color:#2b3648;font-weight:500;transition:.12s}
  .feed a.item:hover{color:var(--accent)}
  .feed .meta{display:flex;align-items:center;gap:8px;margin-top:4px}
  .tag{font-size:9.5px;font-family:var(--mono);color:#7c8aa0;border:1px solid var(--line);border-radius:5px;padding:1px 6px;background:#f7f9fc}
  .time{font-size:10.5px;color:var(--dim2);font-family:var(--mono)}
  .empty{font-size:12px;color:var(--dim2);padding:10px 0}

  /* ---------- fear & greed ---------- */
  .fng{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:18px 20px;box-shadow:var(--shadow)}
  .fng .big{display:flex;align-items:flex-end;gap:14px}
  .fng .val{font-size:44px;font-weight:900;font-family:var(--mono);line-height:.9;letter-spacing:-2px}
  .fng .cls{font-size:14px;font-weight:800;margin-bottom:5px}
  .fng .bar{position:relative;height:11px;border-radius:8px;margin:16px 0 6px;
    background:linear-gradient(90deg,#dc2626 0%,#f97316 25%,#eab308 48%,#84cc16 66%,#16a34a 100%)}
  .fng .marker{position:absolute;top:-5px;width:5px;height:21px;background:#1a2230;border-radius:3px;
    box-shadow:0 0 0 2px #fff, 0 1px 4px rgba(0,0,0,.25);transform:translateX(-2.5px)}
  .fng .scale{display:flex;justify-content:space-between;font-size:10px;color:var(--dim2);font-family:var(--mono)}
  .fng .yest{margin-top:3px;font-size:12px;color:var(--dim);font-weight:600}

  /* ---------- history ---------- */
  .hist{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:2px;box-shadow:var(--shadow);overflow-x:auto;-webkit-overflow-scrolling:touch}
  table.ht{width:100%;border-collapse:collapse;font-size:12.5px;min-width:560px}
  table.ht th{text-align:left;font-size:10.5px;color:var(--dim2);font-weight:700;padding:11px 14px;letter-spacing:.3px;border-bottom:1px solid var(--line);background:#fafbfe}
  table.ht td{padding:11px 14px;border-bottom:1px solid var(--line2);font-family:var(--mono);color:#33404f}
  table.ht tr:last-child td{border-bottom:none}
  .chip{display:inline-block;font-size:10.5px;font-weight:800;padding:2px 8px;border-radius:6px;margin:2px 4px 2px 0;font-family:var(--mono)}

  /* ---------- overlay ---------- */
  .overlay{position:fixed;inset:0;z-index:60;background:rgba(240,244,250,.72);backdrop-filter:blur(6px);display:flex;align-items:center;justify-content:center;padding:20px}
  .loginCard{background:#fff;border:1px solid var(--line);border-radius:20px;padding:32px 28px;max-width:400px;text-align:center;box-shadow:0 20px 60px rgba(20,30,60,.18)}
  .loginCard .ic{font-size:34px;margin-bottom:10px}
  .loginCard h2{font-size:19px;margin-bottom:10px;color:#111827}
  .loginCard p{color:var(--dim);font-size:13.5px;line-height:1.7;margin-bottom:20px}
  .loginCard .btn{display:inline-block;background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;border:none;padding:12px 26px;font-size:14px;font-weight:800;box-shadow:0 6px 18px rgba(79,107,255,.3)}
  .loginCard .btn:hover{color:#fff;box-shadow:0 8px 24px rgba(79,107,255,.4)}

  .foot{margin:34px auto 0;max-width:1400px;padding:0 18px;color:var(--dim2);font-size:11px;font-family:var(--mono);display:flex;gap:14px;flex-wrap:wrap}

  /* ---------- responsive / mobile ---------- */
  @media(max-width:1024px){
    .overview{grid-template-columns:repeat(2,1fr)}
    .brief{grid-template-columns:1fr 1fr}
  }
  @media(max-width:720px){
    .brief{grid-template-columns:1fr}
  }
  @media(max-width:640px){
    .topbar{padding:11px 14px;gap:8px}
    .brand{font-size:14px}
    .brand .sub{display:none}
    .topmeta{order:3;width:100%;margin-left:0;margin-top:2px}
    .actions{margin-left:auto}
    .content{padding:14px 14px 6px}
    .section{margin-top:20px}
    .overview{grid-template-columns:repeat(2,1fr);gap:10px}
    .stat{padding:13px 13px}
    .stat .v{font-size:19px}
    .sgrid{grid-template-columns:1fr}
    .sigcard{padding:16px 15px}
    .score{font-size:26px}
    .dims{grid-template-columns:repeat(2,1fr)}
    .banner{margin:10px 14px 0}
    .newsgrid{grid-template-columns:1fr}
    .fng .val{font-size:40px}
    .foot{padding:0 14px}
  }
  @media(max-width:380px){
    .overview{grid-template-columns:1fr 1fr}
    .price{font-size:14px}
  }
</style>
</head>
<body>
  <div class="topbar">
    <div class="brand"><span class="logo">◈</span>Crypto Signal <span class="sub">数据看板</span></div>
    <div class="actions"><button id="refreshBtn" title="触发一次后台流水线刷新">↻ 刷新</button></div>
    <div class="topmeta">
      <span id="conn" class="pill">● 连接中…</span>
      <span id="stepPill" class="pill hidden"></span>
      <span id="verPill" class="pill hidden"></span>
      <span id="genPill" class="pill hidden"></span>
    </div>
  </div>

  <div id="banner" class="banner hidden">
    <span>🆕 检测到新版本 <b id="bannerVer"></b>，是否立即加载？</span>
    <button id="applyBtn">加载新数据</button>
  </div>

  <div id="loginOverlay" class="overlay hidden">
    <div class="loginCard">
      <div class="ic">🔒</div>
      <h2>需要登录</h2>
      <p>数据接口受 2FA 保护。请先完成登录 / 初始化，登录成功后会自动返回本页。</p>
      <a class="btn" href="/manage-panel?next=/news">前往登录</a>
    </div>
  </div>

  <main id="content" class="content"></main>

  <div class="foot">
    <span>/news · 只读看板</span>
    <span>数据源 latest_signal.json</span>
    <span>不修改后端逻辑</span>
  </div>

<script>
(function(){
  "use strict";
  var STATE = { data:null, version:0, authed:false, polling:false, timer:null };

  function $(id){ return document.getElementById(id); }
  function esc(s){ return String(s==null?"":s).replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function num(v,d){ return (v==null||isNaN(v))?d:Number(v); }
  function fmtPrice(v){
    if(v==null||isNaN(v)) return "—";
    var n=Number(v);
    if(n>=1000) return "$"+n.toLocaleString("en-US",{maximumFractionDigits:2});
    if(n>=1) return "$"+n.toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:3});
    return "$"+n.toPrecision(4);
  }
  function scoreColor(s){
    if(s>=50) return "#16a34a";
    if(s>=20) return "#22c55e";
    if(s>-20) return "#64748b";
    if(s>-50) return "#ea580c";
    return "#dc2626";
  }
  function statusStyle(st){
    var map={
      "强势看多":{c:"#15803d",bg:"#e9f9ef",b:"#bfe6cc"},
      "偏多":{c:"#16a34a",bg:"#ecfaf1",b:"#c6ecd3"},
      "趋势偏多·等回踩关注":{c:"#2563eb",bg:"#e9f0ff",b:"#c7dbff"},
      "趋势偏空·等反弹关注":{c:"#ea580c",bg:"#fdf0e6",b:"#f7d5b8"},
      "震荡观望":{c:"#64748b",bg:"#eff2f7",b:"#dbe1ea"},
      "偏空":{c:"#dc2626",bg:"#fdecec",b:"#f5cece"},
      "强势看空":{c:"#dc2626",bg:"#fdeaea",b:"#f3c4c4"}
    };
    return map[st]||{c:"#64748b",bg:"#eff2f7",b:"#dbe1ea"};
  }
  function fngColor(v){
    if(v<=25) return "#dc2626";
    if(v<45) return "#ea580c";
    if(v<56) return "#ca8a04";
    if(v<76) return "#65a30d";
    return "#16a34a";
  }
  function timeAgo(iso){
    if(!iso) return "—";
    var t=Date.parse(iso); if(isNaN(t)) return iso;
    var s=Math.floor((Date.now()-t)/1000); if(s<0) s=0;
    if(s<60) return s+" 秒前";
    if(s<3600) return Math.floor(s/60)+" 分钟前";
    if(s<86400) return Math.floor(s/3600)+" 小时前";
    return Math.floor(s/86400)+" 天前";
  }
  function fmtTime(iso){ if(!iso) return ""; var m=String(iso).match(/T(\d{2}:\d{2})/); return m?m[1]:String(iso); }
  function fmtScore(v){ if(v==null) return "—"; v=Number(v); return (v>0?"+":"")+v; }

  function sparkline(chart){
    if(!chart||!chart.length) return '<div class="empty">无 K 线数据</div>';
    var w=300,h=56,pad=3;
    var closes=chart.map(function(d){return num(d.close,0);});
    var emas=chart.map(function(d){return num(d.ema21,0);});
    var all=closes.concat(emas);
    var min=Math.min.apply(null,all), max=Math.max.apply(null,all), rng=(max-min)||1;
    var X=function(i){return pad+i*(w-2*pad)/(chart.length-1);};
    var Y=function(v){return h-pad-(v-min)/rng*(h-2*pad);};
    var line=function(arr){return arr.map(function(v,i){return X(i).toFixed(1)+","+Y(v).toFixed(1);}).join(" ");};
    var area=pad+","+(h-pad)+" "+closes.map(function(v,i){return X(i).toFixed(1)+","+Y(v).toFixed(1);}).join(" ")+" "+(w-pad)+","+(h-pad);
    var up=closes[closes.length-1]>=closes[0];
    var col=up?"#16a34a":"#dc2626";
    return '<svg class="sparkline" viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="none">'
      +'<polygon points="'+area+'" fill="'+col+'" opacity="0.09"/>'
      +'<polyline points="'+line(closes)+'" fill="none" stroke="'+col+'" stroke-width="1.7"/>'
      +'<polyline points="'+line(emas)+'" fill="none" stroke="#9aa4b2" stroke-width="1" stroke-dasharray="3 3" opacity="0.9"/>'
      +'</svg>';
  }

  function renderOverview(data){
    var fg=data.fear_greed||{};
    var sent=(data.briefing&&data.briefing.market_sentiment_label)|| (fg.today&&fg.today.classification) || "—";
    var fgv=(fg.today&&fg.today.value!=null)?fg.today.value:"—";
    var syms=Object.keys(data.signals||{});
    var bull=0, bear=0;
    syms.forEach(function(s){var x=data.signals[s]; if(x&&!x.error){ if((x.total_score||0)>=0) bull++; else bear++; }});
    return '<div class="section"><div class="overview">'
      +'<div class="stat"><div class="k">市场情绪</div><div class="v" style="color:'+(fg.today?fngColor(fg.today.value):"#64748b")+'">'+esc(sent)+'</div>'
        +'<div class="s">恐慌贪婪 '+esc(fgv)+'</div></div>'
      +'<div class="stat"><div class="k">数据版本</div><div class="v">V'+esc(data.version)+'</div><div class="s">'+esc(timeAgo(data.generated_at))+'</div></div>'
      +'<div class="stat"><div class="k">监控币种</div><div class="v">'+syms.length+'</div><div class="s">偏多 '+bull+' · 偏空 '+bear+'</div></div>'
      +'<div class="stat"><div class="k">生成时间 (UTC)</div><div class="v" style="font-size:14px">'+esc(String(data.generated_at||"").replace("T"," ").replace("Z","").slice(0,19))+'</div><div class="s">自动每 2 小时刷新</div></div>'
      +'</div></div>';
  }

  function renderSignals(signals){
    var syms=Object.keys(signals||{});
    if(!syms.length) return '';
    var cards=syms.map(function(sym){
      var s=signals[sym]||{};
      if(s.error){
        return '<div class="sigcard"><div class="sighead"><div class="sym">'+esc(sym)+'</div><div class="score" style="color:#dc2626">!</div></div>'
          +'<div class="errbox">数据异常：'+esc(s.error)+'</div></div>';
      }
      var st=statusStyle(s.status);
      var sc=num(s.total_score,0);
      var a=s.analysis||{};
      var t4=a.trend_4h||{}, m1=a.momentum_1h||{}, vol=a.volume||{}, der=a.derivatives||{};
      var rl=s.risk_levels||{};
      var chart=s.chart_data||[];
      var entry='';
      if(s.wait_for_pullback && s.entry_zone){
        entry='<div class="entry">⏳ 建议回踩区间 '+fmtPrice(s.entry_zone.entry_lower)+' ~ '+fmtPrice(s.entry_zone.entry_upper)+'（勿市价追单）</div>';
      }
      return ''
      +'<div class="sigcard" style="--accent:'+st.c+'">'
        +'<div class="sighead">'
          +'<div class="sym">'+esc(sym)+'<span class="src">'+esc(s.data_source||'—')+'</span></div>'
          +'<div class="score" style="color:'+scoreColor(sc)+'">'+(sc>0?'+':'')+sc+'</div>'
        +'</div>'
        +'<div class="statusrow">'
          +'<span class="badge" style="color:'+st.c+';background:'+st.bg+';border-color:'+st.b+'">'+esc(s.status||'—')+'</span>'
          +'<span class="price">'+fmtPrice(s.current_price)+'</span>'
        +'</div>'
        +'<div class="sparkwrap">'+sparkline(chart)+'</div>'
        +'<div class="sparkcap"><span>近 '+(chart.length||0)+' 根 1H</span><span>— 收盘价 ⋯ EMA21</span></div>'
        +'<div class="riskrow">'
          +'<div class="risk"><div class="rk">止损</div><div class="rv" style="color:#dc2626">'+fmtPrice(rl.stop_loss)+'</div></div>'
          +'<div class="risk"><div class="rk">止盈 1</div><div class="rv" style="color:#16a34a">'+fmtPrice(rl.take_profit_1)+'</div></div>'
          +'<div class="risk"><div class="rk">止盈 2</div><div class="rv" style="color:#16a34a">'+fmtPrice(rl.take_profit_2)+'</div></div>'
        +'</div>'
        +'<div class="riskrow two">'
          +'<div class="risk"><div class="rk">盈亏比</div><div class="rv">'+(rl.risk_reward_ratio!=null?rl.risk_reward_ratio:'—')+'</div></div>'
          +'<div class="risk"><div class="rk">仓位建议</div><div class="rv" style="font-size:12px">'+esc(rl.position_size||'—')+'</div></div>'
        +'</div>'
        +'<div class="dims">'
          +'<div class="dim"><div class="dk">趋势4H</div><div class="dv" style="color:'+scoreColor(t4.score)+'">'+fmtScore(t4.score)+'</div><div class="dsub">'+esc(t4.structure||'')+'</div></div>'
          +'<div class="dim"><div class="dk">动量1H</div><div class="dv" style="color:'+scoreColor(m1.score)+'">'+fmtScore(m1.score)+'</div><div class="dsub">RSI '+(m1.rsi!=null?Number(m1.rsi).toFixed(1):'—')+'</div></div>'
          +'<div class="dim"><div class="dk">量价</div><div class="dv" style="color:'+scoreColor(vol.score)+'">'+fmtScore(vol.score)+'</div><div class="dsub">×'+(vol.volume_ratio!=null?Number(vol.volume_ratio).toFixed(2):'—')+'</div></div>'
          +'<div class="dim"><div class="dk">衍生品</div><div class="dv" style="color:'+scoreColor(der.score)+'">'+fmtScore(der.score)+'</div><div class="dsub">费率 '+(der.funding_rate_pct!=null?Number(der.funding_rate_pct).toFixed(3):'—')+'%</div></div>'
        +'</div>'
        +entry
      +'</div>';
    }).join('');
    return '<div class="section"><div class="sec-title">📈 量化信号<span class="cnt">'+syms.length+' 个币种</span><span class="line"></span></div>'
      +'<div class="sgrid">'+cards+'</div></div>';
  }

  function renderBriefing(b){
    if(!b) return '';
    var body;
    if(b.enabled===false){
      body='<div class="briefcard full"><h4>🤖 AI 投研简报</h4><p style="color:#8b96ab">AI 分析已禁用（可在管理面板开启）。</p></div>';
    } else {
      var coins=b.coins||{};
      var tips=Object.keys(coins).map(function(k){
        return '<div class="cointip"><b>'+esc(k)+'</b>：'+esc(coins[k])+'</div>';
      }).join('');
      body=''
        +'<div class="briefcard"><h4>🌐 美联储 · 宏观</h4><p>'+esc(b.macro_and_fed||'—')+'</p></div>'
        +'<div class="briefcard"><h4>🏛️ 华尔街 · 机构资金</h4><p>'+esc(b.wall_street_flow||'—')+'</p></div>'
        +'<div class="briefcard"><h4>🐋 加密巨头 · 监管</h4><p>'+esc(b.crypto_giants||'—')+'</p></div>'
        +(tips?'<div class="briefcard full"><h4>🪙 各币种点评</h4><div class="cointips">'+tips+'</div></div>':'');
    }
    var warn='';
    if(b.error){ warn='<div class="briefcard full briefwarn"><p>⚠️ 简报降级：'+esc(b.error)+'</p></div>'; }
    return '<div class="section"><div class="sec-title">🤖 AI 投研简报'
      +(b.market_sentiment_label?'<span class="cnt">情绪：'+esc(b.market_sentiment_label)+'</span>':'')
      +'<span class="line"></span></div><div class="brief">'+body+warn+'</div></div>';
  }

  function renderIntel(intel){
    if(!intel) return '';
    var channels=[
      {k:'fed_macro',label:'🏦 美联储 · 宏观'},
      {k:'wall_street',label:'📊 华尔街 · 机构'},
      {k:'crypto_giants',label:'🪙 加密巨头 · 监管'},
      {k:'custom',label:'📡 自定义 RSS'}
    ];
    var total=0;
    var cols=channels.map(function(ch){
      var items=intel[ch.k]||[];
      total+=items.length;
      var lis = items.length? items.map(function(it){
        return '<li><a class="item" target="_blank" rel="noopener" href="'+esc(it.link||'#')+'">'+esc(it.title||'(无标题)')+'</a>'
          +'<div class="meta"><span class="tag">'+esc(it.tag||'')+'</span><span class="time">'+esc(fmtTime(it.published))+'</span></div></li>';
      }).join('') : '<div class="empty">暂无快讯</div>';
      return '<div class="feed"><h4>'+ch.label+' <span class="cnt">'+(intel[ch.k]||[]).length+' 条</span></h4><ul>'+lis+'</ul></div>';
    }).join('');
    return '<div class="section"><div class="sec-title">📰 四维金融情报<span class="cnt">共 '+total+' 条 · 最近 4 小时</span><span class="line"></span></div>'
      +'<div class="newsgrid">'+cols+'</div></div>';
  }

  function renderFng(fg){
    if(!fg||!fg.today) return '';
    var v=num(fg.today.value,0);
    var col=fngColor(v);
    var yv=fg.yesterday&&fg.yesterday.value!=null?fg.yesterday.value:null;
    var delta = yv!=null ? (v-yv) : null;
    var dstr = delta==null? "" : (delta>=0? '▲ +'+delta : '▼ '+delta);
    var dcol = delta==null? "#64748b" : (delta>=0? "#16a34a":"#dc2626");
    return '<div class="section"><div class="sec-title">😱 恐慌 / 贪婪指数<span class="line"></span></div>'
      +'<div class="fng">'
        +'<div class="big"><div class="val" style="color:'+col+'">'+v+'</div>'
          +'<div><div class="cls" style="color:'+col+'">'+esc(fg.today.classification||'')+'</div>'
          +'<div class="yest" style="color:'+dcol+'">较昨日 '+(yv!=null?yv:'—')+'　'+dstr+'</div></div></div>'
        +'<div class="bar"><div class="marker" style="left:'+Math.max(0,Math.min(100,v))+'%"></div></div>'
        +'<div class="scale"><span>0 极度恐慌</span><span>25</span><span>50 中性</span><span>75</span><span>100 极度贪婪</span></div>'
      +'</div></div>';
  }

  function renderHistory(hist){
    if(!hist||!hist.length) return '';
    var rows=hist.slice().reverse().map(function(h){
      var summ=h.signals_summary||{};
      var chips=Object.keys(summ).map(function(sym){
        var x=summ[sym]||{}; var st=statusStyle(x.status);
        return '<span class="chip" style="color:'+st.c+';background:'+st.bg+'">'+esc(sym.split('/')[0])+' '+(x.score>0?'+':'')+esc(x.score==null?'':x.score)+'</span>';
      }).join('');
      return '<tr><td style="color:#4f6bff;font-weight:800">V'+esc(h.version)+'</td>'
        +'<td style="color:#93a0b4">'+esc(String(h.generated_at||'').replace("T"," ").replace("Z","").slice(0,19))+'</td>'
        +'<td>'+esc(h.sentiment||'—')+'</td>'
        +'<td>'+chips+'</td></tr>';
    }).join('');
    return '<div class="section"><div class="sec-title">🕘 历史信号<span class="cnt">最近 '+hist.length+' 次</span><span class="line"></span></div>'
      +'<div class="hist"><table class="ht"><thead><tr><th>版本</th><th>生成时间 (UTC)</th><th>情绪</th><th>各币种状态 / 评分</th></tr></thead>'
      +'<tbody>'+rows+'</tbody></table></div></div>';
  }

  function renderAll(data){
    var html=''
      + renderOverview(data)
      + renderSignals(data.signals||{})
      + renderBriefing(data.briefing)
      + renderIntel(data.intelligence)
      + renderFng(data.fear_greed);
    $("content").innerHTML=html;
    $("verPill").classList.remove("hidden"); $("verPill").textContent="V"+data.version;
    $("genPill").classList.remove("hidden"); $("genPill").textContent="生成 "+timeAgo(data.generated_at);
    var conn=$("conn"); conn.className="pill ok"; conn.textContent="● 已连接";
  }

  function setConn(ok,text){ var c=$("conn"); c.className="pill "+(ok?"ok":"err"); c.textContent="● "+text; }

  function showLogin(){
    STATE.authed=false;
    $("loginOverlay").classList.remove("hidden");
    setConn(false,"未登录");
  }

  async function loadData(){
    var res;
    try{ res=await fetch("/api/signals",{credentials:"include",cache:"no-store"}); }
    catch(e){ setConn(false,"请求失败"); return; }
    if(res.status===401){ showLogin(); return; }
    if(!res.ok){ setConn(false,"HTTP "+res.status); return; }
    var data=await res.json();
    STATE.data=data; STATE.version=data.version; STATE.authed=true;
    $("loginOverlay").classList.add("hidden");
    renderAll(data);
    hideBanner();
    loadHistory();
  }

  async function loadHistory(){
    try{
      var res=await fetch("/news/history",{credentials:"include",cache:"no-store"});
      if(!res.ok) return;
      var j=await res.json();
      var h=renderHistory(j.history||[]);
      if(h){ var c=$("content"); if(c) c.insertAdjacentHTML("beforeend",h); }
    }catch(e){}
  }

  function showBanner(v){ $("bannerVer").textContent="V"+v; $("banner").classList.remove("hidden"); }
  function hideBanner(){ $("banner").classList.add("hidden"); }

  async function poll(){
    if(!STATE.authed || STATE.polling) return;
    STATE.polling=true;
    try{
      var res=await fetch("/api/signals/status",{credentials:"include",cache:"no-store"});
      if(res.status===401){ showLogin(); return; }
      if(res.ok){
        var s=await res.json();
        if(s.is_running){
          var sp=$("stepPill"); sp.classList.remove("hidden"); sp.className="pill run"; sp.textContent="⏳ "+(s.current_step||"运行中");
        } else { $("stepPill").classList.add("hidden"); }
        setConn(true,"已连接");
        if(s.latest_version>STATE.version){ showBanner(s.latest_version); }
      }
    }catch(e){ setConn(false,"轮询失败"); }
    finally{ STATE.polling=false; }
  }

  async function manualRefresh(){
    var btn=$("refreshBtn"); btn.disabled=true; btn.textContent="⏳ 启动中";
    try{
      var res=await fetch("/api/signals/refresh",{method:"POST",credentials:"include"});
      if(res.status===202){ btn.textContent="⏳ 运行中"; waitUntilDone(); }
      else if(res.status===409){ btn.textContent="⏳ 已在运行"; waitUntilDone(); }
      else if(res.status===401){ showLogin(); btn.disabled=false; btn.textContent="↻ 刷新"; }
      else { btn.disabled=false; btn.textContent="↻ 刷新"; }
    }catch(e){ btn.disabled=false; btn.textContent="↻ 刷新"; }
  }
  async function waitUntilDone(){
    var tries=0;
    var iv=setInterval(async function(){
      tries++;
      try{
        var s=await fetch("/api/signals/status",{credentials:"include",cache:"no-store"}).then(function(r){return r.json();});
        var sp=$("stepPill"); sp.classList.remove("hidden"); sp.className="pill run"; sp.textContent="⏳ "+(s.current_step||"运行中");
        if(!s.is_running){
          clearInterval(iv); sp.classList.add("hidden");
          var b=$("refreshBtn"); b.disabled=false; b.textContent="↻ 刷新";
          if(s.latest_version>STATE.version){ await loadData(); }
        }
      }catch(e){ if(tries>120){clearInterval(iv);var b2=$("refreshBtn");b2.disabled=false;b2.textContent="↻ 刷新";} }
      if(tries>240){ clearInterval(iv); }
    },3000);
  }

  async function boot(){
    try{
      var st=await fetch("/api/auth/status",{credentials:"include",cache:"no-store"}).then(function(r){return r.json();});
      if(!st || !st.authenticated){ showLogin(); return; }
    }catch(e){}
    await loadData();
    STATE.timer=setInterval(poll,12000);
  }

  $("refreshBtn").addEventListener("click",manualRefresh);
  $("applyBtn").addEventListener("click",function(){ loadData(); });

  boot();
})();
</script>
</body>
</html>
"""
