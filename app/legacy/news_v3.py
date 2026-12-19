"""
数据看板 /news —— 展示页面（仓位计算调用后端 POST /api/plans/compute）

适配 Crypto Signal V2.0 数据结构，并向后兼容旧结构：
- V2.0 signals[symbol] = {direction_4h, timing_1h, risk_levels, wait_for_pullback, consolidation_breakout}
- V2.0 ai_analyses[symbol] = {macro_and_fed, wall_street_flow, crypto_giants, market_sentiment_label, coins, enabled, from_cache}
- 旧结构 signals[symbol] = {status,total_score,analysis,chart_data,...} / briefing=... 也能显示

仅依赖既有接口（全部带同源 Cookie）：
  GET  /api/auth/status
  GET  /api/signals            （主数据）
  GET  /api/signals/status     （轮询，V2 返回 version 字段）
  POST /api/signals/refresh    （触发刷新）
  GET  /api/signals/periods    （多周期 K 线，V2 新增）
  POST /api/plans/compute      （仓位试算，后端计算并落库）
本模块只“附加”页面外壳与 /news/history 只读端点，复用 server:app，不动后端逻辑。
"""
from typing import Optional
from urllib.parse import quote

from fastapi import Cookie, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from app.legacy.server_v3 import app  # 复用既有应用，server.py 一行未改
import auth
from pipeline.runner import HISTORY_FILE


@app.get("/news/history")
async def news_history(session_id: Optional[str] = Cookie(None)):
    """历史信号序列（只读，受同样的 2FA 会话保护）。"""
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
async def news_page(request: Request, session_id: Optional[str] = Cookie(None)):
    if not auth.verify_session(session_id):
        next_path = request.url.path
        if request.url.query:
            next_path += "?" + request.url.query
        return RedirectResponse(
            "/manage-panel?next=" + quote(next_path, safe="/"), status_code=303
        )
    return HTMLResponse(NEWS_HTML)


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
    padding-bottom:calc(56px + env(safe-area-inset-bottom)); line-height:1.5;
  }
  a{color:inherit;text-decoration:none}
  .hidden{display:none!important}

  .topbar{
    position:sticky; top:0; z-index:30; display:flex; align-items:center; gap:10px;
    padding:12px 18px; background:rgba(255,255,255,.86); backdrop-filter:saturate(180%) blur(14px);
    -webkit-backdrop-filter:saturate(180%) blur(14px); border-bottom:1px solid var(--line); flex-wrap:wrap;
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
  button,.btn{cursor:pointer; border:1px solid var(--line); background:#fff; color:var(--txt);
    padding:8px 14px; border-radius:10px; font-size:12.5px; font-weight:700; transition:.15s; box-shadow:var(--shadow-sm)}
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

  .overview{display:grid; grid-template-columns:repeat(4,1fr); gap:12px}
  .stat{background:var(--card); border:1px solid var(--line); border-radius:var(--r); padding:15px 16px; box-shadow:var(--shadow)}
  .stat .k{font-size:11.5px;color:var(--dim);font-weight:600}
  .stat .v{font-size:21px;font-weight:800;margin-top:6px;font-family:var(--mono);letter-spacing:-.5px}
  .stat .s{font-size:11.5px;color:var(--dim2);margin-top:4px}

  .sgrid{display:grid; grid-template-columns:repeat(auto-fill,minmax(340px,1fr)); gap:14px}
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

  /* V2 signal: two mini panels */
  .twocol{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:11px}
  .mini{background:#f7f9fc;border:1px solid var(--line2);border-radius:10px;padding:10px 11px}
  .mini .mh{font-size:10.5px;color:var(--dim2);font-weight:800;margin-bottom:7px;letter-spacing:.3px}
  .kv{display:flex;justify-content:space-between;gap:8px;font-size:11.5px;font-family:var(--mono);color:#33404f;padding:1.5px 0}
  .kv .k{color:var(--dim2)}
  .tagg{display:inline-block;font-size:10px;font-weight:800;padding:2px 8px;border-radius:6px;margin:9px 6px 0 0}

  /* multi-period */
  .toolrow{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:12px}
  select.sel{padding:7px 11px;border-radius:9px;border:1px solid var(--line);background:#fff;font-size:12.5px;font-weight:700;color:#1a2230;box-shadow:var(--shadow-sm)}
  .tab{padding:6px 13px;border-radius:9px;border:1px solid var(--line);background:#fff;font-size:12px;font-weight:800;cursor:pointer;color:var(--dim);box-shadow:var(--shadow-sm)}
  .tab.active{background:var(--accent);border-color:var(--accent);color:#fff}
  .mpchart{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 12px;box-shadow:var(--shadow)}
  .mpchart svg{width:100%;height:230px;display:block}
  .mpind{display:flex;gap:16px;flex-wrap:wrap;margin-top:11px;font-family:var(--mono);font-size:12px;color:var(--dim)}
  .mpind b{color:#111827}
  .mplegend{display:flex;gap:14px;flex-wrap:wrap;font-size:11px;font-family:var(--mono);color:var(--dim2);margin-top:6px}

  /* briefing */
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

  /* news feed */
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

  /* fear & greed */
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


  /* position sizing calculator */
  .calcsec{max-width:1400px;margin:0 auto;padding:18px 18px 0}
  .calc{background:var(--card);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shadow);padding:16px 17px}
  .calchead{display:flex;align-items:baseline;gap:10px;flex-wrap:wrap;margin-bottom:12px}
  .calchead .t{font-size:15px;font-weight:800;color:#111827}
  .calchead .s{font-size:11.5px;color:var(--dim2);font-weight:600}
  .calcform{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}
  .calcactions{display:flex;justify-content:flex-end;margin-top:10px}
  .calcgo{background:var(--accent);border-color:var(--accent);color:#fff;padding:9px 20px;font-size:13px;font-weight:800;border-radius:10px;box-shadow:0 4px 14px rgba(79,107,255,.25)}
  .calcgo:hover{background:var(--accent);border-color:var(--accent);color:#fff;box-shadow:0 6px 18px rgba(79,107,255,.3)}
  .fld{display:flex;flex-direction:column;gap:5px}
  .fld>span{font-size:11px;font-weight:700;color:var(--dim)}
  .fld input{padding:9px 11px;border:1px solid var(--line);border-radius:10px;font-size:14px;font-weight:700;
    font-family:var(--mono);color:#111827;background:#fff;outline:none;box-shadow:var(--shadow-sm);width:100%}
  .fld input:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(79,107,255,.12)}
  .levpick{display:flex;gap:5px;margin-top:1px}
  .levpick button{flex:1;padding:5px 0;font-size:11px;font-weight:800;border-radius:8px;color:var(--dim);
    background:#fff;border:1px solid var(--line);box-shadow:none;font-family:var(--mono)}
  .levpick button:hover{border-color:var(--accent);color:var(--accent)}
  .levpick button.on{background:var(--accent);border-color:var(--accent);color:#fff}
  .calcmsg{font-size:12px;color:var(--dim);font-weight:600;margin:11px 0 10px}
  .calcmsg.err{color:#b91c1c}
  .calcfoot{font-size:10.5px;color:var(--dim2);margin-top:9px;font-family:var(--mono);line-height:1.6}
  /* today verdict */
  .today{border-radius:14px;padding:14px 16px;border:1px solid var(--line);background:#f9fbff}
  .today.ok{background:#f2fbf6;border-color:#c8e8d3}
  .today.no{background:#f7f9fc;border-color:var(--line)}
  .today .tv{font-size:15.5px;font-weight:800;color:#111827;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .today.no .tv{color:#33404f}
  .tbadge{font-size:10.5px;font-weight:800;padding:2px 8px;border-radius:6px;border:1px solid;font-family:var(--mono)}
  .trow{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:9px;margin-top:12px}
  .tcell{background:#fff;border:1px solid var(--line2);border-radius:10px;padding:9px 11px}
  .tcell .tk{font-size:10.5px;color:var(--dim2);font-weight:700}
  .tcell .tval{font-size:19px;font-weight:800;font-family:var(--mono);color:#111827;margin-top:3px;letter-spacing:-.3px}
  .tcell .tsub{font-size:10.5px;color:var(--dim2);font-family:var(--mono);margin-top:2px}
  .today .tn{font-size:11.5px;color:var(--dim);margin-top:9px;line-height:1.6}
  .tmore{font-size:11.5px;color:var(--dim2);margin-top:9px}
  .tskip{margin-top:10px;font-size:11.5px;color:var(--dim)}
  .tskip summary{cursor:pointer;color:var(--dim2);font-weight:600;padding:4px 0}
  .tskip .tline{padding:3px 0 3px 12px;color:var(--dim);line-height:1.6}
  .tskip .tline b{color:#33404f}
  .calcgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(330px,1fr));gap:12px}
  .calccard{background:#f9fbff;border:1px solid var(--line2);border-radius:12px;padding:12px 13px}
  .calccard .ch{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:9px;font-size:14px}
  .calccard .ch b{font-weight:800;color:#111827}
  .calccard .cm{margin-left:auto;font-size:11px;color:var(--dim);font-weight:600;font-family:var(--mono)}
  .calccard .cr3{display:grid;grid-template-columns:repeat(3,1fr);gap:7px;margin-bottom:7px}
  .calccard .risk{padding:7px 8px}
  .calccard .rv{font-size:12px;white-space:nowrap}
  .calccard .rs{font-size:9.5px;color:var(--dim2);font-family:var(--mono);margin-top:3px}
  .calccard .cf{display:flex;gap:12px;flex-wrap:wrap;font-size:10.5px;color:var(--dim2);font-family:var(--mono);padding-top:7px;border-top:1px dashed var(--line)}
  .calccard .cf b{color:#33404f}
  .cnote{font-size:9.5px;color:#ea580c;font-family:var(--mono);margin-left:4px}
  .calccard.warn{background:#fffaf5;border-color:#fed7aa}
  .cwarn{background:#fff7ed;border:1px solid #fed7aa;color:#9a3412;font-size:11.5px;line-height:1.6;padding:8px 10px;border-radius:8px;margin-top:2px}
  .badge-sm{display:inline-block;font-size:10px;font-weight:800;padding:1px 6px;border-radius:5px;border:1px solid;margin-left:5px;vertical-align:middle;font-family:var(--mono)}
  @media(max-width:640px){ .calcsec{padding:14px 14px 0} }
  /* 下单记录 */
  .tact{margin-top:10px;display:flex;gap:8px;flex-wrap:wrap}
  .tact button,.trbtns button{padding:6px 12px;font-size:12px;font-weight:700;border-radius:8px}
  .tact .pri{background:var(--accent);border-color:var(--accent);color:#fff}
  .tact .pri:hover{color:#fff}
  .tradesec{padding:0 22px 4px}
  .trhead{display:flex;align-items:center;gap:10px;margin:16px 0 8px}
  .trhead .t{font-weight:800;font-size:14px;color:#111827}
  .trhead button{margin-left:auto;padding:5px 11px;font-size:12px;font-weight:700;border-radius:8px}
  .trlist{display:grid;gap:8px}
  .tr{background:#fff;border:1px solid var(--line);border-radius:12px;padding:10px 13px;font-size:12px}
  .tr.closed{background:#f9fbfd;color:var(--dim)}
  .tr .h{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .tr .h b{font-size:13.5px;color:#111827}
  .tr .h .pnl{margin-left:auto;font-family:var(--mono);font-weight:800}
  .tr .m{font-family:var(--mono);color:var(--dim);margin-top:5px;line-height:1.6}
  .tr .dv{font-family:var(--mono);color:var(--dim2);margin-top:3px;font-size:11px}
  .trbtns{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px}
  .trbtns button{padding:4px 9px;font-size:11px}
  .trempty{font-size:12px;color:var(--dim2);padding:6px 0}
  .fm{background:#fff;border-radius:16px;padding:18px 20px;width:min(440px,100%);box-shadow:0 20px 60px rgba(20,30,60,.2);max-height:90vh;overflow:auto}
  .fm h3{margin:0 0 4px;font-size:16px}
  .fm .sub{font-size:11.5px;color:var(--dim2);margin-bottom:12px;line-height:1.6}
  .fm .g{display:grid;grid-template-columns:1fr 1fr;gap:10px}
  .fm label{display:flex;flex-direction:column;gap:4px;font-size:11px;color:var(--dim);font-weight:700}
  .fm label.full{grid-column:1/-1}
  .fm input,.fm select,.fm textarea{font:inherit;font-size:13px;padding:7px 9px;border:1px solid var(--line);border-radius:8px;font-family:var(--mono)}
  .fm .hint{font-weight:500;color:var(--dim2);font-family:var(--mono)}
  .fm .err{color:#b91c1c;font-size:12px;min-height:16px;margin-top:8px}
  .fm .btns{display:flex;justify-content:flex-end;gap:8px;margin-top:6px}
  .fm .btns .pri{background:var(--accent);border-color:var(--accent);color:#fff}

  /* history */
  .hist{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:2px;box-shadow:var(--shadow);overflow-x:auto;-webkit-overflow-scrolling:touch}
  table.ht{width:100%;border-collapse:collapse;font-size:12.5px;min-width:560px}
  table.ht th{text-align:left;font-size:10.5px;color:var(--dim2);font-weight:700;padding:11px 14px;letter-spacing:.3px;border-bottom:1px solid var(--line);background:#fafbfe}
  table.ht td{padding:11px 14px;border-bottom:1px solid var(--line2);font-family:var(--mono);color:#33404f}
  table.ht tr:last-child td{border-bottom:none}
  .chip{display:inline-block;font-size:10.5px;font-weight:800;padding:2px 8px;border-radius:6px;margin:2px 4px 2px 0;font-family:var(--mono)}

  .overlay{position:fixed;inset:0;z-index:60;background:rgba(240,244,250,.72);backdrop-filter:blur(6px);display:flex;align-items:center;justify-content:center;padding:20px}
  .loginCard{background:#fff;border:1px solid var(--line);border-radius:20px;padding:32px 28px;max-width:400px;text-align:center;box-shadow:0 20px 60px rgba(20,30,60,.18)}
  .loginCard .ic{font-size:34px;margin-bottom:10px}
  .loginCard h2{font-size:19px;margin-bottom:10px;color:#111827}
  .loginCard p{color:var(--dim);font-size:13.5px;line-height:1.7;margin-bottom:20px}
  .loginCard .btn{display:inline-block;background:linear-gradient(135deg,var(--accent),var(--accent2));color:#fff;border:none;padding:12px 26px;font-size:14px;font-weight:800;box-shadow:0 6px 18px rgba(79,107,255,.3)}
  .loginCard .btn:hover{color:#fff;box-shadow:0 8px 24px rgba(79,107,255,.4)}

  .foot{margin:34px auto 0;max-width:1400px;padding:0 18px;color:var(--dim2);font-size:11px;font-family:var(--mono);display:flex;gap:14px;flex-wrap:wrap}

  @media(max-width:1024px){ .overview{grid-template-columns:repeat(2,1fr)} .brief{grid-template-columns:1fr 1fr} }
  @media(max-width:720px){ .brief{grid-template-columns:1fr} }
  @media(max-width:640px){
    .topbar{padding:11px 14px;gap:8px}
    .brand{font-size:14px} .brand .sub{display:none}
    .topmeta{order:3;width:100%;margin-left:0;margin-top:2px}
    .actions{margin-left:auto}
    .content{padding:14px 14px 6px}
    .section{margin-top:20px}
    .overview{grid-template-columns:repeat(2,1fr);gap:10px}
    .stat{padding:13px 13px} .stat .v{font-size:19px}
    .sgrid{grid-template-columns:1fr}
    .sigcard{padding:16px 15px}
    .score{font-size:26px}
    .dims{grid-template-columns:repeat(2,1fr)}
    .twocol{grid-template-columns:1fr}
    .banner{margin:10px 14px 0}
    .newsgrid{grid-template-columns:1fr}
    .fng .val{font-size:40px}
    .mpchart svg{height:190px}
    .foot{padding:0 14px}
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
      <span id="genPill" class="pill hidden"></span>
    </div>
  </div>

  <div id="banner" class="banner hidden">
    <span>🆕 检测到新数据，是否立即加载？</span>
    <button id="applyBtn">加载新数据</button>
  </div>

  <div id="staleBanner" class="banner hidden" style="background:#fff7ed;border-color:#fed7aa;color:#9a3412">
    <span id="staleText">⚠ 当前非最新数据，仅供参考</span>
  </div>


  <section id="calcSec" class="calcsec hidden">
    <div class="calc">
      <div class="calchead">
        <span class="t">🧮 带单仓位计算</span>
        <span class="s">后端按实时价测算并记录：单笔止损亏损不超过余额 5%</span>
      </div>
      <div class="calcform">
        <label class="fld"><span>账户余额 (USDT)</span>
          <input id="calcBal" type="number" min="0" step="0.01" inputmode="decimal" placeholder="1000"></label>
        <label class="fld"><span>杠杆倍数</span>
          <input id="calcLev" type="number" min="1" max="125" step="1" inputmode="numeric" placeholder="10" value="10">
          <div class="levpick"><button type="button" data-lev="10">10x</button><button type="button" data-lev="15">15x</button><button type="button" data-lev="20">20x</button></div></label>
        <label class="fld"><span>单笔占比</span>
          <select id="calcPct" class="sel">
            <option value="0">自动（1%–3%）</option>
            <option value="1">1%</option>
            <option value="1.5">1.5%</option>
            <option value="2">2%</option>
            <option value="2.5">2.5%</option>
            <option value="3">3%</option>
          </select></label>
      </div>
      <div class="calcactions"><button type="button" id="calcGo" class="calcgo">确定计算</button></div>
      <div id="calcMsg" class="calcmsg"></div>
      <div id="calcOut"></div>
      <div class="calcfoot">由后端计算并记录每次试算：用下单时实时价重新校验止损/止盈与盈亏比；1H 过热时改为 EMA21 限价挂单。默认条件：4H ADX ≥ 25、止损距离 2%–4%、盈亏比 ≥ 1.5、单笔亏损 ≤ 余额 5%（可在配置 plan_rules 调整）。金额不含手续费与滑点。</div>
    </div>
  </section>

  <section id="tradeSec" class="tradesec hidden">
    <div class="trhead"><span class="t">📒 我的下单记录</span>
      <span class="calcmsg" style="margin:0">按实际成交填写，滑点、改止损、加减仓都会记下来</span>
      <button type="button" id="manualTradeBtn">＋ 手动记一单</button></div>
    <div id="tradeList" class="trlist"></div>
  </section>

  <div id="formOverlay" class="overlay hidden"><div id="formBox" class="fm"></div></div>

  <div id="loginOverlay" class="overlay hidden">
    <div class="loginCard">
      <div class="ic">🔒</div>
      <h2>需要登录</h2>
      <p>数据接口受 2FA 保护。请先在管理面板完成登录 / 初始化后，再回到本页查看数据。</p>
      <a class="btn" href="/manage-panel?next=/news">前往登录验证</a>
    </div>
  </div>

  <main id="content" class="content"></main>

  <div class="foot">
    <span>/news · 看板 + 下单记录</span>
    <span>数据源 latest_signal.json</span>
      </div>

<script>
(function(){
  "use strict";
  var STATE = { data:null, version:0, authed:false, polling:false, timer:null, mpSymbol:null, mpPeriod:"4h", calcBound:false, staleMin:0, calcSeq:0, plan:null, trades:{} };

  function $(id){ return document.getElementById(id); }
  function esc(s){ return String(s==null?"":s).replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function safeUrl(u){
    var s=String(u==null?"":u).trim();
    return /^https?:\/\//i.test(s) ? s : "#";
  }
  function num(v,d){ return (v==null||isNaN(v))?d:Number(v); }
  function fmtPrice(v){
    if(v==null||isNaN(v)) return "—";
    var n=Number(v);
    if(n>=1000) return "$"+n.toLocaleString("en-US",{maximumFractionDigits:2});
    if(n>=1) return "$"+n.toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:3});
    return "$"+n.toPrecision(4);
  }
  function fmtN(v,d){ if(v==null||isNaN(v)) return "—"; return Number(v).toFixed(d==null?2:d); }
  function scoreColor(s){ if(s==null) return "#64748b"; s=Number(s);
    if(s>=50) return "#16a34a"; if(s>=20) return "#22c55e"; if(s>-20) return "#64748b"; if(s>-50) return "#ea580c"; return "#dc2626"; }
  function fmtScore(v){ if(v==null) return "—"; v=Number(v); return (v>0?"+":"")+v; }
  function fngColor(v){ if(v<=25) return "#dc2626"; if(v<45) return "#ea580c"; if(v<56) return "#ca8a04"; if(v<76) return "#65a30d"; return "#16a34a"; }
  function timeAgo(iso){ if(!iso) return "—"; var t=Date.parse(iso); if(isNaN(t)) return String(iso);
    var s=Math.floor((Date.now()-t)/1000); if(s<0)s=0; if(s<60) return s+" 秒前"; if(s<3600) return Math.floor(s/60)+" 分钟前";
    if(s<86400) return Math.floor(s/3600)+" 小时前"; return Math.floor(s/86400)+" 天前"; }
  function fmtTime(iso){ if(!iso) return ""; var m=String(iso).match(/T(\d{2}:\d{2})/); return m?m[1]:String(iso); }

  // direction style (V2)
  function dirStyle(d){
    var map={
      "bullish":{l:"多头",c:"#15803d",bg:"#e9f9ef",b:"#bfe6cc"},
      "bearish":{l:"空头",c:"#dc2626",bg:"#fdeaea",b:"#f3c4c4"},
      "neutral":{l:"震荡",c:"#64748b",bg:"#eff2f7",b:"#dbe1ea"}
    };
    return map[d]||{l:(d||"—"),c:"#64748b",bg:"#eff2f7",b:"#dbe1ea"};
  }
  // legacy status style
  function statusStyle(st){
    var map={
      "强势看多":{c:"#15803d",bg:"#e9f9ef",b:"#bfe6cc"},"偏多":{c:"#16a34a",bg:"#ecfaf1",b:"#c6ecd3"},
      "趋势偏多·等回踩关注":{c:"#2563eb",bg:"#e9f0ff",b:"#c7dbff"},"趋势偏空·等反弹关注":{c:"#ea580c",bg:"#fdf0e6",b:"#f7d5b8"},
      "震荡观望":{c:"#64748b",bg:"#eff2f7",b:"#dbe1ea"},"偏空":{c:"#dc2626",bg:"#fdecec",b:"#f5cece"},"强势看空":{c:"#dc2626",bg:"#fdeaea",b:"#f3c4c4"}
    };
    return map[st]||{c:"#64748b",bg:"#eff2f7",b:"#dbe1ea"};
  }

  function isV2Signal(sig){ return sig && (sig.direction_4h || sig.timing_1h); }
  function getPrice(sig){ if(!sig) return null; if(sig.realtime && sig.realtime.price!=null) return sig.realtime.price; if(sig.timing_1h && sig.timing_1h.close!=null) return sig.timing_1h.close; if(sig.current_price!=null) return sig.current_price; return null; }

  function sparkline(chart){
    if(!chart||!chart.length) return '<div class="empty">无 K 线数据</div>';
    var w=300,h=56,pad=3, closes=chart.map(function(d){return num(d.close,0);}), emas=chart.map(function(d){return num(d.ema21,0);});
    var all=closes.concat(emas), min=Math.min.apply(null,all), max=Math.max.apply(null,all), rng=(max-min)||1;
    var X=function(i){return pad+i*(w-2*pad)/(chart.length-1);}, Y=function(v){return h-pad-(v-min)/rng*(h-2*pad);};
    var line=function(arr){return arr.map(function(v,i){return X(i).toFixed(1)+","+Y(v).toFixed(1);}).join(" ");};
    var area=pad+","+(h-pad)+" "+closes.map(function(v,i){return X(i).toFixed(1)+","+Y(v).toFixed(1);}).join(" ")+" "+(w-pad)+","+(h-pad);
    var up=closes[closes.length-1]>=closes[0], col=up?"#16a34a":"#dc2626";
    return '<svg class="sparkline" viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="none">'
      +'<polygon points="'+area+'" fill="'+col+'" opacity="0.09"/>'
      +'<polyline points="'+line(closes)+'" fill="none" stroke="'+col+'" stroke-width="1.7"/>'
      +'<polyline points="'+line(emas)+'" fill="none" stroke="#9aa4b2" stroke-width="1" stroke-dasharray="3 3" opacity="0.9"/></svg>';
  }

  function aiSentiment(data){
    if(data.ai_analyses){ var ks=Object.keys(data.ai_analyses); for(var i=0;i<ks.length;i++){ var a=data.ai_analyses[ks[i]]; if(a&&!a.error&&a.market_sentiment_label) return a.market_sentiment_label; } }
    if(data.briefing&&data.briefing.market_sentiment_label) return data.briefing.market_sentiment_label; return null;
  }

  function renderOverview(data){
    var fg=data.fear_greed||{}, sent=aiSentiment(data)||(fg.today&&fg.today.classification)||"—";
    var fgv=(fg.today&&fg.today.value!=null)?fg.today.value:"—";
    var syms=Object.keys(data.signals||{}), bull=0,bear=0,neu=0;
    syms.forEach(function(s){var x=data.signals[s]; if(!x||x.error){return;}
      if(isV2Signal(x)){ var d=(x.direction_4h||{}).direction; if(d==="bullish")bull++; else if(d==="bearish")bear++; else neu++; }
      else { if((x.total_score||0)>=0)bull++; else bear++; }
    });
    var card4 = (data.db_size_mb!=null)
      ? '<div class="stat"><div class="k">数据库大小</div><div class="v">'+fmtN(data.db_size_mb,2)+'<span style="font-size:12px"> MB</span></div><div class="s">SQLite</div></div>'
      : '<div class="stat"><div class="k">生成时间 (UTC)</div><div class="v" style="font-size:14px">'+esc(String(data.generated_at||"").replace("T"," ").replace("Z","").slice(0,19))+'</div><div class="s">自动刷新</div></div>';
    var coll = data.collection_stats ? ('采集 成功'+num(data.collection_stats.success_count,0)+' / 失败'+num(data.collection_stats.failure_count,0)) : ('偏多 '+bull+' · 偏空 '+bear+(neu?(' · 震荡 '+neu):''));
    return '<div class="section"><div class="overview">'
      +'<div class="stat"><div class="k">市场情绪</div><div class="v" style="color:'+(fg.today?fngColor(fg.today.value):"#64748b")+'">'+esc(sent)+'</div><div class="s">恐慌贪婪 '+esc(fgv)+'</div></div>'
      +'<div class="stat"><div class="k">监控币种</div><div class="v">'+syms.length+'</div><div class="s">'+esc(coll)+'</div></div>'
      +card4+'</div></div>';
  }

  function kvRow(k,v){ return '<div class="kv"><span class="k">'+k+'</span><span>'+v+'</span></div>'; }

  function renderV2Card(sym, sig){
    var d4=sig.direction_4h||{}, t1=sig.timing_1h||{}, rl=sig.risk_levels||{}, cons=t1.consolidation||{}, rt=sig.realtime||{};
    var ds=dirStyle(d4.direction), price=getPrice(sig);
    var rr=null; if(rl.stop_loss!=null&&rl.take_profit_1!=null&&price!=null){ var denom=Math.abs(price-rl.stop_loss); rr=denom? (Math.abs(rl.take_profit_1-price)/denom):null; }
    var rtTag = (rt.price!=null) ? '<span style="margin-left:6px;font-size:10px;color:#16a34a;font-weight:700">实时 '+(rt.ts?esc(String(rt.ts).slice(11,16)):'')+' · 30m '+esc(rt.kline_range||'')+'</span>' : '';
    var tags='';
    if(cons.is_consolidating) tags+='<span class="tagg" style="color:#2563eb;background:#e9f0ff">整理中 MA'+fmtN(cons.ma_range_pct,2)+'%</span>';
    if(sig.wait_for_pullback) tags+='<span class="tagg" style="color:#ea580c;background:#fdf0e6">等待回踩</span>';
    if(sig.consolidation_breakout) tags+='<span class="tagg" style="color:#15803d;background:#e9f9ef">震荡突破</span>';
    var rsiCol = t1.rsi==null?"#33404f":(t1.rsi>70?"#dc2626":(t1.rsi<30?"#16a34a":"#33404f"));
    return '<div class="sigcard" style="--accent:'+ds.c+'">'
      +'<div class="sighead"><div class="sym">'+esc(sym)+'<span class="src">4H+1H</span></div>'
        +'<span class="badge" style="color:'+ds.c+';background:'+ds.bg+';border-color:'+ds.b+'" title="4H 趋势仅基于 30m 聚合收盘数据">'+esc(ds.l)+'</span></div>'
      +'<div class="statusrow"><span class="price">'+fmtPrice(price)+'</span>'+rtTag
        +'<span style="margin-left:auto;font-size:12px;color:#64748b;font-weight:700">趋势强度 '+esc(d4.trend_strength||"—")+'</span></div>'
      +'<div class="twocol">'
        +'<div class="mini"><div class="mh">4H 方向 <span style="font-weight:400;color:#93a0b4;font-size:9px">30m聚合</span></div>'
          +kvRow("EMA21", fmtN(d4.ema21,2))+kvRow("EMA55", fmtN(d4.ema55,2))+kvRow("EMA144", fmtN(d4.ema144,2))+kvRow("ADX", fmtN(d4.adx,1))+'</div>'
        +'<div class="mini"><div class="mh">1H 时机 <span style="font-weight:400;color:#93a0b4;font-size:9px">实时参照</span></div>'
          +kvRow("RSI", '<span style="color:'+rsiCol+'">'+fmtN(t1.rsi,1)+'</span> '+esc(t1.rsi_signal||''))
          +kvRow("MACD柱", fmtN(t1.macd_hist,4))
          +kvRow("布林%B", fmtN(t1.bb_pct_b,2)+' <span style="color:#93a0b4">'+esc(t1.bb_position||'')+'</span>')
          +kvRow("EMA21", fmtN(t1.ema21,2))+'</div>'
      +'</div>'
      +(tags?('<div>'+tags+'</div>'):'')
      +'<div class="riskrow">'
        +'<div class="risk"><div class="rk">止损</div><div class="rv" style="color:#dc2626">'+fmtPrice(rl.stop_loss)+'</div></div>'
        +'<div class="risk"><div class="rk">止盈 1</div><div class="rv" style="color:#16a34a">'+fmtPrice(rl.take_profit_1)+'</div></div>'
        +'<div class="risk"><div class="rk">止盈 2</div><div class="rv" style="color:#16a34a">'+fmtPrice(rl.take_profit_2)+'</div></div>'
      +'</div>'
      +(rr!=null?('<div class="riskrow two" style="margin-top:7px"><div class="risk"><div class="rk">盈亏比(测算)</div><div class="rv">'+fmtN(rr,2)+'</div></div><div class="risk"><div class="rk">现价</div><div class="rv">'+fmtPrice(price)+'</div></div></div>'):'')
      +'</div>';
  }

  // Legacy card renderer (kept for backward compatibility with old-format latest_signal.json)
  function renderLegacyCard(sym, s){
    var st=statusStyle(s.status), sc=num(s.total_score,0), a=s.analysis||{}, t4=a.trend_4h||{}, m1=a.momentum_1h||{}, vol=a.volume||{}, der=a.derivatives||{}, rl=s.risk_levels||{}, chart=s.chart_data||[];
    var entry=''; if(s.wait_for_pullback&&s.entry_zone){ entry='<div class="entry">⏳ 建议回踩区间 '+fmtPrice(s.entry_zone.entry_lower)+' ~ '+fmtPrice(s.entry_zone.entry_upper)+'（勿市价追单）</div>'; }
    return '<div class="sigcard" style="--accent:'+st.c+'">'
      +'<div class="sighead"><div class="sym">'+esc(sym)+'<span class="src">'+esc(s.data_source||'—')+'</span></div>'
        +'<div class="score" style="color:'+scoreColor(sc)+'">'+(sc>0?'+':'')+sc+'</div></div>'
      +'<div class="statusrow"><span class="badge" style="color:'+st.c+';background:'+st.bg+';border-color:'+st.b+'">'+esc(s.status||'—')+'</span>'
        +'<span class="price">'+fmtPrice(s.current_price)+'</span></div>'
      +'<div class="sparkwrap">'+sparkline(chart)+'</div>'
      +'<div class="sparkcap"><span>近 '+(chart.length||0)+' 根 1H</span><span>— 收盘价 ⋯ EMA21</span></div>'
      +'<div class="riskrow"><div class="risk"><div class="rk">止损</div><div class="rv" style="color:#dc2626">'+fmtPrice(rl.stop_loss)+'</div></div>'
        +'<div class="risk"><div class="rk">止盈 1</div><div class="rv" style="color:#16a34a">'+fmtPrice(rl.take_profit_1)+'</div></div>'
        +'<div class="risk"><div class="rk">止盈 2</div><div class="rv" style="color:#16a34a">'+fmtPrice(rl.take_profit_2)+'</div></div></div>'
      +'<div class="dims">'
        +'<div class="dim"><div class="dk">趋势4H</div><div class="dv" style="color:'+scoreColor(t4.score)+'">'+fmtScore(t4.score)+'</div><div class="dsub">'+esc(t4.structure||'')+'</div></div>'
        +'<div class="dim"><div class="dk">动量1H</div><div class="dv" style="color:'+scoreColor(m1.score)+'">'+fmtScore(m1.score)+'</div><div class="dsub">RSI '+(m1.rsi!=null?Number(m1.rsi).toFixed(1):'—')+'</div></div>'
        +'<div class="dim"><div class="dk">量价</div><div class="dv" style="color:'+scoreColor(vol.score)+'">'+fmtScore(vol.score)+'</div><div class="dsub">×'+(vol.volume_ratio!=null?Number(vol.volume_ratio).toFixed(2):'—')+'</div></div>'
        +'<div class="dim"><div class="dk">衍生品</div><div class="dv" style="color:'+scoreColor(der.score)+'">'+fmtScore(der.score)+'</div><div class="dsub">费率 '+(der.funding_rate_pct!=null?Number(der.funding_rate_pct).toFixed(3):'—')+'%</div></div></div>'
      +entry+'</div>';
  }

  function renderSignals(signals){
    var syms=Object.keys(signals||{}); if(!syms.length) return '';
    var cards=syms.map(function(sym){ var s=signals[sym]||{};
      if(s.error) return '<div class="sigcard"><div class="sighead"><div class="sym">'+esc(sym)+'</div><div class="score" style="color:#dc2626">!</div></div><div class="errbox">'+(s.status==="no_realtime"?"⚠ 实时价拉取失败，暂不给出策略（非最新数据，仅供参考）":(s.status==="stale_data"?"⚠ "+esc(s.error):"数据异常："+esc(s.error)))+'</div></div>';
      return isV2Signal(s)?renderV2Card(sym,s):renderLegacyCard(sym,s);
    }).join('');
    return '<div class="section"><div class="sec-title">📈 量化信号<span class="cnt">'+syms.length+' 个币种</span><span class="line"></span></div><div class="sgrid">'+cards+'</div></div>';
  }

  // ---- multi-period (V2) ----
  function renderMultiPeriod(data){
    var syms=Object.keys(data.signals||{}); if(!syms.length) return '';
    if(!STATE.mpSymbol || syms.indexOf(STATE.mpSymbol)<0) STATE.mpSymbol=syms[0];
    var opts=syms.map(function(s){return '<option value="'+esc(s)+'"'+(s===STATE.mpSymbol?' selected':'')+'>'+esc(s)+'</option>';}).join('');
    var periods=["1h","4h","1d","7d","30d"];
    var tabs=periods.map(function(p){return '<span class="tab'+(p===STATE.mpPeriod?' active':'')+'" data-p="'+p+'">'+p.toUpperCase()+'</span>';}).join('');
    return '<div class="section"><div class="sec-title">📊 多周期走势<span class="cnt">30m→1H→4H→1D 聚合</span><span class="line"></span></div>'
      +'<div class="toolrow"><select class="sel" id="mpSym">'+opts+'</select>'+tabs+'</div>'
      +'<div class="mpchart"><div id="mpChartBox"><div class="empty">加载中…</div></div></div>'
      +'<div class="mpind" id="mpInd"></div>'
      +'<div class="mplegend"><span>— 收盘</span><span style="color:#4f6bff">— MA5</span><span style="color:#ea580c">— MA10</span><span style="color:#7c3aed">— MA20</span><span style="color:#dc2626">- - 阻力</span><span style="color:#16a34a">- - 支撑</span></div>'
      +'</div>';
  }

  function drawMP(resp){
    var box=$("mpChartBox"), ind=$("mpInd"); if(!box) return;
    var ohlcv=(resp&&resp.ohlcv)||[], inds=(resp&&resp.indicators)||{};
    if(!ohlcv.length){ box.innerHTML='<div class="empty">'+esc((resp&&resp.warning)||'该周期暂无数据（数据库可能尚未采集，先点右上角「刷新」跑一次流水线）')+'</div>'; if(ind)ind.innerHTML=''; return; }
    var closes=ohlcv.map(function(r){return Number(r[4]);});
    var w=760,h=230,pad=8;
    var lo=Math.min.apply(null,closes), hi=Math.max.apply(null,closes);
    // include support/resistance in range
    if(inds.support!=null) lo=Math.min(lo,inds.support); if(inds.resistance!=null) hi=Math.max(hi,inds.resistance);
    [inds.ma5,inds.ma10,inds.ma20].forEach(function(m){if(m!=null){lo=Math.min(lo,m);hi=Math.max(hi,m);}});
    var rng=(hi-lo)||1;
    var X=function(i){return pad+i*(w-2*pad)/Math.max(1,ohlcv.length-1);}, Y=function(v){return h-pad-(v-lo)/rng*(h-2*pad);};
    function poly(arr,color,dash){ var pts=arr.map(function(v,i){return v==null?null:(X(i).toFixed(1)+","+Y(v).toFixed(1));}).filter(Boolean).join(" ");
      return '<polyline points="'+pts+'" fill="none" stroke="'+color+'" stroke-width="1.6"'+(dash?' stroke-dasharray="5 4"':'')+'/>'; }
    var ma5=ohlcv.map(function(){return null;}),ma10=ohlcv.map(function(){return null;}),ma20=ohlcv.map(function(){return null;});
    // naive MA for display
    for(var i=0;i<closes.length;i++){ if(i>=4)ma5[i]=avg(closes.slice(i-4,i+1)); if(i>=9)ma10[i]=avg(closes.slice(i-9,i+1)); if(i>=19)ma20[i]=avg(closes.slice(i-19,i+1)); }
    var up=closes[closes.length-1]>=closes[0], col=up?"#16a34a":"#dc2626";
    var area=pad+","+(h-pad)+" "+closes.map(function(v,i){return X(i).toFixed(1)+","+Y(v).toFixed(1);}).join(" ")+" "+(w-pad)+","+(h-pad);
    var svg='<svg viewBox="0 0 '+w+' '+h+'" preserveAspectRatio="none">'
      +'<polygon points="'+area+'" fill="'+col+'" opacity="0.07"/>'
      +poly(closes,col,false)+poly(ma5,"#2563eb",false)+poly(ma10,"#f59e0b",false)+poly(ma20,"#a855f7",false);
    if(inds.resistance!=null) svg+='<line x1="'+pad+'" y1="'+Y(inds.resistance).toFixed(1)+'" x2="'+(w-pad)+'" y2="'+Y(inds.resistance).toFixed(1)+'" stroke="#dc2626" stroke-width="1" stroke-dasharray="5 4" opacity="0.8"/>';
    if(inds.support!=null) svg+='<line x1="'+pad+'" y1="'+Y(inds.support).toFixed(1)+'" x2="'+(w-pad)+'" y2="'+Y(inds.support).toFixed(1)+'" stroke="#16a34a" stroke-width="1" stroke-dasharray="5 4" opacity="0.8"/>';
    // 端点价格刻度
    svg+='<text x="'+(pad+2)+'" y="'+(Y(hi).toFixed(1))+'" font-size="13" fill="#93a0b4" font-family="monospace">'+hi.toFixed(1)+'</text>'
      +'<text x="'+(pad+2)+'" y="'+(Y(lo)+13).toFixed(1)+'" font-size="13" fill="#93a0b4" font-family="monospace">'+lo.toFixed(1)+'</text>';
    svg+='</svg>';
    var warn = (resp && resp.warning) ? ('<div class="cwarn" style="margin-top:8px">⚠ '+esc(resp.warning)+'</div>') : '';
    box.innerHTML=svg + warn;
    if(ind) ind.innerHTML = '最新收盘 <b>'+fmtPrice(inds.current_price)+'</b>'
      +'<span>MA5 <b>'+fmtPrice(inds.ma5)+'</b></span><span>MA10 <b>'+fmtPrice(inds.ma10)+'</b></span><span>MA20 <b>'+fmtPrice(inds.ma20)+'</b></span>'
      +'<span>支撑 <b style="color:#16a34a">'+fmtPrice(inds.support)+'</b></span><span>阻力 <b style="color:#dc2626">'+fmtPrice(inds.resistance)+'</b></span>';
  }
  function avg(a){ var s=0; for(var i=0;i<a.length;i++)s+=a[i]; return s/a.length; }

  function loadMP(){
    var box=$("mpChartBox"); if(box) box.innerHTML='<div class="empty">加载中…</div>';
    fetch("/api/signals/periods?symbol="+encodeURIComponent(STATE.mpSymbol)+"&period="+encodeURIComponent(STATE.mpPeriod),{credentials:"include",cache:"no-store"})
      .then(function(r){ if(!r.ok) throw new Error("HTTP "+r.status); return r.json(); })
      .then(drawMP).catch(function(e){ var b=$("mpChartBox"); if(b) b.innerHTML='<div class="empty">加载失败：'+esc(e.message)+'</div>'; });
  }

  // ---- AI analysis (V2 ai_analyses or legacy briefing) ----
  function mergeAnalysis(data){
    if(data.ai_analyses && Object.keys(data.ai_analyses).length){
      var ks=Object.keys(data.ai_analyses), macro=null, coins={}, errs=[], fromCache=false, sent=null;
      ks.forEach(function(k){ var a=data.ai_analyses[k]||{}; if(a.error){errs.push(k+": "+a.error);return;}
        if(!macro){ macro={macro_and_fed:a.macro_and_fed,wall_street_flow:a.wall_street_flow,crypto_giants:a.crypto_giants,market_sentiment_label:a.market_sentiment_label,enabled:a.enabled}; }
        if(a.from_cache) fromCache=true; if(a.market_sentiment_label&&!sent) sent=a.market_sentiment_label;
        if(a.coins){ Object.keys(a.coins).forEach(function(c){ if(!(c in coins)) coins[c]=a.coins[c]; }); }
      });
      if(!macro) return { enabled:true, error: errs.join("; "), coins:{}, from_cache:fromCache };
      macro.coins=coins; macro.from_cache=fromCache; macro.error= errs.length? errs.join("; "):null; macro.market_sentiment_label=macro.market_sentiment_label||sent;
      return macro;
    }
    return data.briefing||null;
  }
  function renderBriefing(data){
    var b=mergeAnalysis(data); if(!b) return '';
    if(b.enabled===false){ return '<div class="section"><div class="sec-title">🤖 AI 投研简报<span class="line"></span></div><div class="brief"><div class="briefcard full"><p style="color:#8b96ab">AI 分析已禁用（可在管理面板开启）。</p></div></div></div>'; }
    var coins=b.coins||{}, tips=Object.keys(coins).map(function(k){return '<div class="cointip"><b>'+esc(k)+'</b>：'+esc(coins[k])+'</div>';}).join('');
    var body=''
      +'<div class="briefcard"><h4>🌐 美联储 · 宏观</h4><p>'+esc(b.macro_and_fed||'—')+'</p></div>'
      +'<div class="briefcard"><h4>🏛️ 华尔街 · 机构资金</h4><p>'+esc(b.wall_street_flow||'—')+'</p></div>'
      +'<div class="briefcard"><h4>🐋 加密巨头 · 监管</h4><p>'+esc(b.crypto_giants||'—')+'</p></div>'
      +(tips?'<div class="briefcard full"><h4>🪙 各币种点评'+(b.from_cache?' <span class="cnt" style="font-size:10px;color:#16a34a">缓存命中</span>':'')+'</h4><div class="cointips">'+tips+'</div></div>':'');
    var warn=''; if(b.error) warn='<div class="briefcard full briefwarn"><p>⚠️ 部分降级：'+esc(b.error)+'</p></div>';
    return '<div class="section"><div class="sec-title">🤖 '+((data.ai_analyses)?'AI 深度分析 (按币种)':'AI 投研简报')
      +(b.market_sentiment_label?'<span class="cnt">情绪：'+esc(b.market_sentiment_label)+'</span>':'')+'<span class="line"></span></div><div class="brief">'+body+warn+'</div></div>';
  }

  function renderIntel(intel){
    if(!intel) return '';
    var chs=[{k:'fed_macro',label:'🏦 美联储 · 宏观'},{k:'wall_street',label:'📊 华尔街 · 机构'},{k:'crypto_giants',label:'🪙 加密巨头 · 监管'},{k:'custom',label:'📡 自定义 RSS'}];
    var total=0;
    var cols=chs.map(function(ch){ var items=intel[ch.k]||[]; total+=items.length;
      var lis=items.length?items.map(function(it){return '<li><a class="item" target="_blank" rel="noopener" href="'+esc(safeUrl(it.link))+'">'+esc(it.title||'(无标题)')+'</a><div class="meta"><span class="tag">'+esc(it.tag||'')+'</span><span class="time">'+esc(fmtTime(it.published))+'</span></div></li>';}).join(''):'<div class="empty">暂无快讯</div>';
      return '<div class="feed"><h4>'+ch.label+' <span class="cnt">'+(intel[ch.k]||[]).length+' 条</span></h4><ul>'+lis+'</ul></div>';
    }).join('');
    return '<div class="section"><div class="sec-title">📰 四维金融情报<span class="cnt">共 '+total+' 条</span><span class="line"></span></div><div class="newsgrid">'+cols+'</div></div>';
  }

  function renderFng(fg){
    if(!fg||!fg.today) return '';
    var v=num(fg.today.value,0), col=fngColor(v);
    var yv=fg.yesterday&&fg.yesterday.value!=null?fg.yesterday.value:null;
    var delta=yv!=null?(v-yv):null, dstr=delta==null?"":(delta>=0?'▲ +'+delta:'▼ '+delta), dcol=delta==null?"#64748b":(delta>=0?"#16a34a":"#dc2626");
    return '<div class="section"><div class="sec-title">😱 恐慌 / 贪婪指数<span class="line"></span></div><div class="fng">'
      +'<div class="big"><div class="val" style="color:'+col+'">'+v+'</div><div><div class="cls" style="color:'+col+'">'+esc(fg.today.classification||'')+'</div>'
        +'<div class="yest" style="color:'+dcol+'">较昨日 '+(yv!=null?yv:'—')+'　'+dstr+'</div></div></div>'
      +'<div class="bar"><div class="marker" style="left:'+Math.max(0,Math.min(100,v))+'%"></div></div>'
      +'<div class="scale"><span>0 极度恐慌</span><span>25</span><span>50 中性</span><span>75</span><span>100 极度贪婪</span></div></div></div>';
  }

  function summaryChip(sym,x){
    x=x||{}; var label=sym.split('/')[0], val='', st;
    if(x.direction!=null){ st=dirStyle(x.direction==="bullet"?x.direction:x.direction); val=dirStyle(x.direction).l; }
    else if(x.status!=null){ st=statusStyle(x.status); val=(x.score!=null?((x.score>0?'+':'')+x.score):''); }
    else if(x.score!=null){ st={c:"#64748b",bg:"#eff2f7"}; val=(x.score>0?'+':'')+x.score; }
    else { st={c:"#64748b",bg:"#eff2f7"}; }
    if(x.direction!=null) return '<span class="chip" style="color:'+st.c+';background:'+st.bg+'">'+esc(label)+' '+esc(st.l)+'</span>';
    return '<span class="chip" style="color:'+st.c+';background:'+st.bg+'">'+esc(label)+' '+esc(val)+'</span>';
  }
  function renderHistory(hist){
    if(!hist||!hist.length) return '';
    var rows=hist.slice().reverse().map(function(h){ var summ=h.signals_summary||{};
      var chips=Object.keys(summ).map(function(sym){return summaryChip(sym,summ[sym]);}).join('');
      return '<tr><td style="color:#93a0b4">'+esc(String(h.generated_at||'').replace("T"," ").replace("Z","").slice(0,19))+'</td>'
        +'<td>'+esc(h.sentiment||'—')+'</td><td>'+chips+'</td></tr>';
    }).join('');
    return '<div class="section"><div class="sec-title">🕘 历史信号<span class="cnt">最近 '+hist.length+' 次</span><span class="line"></span></div>'
      +'<div class="hist"><table class="ht"><thead><tr><th>生成时间 (UTC)</th><th>情绪</th><th>各币种</th></tr></thead><tbody>'+rows+'</tbody></table></div></div>';
  }


  // ===== 带单仓位计算（每天最多一单）=====
  function calcInputs(){
    var b=parseFloat($("calcBal").value), l=parseFloat($("calcLev").value), p=parseFloat($("calcPct").value);
    return { bal:(isFinite(b)&&b>0)?b:0, lev:(isFinite(l)&&l>0)?l:0, pct:(isFinite(p)&&p>0)?p:0 };
  }
  function money(v){ return "$"+Number(v).toLocaleString("en-US",{minimumFractionDigits:2,maximumFractionDigits:2}); }
  function qtyFmt(q){ if(!isFinite(q)) return "—"; if(q>=1000) return q.toFixed(1); if(q>=1) return q.toFixed(3); return q.toPrecision(4); }
  function pctFmt(v){ return (v*100).toFixed(2)+"%"; }
  function bindCalc(){
    var lev=$("calcLev");
    if(lev){
      lev.addEventListener("input", syncLevPick);
      lev.addEventListener("change", syncLevPick);
    }
    document.querySelectorAll(".levpick button").forEach(function(b){
      b.addEventListener("click", function(){ $("calcLev").value=b.getAttribute("data-lev"); syncLevPick(); });
    });
    var go=$("calcGo");
    if(go) go.addEventListener("click", submitCalc);
  }
  function syncLevPick(){
    var el=$("calcLev"), v=el?parseFloat(el.value):NaN;
    document.querySelectorAll(".levpick button").forEach(function(b){
      b.classList.toggle("on", parseFloat(b.getAttribute("data-lev"))===v); });
  }
  function renderCalc(data){
    STATE.data=data; var sec=$("calcSec"); if(!sec) return;
    sec.classList.remove("hidden");
    if(!STATE.calcBound){ bindCalc(); STATE.calcBound=true; syncLevPick(); }
    var msg=$("calcMsg"), out=$("calcOut");
    if(msg && out && !out.innerHTML){
      msg.className="calcmsg";
      msg.textContent="填入账户余额，选择杠杆后点击「确定计算」。";
    }
  }

  // 仓位计算已移到后端：POST /api/plans/compute（现拉实时价、校验止损/止盈、每次试算落库）
  // 只有点击「确定计算」才请求，不再随输入防抖触发
  function submitCalc(){
    var out=$("calcOut"), msg=$("calcMsg"), data=STATE.data; if(!out||!msg) return;
    var inp=calcInputs();
    if(!data||!data.signals){ out.innerHTML=""; return; }
    if(!inp.bal||!inp.lev){
      msg.className="calcmsg err";
      msg.textContent="请先填入有效的账户余额和杠杆倍数。";
      out.innerHTML=""; return;
    }
    msg.className="calcmsg"; msg.textContent="⏳ 正在用实时价计算…";
    fetchPlan(inp);
  }

  async function fetchPlan(inp){
    var out=$("calcOut"), msg=$("calcMsg"), seq=++STATE.calcSeq, res, plan, btn=$("calcGo");
    if(btn) btn.disabled=true;
    try{
      res=await fetch("/api/plans/compute",{method:"POST",credentials:"include",
        headers:{"Content-Type":"application/json"},
        body:JSON.stringify({balance:inp.bal, leverage:inp.lev, margin_pct:inp.pct})});
      if(seq!==STATE.calcSeq) return;
      if(res.status===401){ showLogin(); return; }
      plan=await res.json();
      if(!res.ok){ msg.className="calcmsg err"; msg.textContent="⚠ 计算失败："+(plan.detail||("HTTP "+res.status)); out.innerHTML=""; return; }
    }catch(e){ if(seq===STATE.calcSeq){ msg.className="calcmsg err"; msg.textContent="⚠ 计算请求失败，请稍后重试"; out.innerHTML=""; } return; }
    finally{ if(btn && seq===STATE.calcSeq) btn.disabled=false; }
    renderPlan(plan, inp);
  }

  function renderPlan(plan, inp){
    var out=$("calcOut"), msg=$("calcMsg"), B=inp.bal, L=inp.lev;
    msg.className="calcmsg";
    msg.textContent=(plan.warnings||[]).map(function(w){return "⚠ "+w+" ";}).join("")
      +"本金 "+money(B)+" · "+L+"x"+(inp.pct>0?(" · 单笔 "+inp.pct+"%"):" · 单笔默认 "+plan.rules.default_margin_pct+"%")
      +" · 信号 v"+esc(plan.signal_version)+(plan.plan_id?(" · 已记录 #"+plan.plan_id):"");
    var html="", b=plan.best;
    if(b){
      var ds=dirStyle(b.direction), base=b.symbol.split("/")[0], lim=b.entry_type==="limit";
      html+='<div class="today ok">'
        +'<div class="tv">✅ 今天可以做 1 单：<b>'+esc(b.symbol)+'</b> <span class="tbadge" style="color:'+ds.c+';background:'+ds.bg+';border-color:'+ds.b+'">'+esc(ds.l)+'</span>'
          +(lim?' <span class="tbadge">限价挂单</span>':' <span class="tbadge">现价</span>')+'</div>'
        +'<div class="trow">'
          +'<div class="tcell"><div class="tk">入场价</div><div class="tval">'+fmtPrice(b.entry_price)+'</div><div class="tsub">实时 '+fmtPrice(b.live_price)+'</div></div>'
          +'<div class="tcell"><div class="tk">投入（保证金）</div><div class="tval">'+money(b.margin)+'</div><div class="tsub">名义仓位 '+money(b.notional)+'</div></div>'
          +'<div class="tcell"><div class="tk">止损亏损</div><div class="tval" style="color:#dc2626">-'+money(b.max_loss)+'</div><div class="tsub">止损价 '+fmtPrice(b.stop_loss)+'</div></div>'
          +'<div class="tcell"><div class="tk">止盈1</div><div class="tval" style="color:#15803d">+'+money(b.profit_tp1)+'</div><div class="tsub">'+fmtPrice(b.take_profit_1)+'</div></div>'
          +'<div class="tcell"><div class="tk">止盈2</div><div class="tval" style="color:#15803d">'+(b.profit_tp2!=null?("+"+money(b.profit_tp2)):"—")+'</div><div class="tsub">'+(b.take_profit_2!=null?fmtPrice(b.take_profit_2):"—")+'</div></div>'
        +'</div>'
        +'<div class="tn">数量 '+qtyFmt(b.qty)+' '+esc(base)+' · 盈亏比 '+b.rr.toFixed(2)+' · 止损距离 '+b.sl_dist_pct.toFixed(2)+'% · 亏损占余额 '+b.loss_pct_of_balance.toFixed(2)+'%'+(b.capped?' · 已按 '+plan.rules.max_loss_pct+'% 上限下调':'')+'</div>'
        +(b.notes||[]).map(function(n){return '<div class="tn">'+esc(n)+'</div>';}).join("")
        +'<div class="tn">挂好止损和止盈就不用盯盘；今天做完这一单就收手。</div>'
        +'<div class="tact"><button type="button" class="pri" data-plan-sym="'+esc(b.symbol)+'">📝 按此计划下单（填实际成交）</button></div>'
        +'</div>';
      if(plan.candidates.length>1){
        html+='<div class="tmore">另有 '+(plan.candidates.length-1)+' 个同样合格的信号，备用即可，不必都做：'
          +plan.candidates.slice(1).map(function(x){return ' <button type="button" data-plan-sym="'+esc(x.symbol)+'" style="padding:2px 8px;font-size:11px">'+esc(x.symbol.split("/")[0])+' 下单</button>';}).join("")+'</div>';
      }
    }else{
      html+='<div class="today no">'
        +'<div class="tv">⛔ 今天不做</div>'
        +'<div class="tn">'+((plan.warnings||[]).length?("⚠ "+esc(plan.warnings.join("；"))+" "):"")+'当前没有适合下单的信号，空仓也是正常操作。</div>'
        +'<div class="tn">明天或下次刷新再看，不用勉强。</div>'
        +'</div>';
    }
    var skips=plan.skips||[];
    if(skips.length){
      html+='<details class="tskip"><summary>其余 '+skips.length+' 个币种为什么不推荐</summary>'
        + skips.map(function(sk){ return '<div class="tline"><b>'+esc(sk.symbol)+'</b>：'+esc(sk.reasons.join("；"))+'</div>'; }).join("")
        +'</details>';
    }
    out.innerHTML=html;
    STATE.plan=plan;
    out.querySelectorAll("[data-plan-sym]").forEach(function(btn){
      btn.addEventListener("click", function(){ openTradeForm(btn.getAttribute("data-plan-sym")); });
    });
  }

  // ===== 下单记录（POST /api/trades，事件 POST /api/trades/{id}/events）=====
  function numOrNull(v){ var f=parseFloat(v); return isFinite(f)?f:null; }
  function closeForm(){ $("formOverlay").classList.add("hidden"); $("formBox").innerHTML=""; }
  function fld(id,label,val,hint,full){
    return '<label'+(full?' class="full"':'')+'>'+label+(hint?' <span class="hint">'+esc(hint)+'</span>':'')
      +'<input id="'+id+'" type="number" step="any" inputmode="decimal" value="'+(val==null?"":esc(val))+'"></label>';
  }
  function showForm(title, sub, body, onSubmit){
    $("formBox").innerHTML='<h3>'+esc(title)+'</h3><div class="sub">'+sub+'</div><div class="g">'+body+'</div>'
      +'<div class="err" id="fmErr"></div><div class="btns"><button type="button" id="fmCancel">取消</button><button type="button" class="pri" id="fmOk">保存</button></div>';
    $("formOverlay").classList.remove("hidden");
    $("fmCancel").onclick=closeForm;
    $("fmOk").onclick=async function(){
      var btn=$("fmOk"); btn.disabled=true; $("fmErr").textContent="";
      try{ await onSubmit(); closeForm(); loadTrades(); }
      catch(e){ $("fmErr").textContent="⚠ "+(e.message||e); }
      finally{ btn.disabled=false; }
    };
  }
  async function postJSON(url, body){
    var res=await fetch(url,{method:"POST",credentials:"include",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    if(res.status===401){ showLogin(); throw new Error("未登录"); }
    var j=await res.json().catch(function(){return {};});
    if(!res.ok){ var d=j.detail; throw new Error(typeof d==="string"?d:("HTTP "+res.status)); }
    return j;
  }

  // 开仓：plan 里的币种（预填计划值）或手动（sym 为空）
  function openTradeForm(sym){
    var plan=STATE.plan, c=null;
    if(sym && plan){ [plan.best].concat(plan.candidates||[]).forEach(function(x){ if(x&&x.symbol===sym&&!c) c=x; }); }
    var fromPlan=!!c, inp=calcInputs();
    var sub=fromPlan
      ? ('计划 #'+plan.plan_id+'：'+(c.direction==="bullish"?"做多":"做空")+' '+esc(sym)+' @ '+fmtPrice(c.entry_price)+'，数量 '+qtyFmt(c.qty)+'，止损 '+fmtPrice(c.stop_loss)+'。<br>以下已按计划预填，请改成<b>实际成交</b>的数字。')
      : '没有关联计划的单子也可以记，复盘时不计算偏差。';
    var body=(fromPlan?'':('<label>币种<input id="fSym" type="text" value="BTC/USDT"></label>'
        +'<label>方向<select id="fDir"><option value="long">做多</option><option value="short">做空</option></select></label>'))
      +fld("fPrice","成交均价", fromPlan?c.entry_price:null, fromPlan?("计划 "+fmtPrice(c.entry_price)):"")
      +fld("fQty","成交数量", fromPlan?Number(c.qty.toPrecision(6)):null, fromPlan?("计划 "+qtyFmt(c.qty)):"")
      +fld("fSl","止损价", fromPlan?c.stop_loss:null, fromPlan?("计划 "+fmtPrice(c.stop_loss)):"")
      +fld("fLev","杠杆", inp.lev||null, "")
      +fld("fTp1","止盈1", fromPlan?c.take_profit_1:null, "")
      +fld("fTp2","止盈2", fromPlan?c.take_profit_2:null, "")
      +fld("fFee","开仓手续费 (USDT)", null, "可不填")
      +'<label class="full">备注<input id="fNote" type="text" placeholder="为什么这样下 / 与计划不同的原因"></label>';
    showForm(fromPlan?"记录实际开仓":"手动记一单", sub, body, async function(){
      var open={ price:numOrNull($("fPrice").value), qty:numOrNull($("fQty").value),
        stop_loss:numOrNull($("fSl").value), take_profit_1:numOrNull($("fTp1").value),
        take_profit_2:numOrNull($("fTp2").value), fee:numOrNull($("fFee").value) };
      Object.keys(open).forEach(function(k){ if(open[k]==null && k!=="price" && k!=="qty") delete open[k]; });
      var payload={ open:open, leverage:numOrNull($("fLev").value), note:$("fNote").value||null };
      if(fromPlan){ payload.plan_id=plan.plan_id; payload.symbol=sym; payload.direction=(c.direction==="bullish"?"long":"short"); }
      else { payload.symbol=$("fSym").value.trim().toUpperCase(); payload.direction=$("fDir").value; }
      await postJSON("/api/trades", payload);
    });
  }

  var EVENT_FORMS={
    add:{t:"加仓", f:function(){ return fld("eP","成交价")+fld("eQ","数量")+fld("eFee","手续费",null,"可不填"); },
         v:function(){ return {price:numOrNull($("eP").value), qty:numOrNull($("eQ").value), fee:numOrNull($("eFee").value)}; }},
    reduce:{t:"减仓 / 部分平仓", f:function(tr){ return fld("eP","成交价")+fld("eQ","数量",null,"持仓 "+qtyFmt(tr.state.qty))+fld("eFee","手续费",null,"可不填"); },
         v:function(){ return {price:numOrNull($("eP").value), qty:numOrNull($("eQ").value), fee:numOrNull($("eFee").value)}; }},
    close:{t:"全部平仓", f:function(){ return fld("eP","平仓均价")+fld("eFee","手续费",null,"可不填"); },
         v:function(){ return {price:numOrNull($("eP").value), fee:numOrNull($("eFee").value)}; }},
    move_sl:{t:"调整止损", f:function(tr){ return fld("eSl","新止损价",tr.state.stop_loss,"当前 "+(tr.state.stop_loss!=null?fmtPrice(tr.state.stop_loss):"—"),true); },
         v:function(){ return {stop_loss:numOrNull($("eSl").value)}; }},
    move_tp:{t:"调整止盈", f:function(tr){ return fld("eT1","止盈1",tr.state.take_profit_1)+fld("eT2","止盈2",tr.state.take_profit_2); },
         v:function(){ return {take_profit_1:numOrNull($("eT1").value), take_profit_2:numOrNull($("eT2").value)}; }},
    fee:{t:"记一笔费用（资金费等）", f:function(){ return fld("eFee","金额 (USDT)",null,"支出为正",true); },
         v:function(){ return {fee:numOrNull($("eFee").value)}; }},
    note:{t:"备注", f:function(){ return ''; }, v:function(){ return {}; }}
  };
  function openEventForm(tr, type){
    var cfg=EVENT_FORMS[type];
    var body=cfg.f(tr)+'<label class="full">备注<input id="eNote" type="text" placeholder="为什么这样操作"></label>';
    showForm(cfg.t+" · #"+tr.id+" "+tr.symbol, "按实际成交填写。", body, async function(){
      var ev=cfg.v(); ev.type=type; var n=$("eNote").value; if(n) ev.note=n;
      Object.keys(ev).forEach(function(k){ if(ev[k]==null) delete ev[k]; });
      await postJSON("/api/trades/"+tr.id+"/events", ev);
    });
  }

  function pnlHtml(v){ if(v==null) return ""; var c=v>0?"#15803d":v<0?"#dc2626":"#64748b"; return '<span class="pnl" style="color:'+c+'">'+(v>0?"+":v<0?"-":"")+money(Math.abs(v))+'</span>'; }
  function devText(d){
    if(!d) return ""; var a=[];
    if(d.slippage_pct!=null) a.push("滑点 "+(d.slippage_pct>0?"+":"")+d.slippage_pct.toFixed(2)+"%");
    if(d.sl_dist_ratio!=null) a.push("止损距离 ×"+d.sl_dist_ratio.toFixed(2)+(d.sl_dist_ratio>1.05?"（放宽）":d.sl_dist_ratio<0.95?"（收紧）":""));
    if(d.qty_ratio!=null) a.push("仓位 ×"+d.qty_ratio.toFixed(2)+(d.max_qty_ratio!=null&&d.max_qty_ratio!==d.qty_ratio?("，最大 ×"+d.max_qty_ratio.toFixed(2)):""));
    if(d.r_multiple!=null) a.push("结果 "+(d.r_multiple>0?"+":"")+d.r_multiple.toFixed(2)+"R");
    return a.length?("与计划相比："+a.join(" · ")):"";
  }
  function renderTrades(list){
    var box=$("tradeList"); if(!box) return; STATE.trades={};
    if(!list.length){ box.innerHTML='<div class="trempty">还没有下单记录。在上面的仓位计划里点「按此计划下单」，或手动记一单。</div>'; return; }
    box.innerHTML=list.map(function(tr){
      STATE.trades[tr.id]=tr; var st=tr.state, closed=tr.status==="closed";
      var ds=dirStyle(tr.direction==="long"?"bullish":"bearish");
      var meta=closed
        ? ('开 '+fmtPrice(st.avg_entry)+' → 平 '+fmtPrice(st.avg_exit)+' · 最大持仓 '+qtyFmt(st.max_qty)+' · 费用 '+money(st.fees))
        : ('均价 '+fmtPrice(st.avg_entry)+' · 持仓 '+qtyFmt(st.qty)+' · 止损 '+(st.stop_loss!=null?fmtPrice(st.stop_loss):"—")
           +' · 止盈 '+(st.take_profit_1!=null?fmtPrice(st.take_profit_1):"—")+(st.realized_pnl?(' · 已实现 '+money(st.realized_pnl)):""));
      var btns=closed
        ? '<button data-ev="note">备注</button><button data-ev="fee">补费用</button>'
        : '<button data-ev="move_sl">改止损</button><button data-ev="move_tp">改止盈</button><button data-ev="add">加仓</button><button data-ev="reduce">减仓</button><button data-ev="close">平仓</button><button data-ev="fee">费用</button><button data-ev="note">备注</button>';
      return '<div class="tr'+(closed?' closed':'')+'" data-tid="'+tr.id+'"><div class="h"><b>#'+tr.id+' '+esc(tr.symbol)+'</b>'
        +'<span class="tbadge" style="color:'+ds.c+';background:'+ds.bg+';border-color:'+ds.b+'">'+(tr.direction==="long"?"多":"空")+(tr.leverage?(" "+tr.leverage+"x"):"")+'</span>'
        +'<span class="tbadge">'+(closed?"已平仓":"持仓中")+'</span>'
        +(tr.plan_id?'<span class="tbadge">计划 #'+tr.plan_id+'</span>':'<span class="tbadge">手动</span>')
        +(closed?pnlHtml(st.net_pnl):'')+'</div>'
        +'<div class="m">'+meta+'</div>'
        +(devText(tr.deviation)?'<div class="dv">'+esc(devText(tr.deviation))+'</div>':'')
        +'<div class="trbtns">'+btns+'</div></div>';
    }).join("");
    box.querySelectorAll(".tr").forEach(function(el){
      var tr=STATE.trades[el.getAttribute("data-tid")];
      el.querySelectorAll("[data-ev]").forEach(function(b){ b.onclick=function(){ openEventForm(tr, b.getAttribute("data-ev")); }; });
    });
  }
  async function loadTrades(){
    var sec=$("tradeSec"); if(!sec) return;
    try{ var res=await fetch("/api/trades?limit=30",{credentials:"include",cache:"no-store"});
      if(!res.ok) return; var j=await res.json(); sec.classList.remove("hidden"); renderTrades(j.trades||[]);
    }catch(e){}
  }

  function renderAll(data){
    var rs=data.realtime_status||{}, failed=rs.failed||[];
    var sb=$("staleBanner"), st=$("staleText");
    if(sb&&st){
      if(failed.length){ st.textContent="⚠ 当前非最新数据，仅供参考："+failed.join("、")+" 实时价拉取失败，暂不给出策略"; sb.classList.remove("hidden"); }
      else { sb.classList.add("hidden"); }
    }
    var html=''
      + renderOverview(data)
      + renderSignals(data.signals||{})
      + renderMultiPeriod(data)
      + renderBriefing(data)
      + renderIntel(data.intelligence)
      + renderFng(data.fear_greed);
    $("content").innerHTML=html;
    renderCalc(data);
    loadTrades();
    var ageMin=(Date.now()-Date.parse(data.generated_at))/60000; STATE.staleMin=ageMin;
    var gp=$("genPill"); gp.classList.remove("hidden");
    if(ageMin>150){ gp.className="pill err"; gp.textContent="⚠ 数据 "+Math.round(ageMin/60)+" 小时前"; }
    else { gp.className="pill"; gp.textContent="生成 "+timeAgo(data.generated_at); }
    var conn=$("conn"); conn.className="pill ok"; conn.textContent="● 已连接";
    bindMP();
    loadMP();
  }
  function bindMP(){
    var sel=$("mpSym"); if(sel){ sel.onchange=function(){ STATE.mpSymbol=sel.value; loadMP(); }; }
    var tabs=document.querySelectorAll('.tab'); tabs.forEach(function(t){ t.onclick=function(){ STATE.mpPeriod=t.getAttribute('data-p');
      document.querySelectorAll('.tab').forEach(function(x){x.classList.remove('active');}); t.classList.add('active'); loadMP(); }; });
  }

  function setConn(ok,text){ var c=$("conn"); c.className="pill "+(ok?"ok":"err"); c.textContent="● "+text; }
  function resetTransientState(){
    STATE.plan=null; STATE.trades={};
    var ts=$("tradeSec"); if(ts) ts.classList.add("hidden");
    var fo=$("formOverlay"); if(fo) fo.classList.add("hidden");
    var fb=$("formBox"); if(fb) fb.innerHTML="";
  }
  function showLogin(){ STATE.authed=false; var a=document.querySelector("#loginOverlay a.btn"); if(a) a.href="/manage-panel?next="+encodeURIComponent(location.pathname+location.search); $("loginOverlay").classList.remove("hidden"); var cs=$("calcSec"); if(cs) cs.classList.add("hidden"); resetTransientState(); setConn(false,"未登录"); }

  async function loadData(){
    var res;
    try{ res=await fetch("/api/signals",{credentials:"include",cache:"no-store"}); }
    catch(e){ setConn(false,"请求失败"); return; }
    if(res.status===401){ showLogin(); return; }
    if(res.status===404){ setConn(false,"无数据"); var cs2=$("calcSec"); if(cs2) cs2.classList.add("hidden"); resetTransientState(); $("content").innerHTML='<div class="section"><div class="briefcard full"><p>暂无信号数据，请点右上角「刷新」触发一次流水线。</p></div></div>'; return; }
    if(!res.ok){ setConn(false,"HTTP "+res.status); return; }
    var data=await res.json();
    STATE.data=data; STATE.version=data.version; STATE.authed=true;
    $("loginOverlay").classList.add("hidden");
    renderAll(data); hideBanner(); loadHistory();
  }
  async function loadHistory(){
    try{ var res=await fetch("/news/history",{credentials:"include",cache:"no-store"}); if(!res.ok) return; var j=await res.json();
      var h=renderHistory(j.history||[]); if(h){ var c=$("content"); if(c) c.insertAdjacentHTML("beforeend",h); } }catch(e){}
  }
  function showBanner(){ $("banner").classList.remove("hidden"); }
  function hideBanner(){ $("banner").classList.add("hidden"); }

  async function poll(){
    if(!STATE.authed||STATE.polling) return; STATE.polling=true;
    try{ var res=await fetch("/api/signals/status",{credentials:"include",cache:"no-store"});
      if(res.status===401){ showLogin(); return; }
      if(res.ok){ var s=await res.json();
        if(s.is_running){ var sp=$("stepPill"); sp.classList.remove("hidden"); sp.className="pill run"; sp.textContent="⏳ "+(s.current_step||"运行中"); }
        else { $("stepPill").classList.add("hidden"); }
        setConn(true,"已连接");
        var v=(s.version!=null?s.version:s.latest_version);
        if(v!=null && v>STATE.version){ showBanner(v); }
      }
    }catch(e){ setConn(false,"轮询失败"); } finally{ STATE.polling=false; }
  }

  async function manualRefresh(){
    var btn=$("refreshBtn"); btn.disabled=true; btn.textContent="⏳ 启动中";
    try{ var res=await fetch("/api/signals/refresh",{method:"POST",credentials:"include"});
      if(res.status===202){ btn.textContent="⏳ 运行中"; waitUntilDone(); }
      else if(res.status===409){ btn.textContent="⏳ 已在运行"; waitUntilDone(); }
      else if(res.status===401){ showLogin(); btn.disabled=false; btn.textContent="↻ 刷新"; }
      else { btn.disabled=false; btn.textContent="↻ 刷新"; }
    }catch(e){ btn.disabled=false; btn.textContent="↻ 刷新"; }
  }
  async function waitUntilDone(){
    var tries=0;
    var iv=setInterval(async function(){ tries++;
      try{ var s=await fetch("/api/signals/status",{credentials:"include",cache:"no-store"}).then(function(r){return r.json();});
        var sp=$("stepPill"); sp.classList.remove("hidden"); sp.className="pill run"; sp.textContent="⏳ "+(s.current_step||"运行中");
        if(!s.is_running){ clearInterval(iv); sp.classList.add("hidden"); var b=$("refreshBtn"); b.disabled=false; b.textContent="↻ 刷新";
          var v=(s.version!=null?s.version:0); if(v>STATE.version){ await loadData(); } }
      }catch(e){ if(tries>120){clearInterval(iv);var b2=$("refreshBtn");b2.disabled=false;b2.textContent="↻ 刷新";} }
      if(tries>240){ clearInterval(iv); }
    },3000);
  }

  async function boot(){
    try{ var st=await fetch("/api/auth/status",{credentials:"include",cache:"no-store"}).then(function(r){return r.json();});
      if(!st||!st.authenticated){ showLogin(); return; } }catch(e){}
    await loadData(); STATE.timer=setInterval(poll,12000);
  }
  $("refreshBtn").addEventListener("click",manualRefresh);
  $("manualTradeBtn").addEventListener("click",function(){ openTradeForm(null); });
  $("applyBtn").addEventListener("click",function(){ loadData(); });
  boot();
})();
</script>
</body>
</html>
"""
