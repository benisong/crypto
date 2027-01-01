"""
稳健波段派 AI 投研简报
"""
import json
from typing import Dict, Any, List, Optional

import httpx

from netutil import make_async_client
from storage import get_config_value


SYSTEM_PROMPT = """你是一名资深加密货币量化分析师，具有丰富的宏观经济和技术分析经验。

**核心原则**：
1. **严禁篡改数学模型算出的价格与点位** - 你收到的技术指标、入场区间、止损止盈位都是经过严格计算的，不得修改或"优化"这些数值
2. **攻守兼备的客观风格** - 既不盲目喊单追高，也不允许用"建议观望、多看少动"敷衍有盈亏比的机会
3. **交叉印证** - 按"宏观调控 → 华尔街资金 → 巨头动向 → 盘面技术面"顺序分析，寻找共振或分歧
4. **严禁编造新闻** - 如果某频道显示"暂无重要新闻"，该频道的分析必须直接输出"暂无最新资讯"，不得自行补充、推测或引用任何未在输入中出现的新闻事件

**分析流程**：
1. 宏观调控层：美联储政策、CPI数据、利率预期如何影响风险资产
2. 华尔街资金层：机构ETF流入流出、传统金融巨头的加密布局
3. 加密巨头层：MicroStrategy、Tether等巨头动作，以及SEC监管动态
4. 市场情绪层：恐慌贪婪指数反映的群体情绪
5. 技术面层：结合上述背景，解读数学模型给出的信号

**输出要求**：
- 对每个币种，输出一段简洁的中文分析（100-200字）
- 如果数学模型给出了"等回踩关注"或"等反弹关注"，不要改成"建议观望"，而是明确说明为什么要等、等什么位置
- 如果有明确的入场区间、止损止盈位，直接引用原始数值，不要"建议稍微调整"
- 语气客观专业，避免情绪化表达
"""


def _strip_code_fence(text: str) -> str:
    """去掉模型输出外层的 markdown 代码围栏"""
    text = text.strip()
    if text.startswith("```"):
        first_nl = text.find("\n")
        text = text[first_nl + 1:] if first_nl != -1 else text[3:]
    if text.endswith("```"):
        text = text[:-3]
    return text.strip()


def _extract_json(text: str) -> Dict[str, Any]:
    """
    解析模型返回的 JSON，容忍代码围栏和 JSON 前后的说明文字。
    解析失败时抛 json.JSONDecodeError。
    """
    text = _strip_code_fence(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 模型可能在 JSON 前后附带说明文字，截取最外层对象再解析
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise
        return json.loads(text[start:end + 1])


async def call_llm(messages: List[Dict[str, str]]) -> str:
    """
    调用 OpenAI 兼容接口（流式读取）

    推理模型（如 deepseek-v4.1-flash）生成 2000 token 时实际耗时可能超过 1 分钟，
    非流式请求在服务端生成完毕前不会发出任何字节，45s 读超时必然误杀。
    改为流式后，只要 token 持续到达就不会触发读超时。
    """
    llm_base_url = get_config_value("llm_base_url", "https://api.deepseek.com/v1")
    llm_api_key = get_config_value("llm_api_key", "")
    llm_model = get_config_value("llm_model", "deepseek-chat")

    if not llm_api_key:
        raise ValueError("LLM API Key 未配置")

    url = f"{llm_base_url.rstrip('/')}/chat/completions"

    payload = {
        "model": llm_model,
        "messages": messages,
        "temperature": 0.3,
        # 推理模型的 reasoning_tokens 也计入 max_tokens，2000 容易把 JSON 输出截断
        "max_tokens": 4096,
        "stream": True,
    }

    headers = {
        "Authorization": f"Bearer {llm_api_key}",
        "Content-Type": "application/json"
    }

    # 连接/写入用短超时；read 是「两个数据块之间」的间隔，不是总耗时
    timeout = httpx.Timeout(connect=15.0, read=180.0, write=30.0, pool=15.0)

    last_err = None
    for attempt in range(2):
        try:
            async with make_async_client(timeout=timeout) as client:
                async with client.stream("POST", url, json=payload, headers=headers) as response:
                    response.raise_for_status()
                    content_type = response.headers.get("content-type", "")

                    if "text/event-stream" not in content_type:
                        # 上游忽略了 stream 参数，按普通 JSON 响应兜底处理
                        result = json.loads((await response.aread()).decode("utf-8"))
                        content = (result["choices"][0]["message"].get("content") or "").strip()
                    else:
                        parts: List[str] = []
                        finish_reason = None
                        async for line in response.aiter_lines():
                            if not line.startswith("data:"):
                                continue
                            data = line[5:].strip()
                            if not data or data == "[DONE]":
                                continue
                            try:
                                chunk = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            choices = chunk.get("choices") or []
                            if not choices:
                                continue
                            if choices[0].get("finish_reason"):
                                finish_reason = choices[0]["finish_reason"]
                            delta = choices[0].get("delta") or {}
                            piece = delta.get("content")
                            if piece:
                                parts.append(piece)
                        content = "".join(parts).strip()
                        if finish_reason == "length" and content:
                            # 输出被截断，但如果恰好是完整 JSON（或可容错提取），仍然可用
                            try:
                                _extract_json(content)
                            except Exception:
                                raise ValueError(f"LLM 输出被截断（finish_reason=length，已输出 {len(content)} 字符）")

                    if not content:
                        raise ValueError("LLM 返回空内容（可能被截断或触发推理模式）")
                    return content
        except Exception as e:
            last_err = e
            if attempt == 0:
                import asyncio as _asyncio
                await _asyncio.sleep(2)
    raise Exception(f"LLM 调用失败: {type(last_err).__name__}: {last_err}")



PLAN_REVIEW_SYSTEM_PROMPT = """你是一名资深加密货币量化交易复核分析师，任务是复核系统数学模型已经生成的程序下单建议。你只做复核与解读，不生成新建议，也不修改系统给定的任何数值。

核心规则：
1. 输入中的所有指标、点位、仓位、盈亏比都是程序计算后的结果。严禁自行重新计算、推算或修改任何指标、价格、点位与仓位，只能直接引用给定数值；缺少某字段时写“数据缺失”，不得自行计算补充。
2. 严禁编造新闻、事件或数据；情报为“暂无”时只能写暂无，不得根据常识补充或推断。
3. 4H 趋势只基于 30m 聚合的已收盘 K 线；实时价（source=ticker）仅用于短期位置判断，引用时必须带上来源（ticker）与所属 30m 区间。
4. 结论必须三选一：支持执行（support）/ 谨慎执行（caution）/ 不建议执行（oppose），禁止用“建议观望”等模糊措辞敷衍。
5. 用系统给定的点位表述执行条件与失效条件（如“回踩 X 限价成交”“跌破 Y 取消”），不得自创点位。
6. 必须跨周期综合：4H 看趋势背景，1H 看位置与时机，两者冲突必须指出。若提供了 BTC 参照，仅用于判断大盘风向，不替代目标币种自身结构。

固定检查流程（6 项，每项给出 pass / warn / fail 及不超过 60 字的依据）：
1. trend 跨周期趋势一致：目标币种 4H 方向/趋势强度/ADX/EMA 排列、1H 方向/EMA 排列是否与建议方向一致；4H 与 1H 互相冲突记 warn；任一周期明确与建议方向相反记 fail；ADX<20 记 warn。
2. btc BTC 参照（仅当建议币种不是 BTC/USDT）：BTC 的 4H/1H 方向与建议方向明显相反记 warn，一致或中性记 pass；建议币种是 BTC 时记 pass 并注明“建议币种即 BTC，无需参照”。
3. timing 入场位置：实时价是否已触及或越过止损或止盈1（越过记 fail）；限价单回踩位是否位于止损与现价之间；1H RSI 极端（>75 或 <25）且与方向相反记 warn；明显追高/追低记 warn。
4. derivatives 衍生品：衍生品否决记 fail；拥挤方向与建议方向相反记 fail；资金费率/基差/量比异常或出现背离警告记 warn；无数据记 pass 并注明“数据缺失”。
5. news 情报情绪：情报或恐慌贪婪指数中是否存在与建议方向直接相反的重大信号（有则记 warn；无相关写“暂无”，禁止编造或推断）。
6. risk 风险测算：盈亏比 < 1.5 记 fail；止损距离不在 2%–4% 区间记 warn；最大亏损占账户余额 > 2% 记 warn；信号超过 150 分钟或数据过期记 fail。

判定算法（必须严格执行）：
- 任一检查为 fail → verdict = "oppose"
- 无 fail 且 warn ≥ 2 → verdict = "caution"
- 无 fail 且 warn ≤ 1 → verdict = "support"

输出必须为严格 JSON：
{
  "verdict": "support|caution|oppose",
  "checks": [
    {"key": "trend", "status": "pass|warn|fail", "detail": "..."},
    {"key": "btc", "status": "pass|warn|fail", "detail": "..."},
    {"key": "timing", "status": "pass|warn|fail", "detail": "..."},
    {"key": "derivatives", "status": "pass|warn|fail", "detail": "..."},
    {"key": "news", "status": "pass|warn|fail", "detail": "..."},
    {"key": "risk", "status": "pass|warn|fail", "detail": "..."}
  ],
  "risks": ["最多 3 条主要风险"],
  "execution_condition": "用系统点位表述的执行条件",
  "invalidation": "用系统点位表述的建议失效/取消条件",
  "text": "完整中文复核点评，字数不限，充分展开（一般 300–600 字），覆盖趋势、时机、衍生品、情报、风险与执行建议"
}
"""

_DIR_CN = {"bullish": "多头", "bearish": "空头", "neutral": "震荡", "long": "多头", "short": "空头"}


def _fmt_signal_block(mode: str, sig: Optional[Dict[str, Any]]) -> str:
    """把程序算好的某周期信号整理成文本（只引用已有字段，不给原始 K 线）。"""
    label = mode.upper()
    if not sig:
        return f"【{label} 信号】数据缺失"
    if sig.get("error"):
        return f"【{label} 信号】异常：{sig.get('error')}"
    mode_key = str(sig.get("strategy_mode") or mode).lower()
    if mode_key == "1h":
        d = sig.get("direction") or sig.get("direction_4h") or {}
        dir_label = "1H 方向"
        ema = (f"EMA9 {_fmt_price(d.get('ema9'))} / EMA21 {_fmt_price(d.get('ema21'))} / "
               f"EMA55 {_fmt_price(d.get('ema55'))}")
        atr_val = d.get("atr")
    else:
        d = sig.get("direction_4h") or sig.get("direction") or {}
        dir_label = "4H 方向"
        ema = (f"EMA21 {_fmt_price(d.get('ema21'))} / EMA55 {_fmt_price(d.get('ema55'))} / "
               f"EMA144 {_fmt_price(d.get('ema144'))}")
        atr_val = d.get("atr_4h")
    t1 = sig.get("timing_1h") or {}
    rl = sig.get("risk_levels") or {}
    lines = [
        f"【{label} 信号】（strategy_mode={mode_key}）",
        f"- {dir_label}: {_DIR_CN.get(d.get('direction'), d.get('direction') or '未知')}；"
        f"趋势强度 {d.get('trend_strength', '未知')}；ADX {_fmt_ind(d.get('adx'), 1)}；"
        f"ATR {_fmt_price(atr_val)}；结构 {d.get('structure', '—')}",
        f"- {label} EMA: {ema}",
    ]
    if d.get("reasons"):
        lines.append(f"- 方向依据: {'；'.join(str(x) for x in d.get('reasons')[:4])}")
    lines += [
        f"- 1H RSI {_fmt_ind(t1.get('rsi'), 1)}（{t1.get('rsi_signal', '')}）；"
        f"1H MACD柱 {_fmt_macd(t1.get('macd_hist'))}（{t1.get('macd_signal', '')}）；"
        f"1H 布林 {t1.get('bb_position', '')}（%B {_fmt_ind(t1.get('bb_pct_b'), 2)}）",
        f"- 最新收盘价（30m 聚合）: ${_fmt_price(t1.get('close') or sig.get('current_price'))}",
        f"- 标记: wait_for_pullback={bool(sig.get('wait_for_pullback'))}; "
        f"trend_conflict={bool(sig.get('trend_conflict'))}; "
        f"consolidation_breakout={bool(sig.get('consolidation_breakout'))}",
        f"- 程序风险位: 止损 {_fmt_price(rl.get('stop_loss'))} / 止盈1 {_fmt_price(rl.get('take_profit_1'))} / "
        f"止盈2 {_fmt_price(rl.get('take_profit_2'))}",
    ]
    if sig.get("warnings"):
        lines.append(f"- 程序告警: {'；'.join(str(x) for x in sig.get('warnings')[:5])}")
    rt = sig.get("realtime") or {}
    if rt:
        pos = rt.get("position") or {}
        bits = []
        for k, lb in (("vs_last_close_pct", "较最新30m收盘"), ("vs_ema21_pct", "距EMA21"),
                      ("vs_stop_loss_pct", "距止损"), ("vs_tp1_pct", "距止盈1"), ("vs_tp2_pct", "距止盈2")):
            if pos.get(k) is not None:
                bits.append(f"{lb} {pos[k]:+.2f}%")
        if pos.get("bb_pct_b") is not None:
            bits.append(f"布林{pos.get('bb_zone', '')}（%B {pos['bb_pct_b']:.2f}）")
        lines.append(
            f"- 实时价（仅短期参照）: ${_fmt_price(rt.get('price'))}；source={rt.get('source')}；"
            f"ts={rt.get('ts')}；交易所={rt.get('exchange') or sig.get('data_source')}；"
            f"30m区间 {rt.get('kline_range')}；" + "；".join(bits)
        )
    dv = sig.get("derivatives") or {}
    if dv:
        if dv.get("available") is False and not dv.get("disabled"):
            lines.append("- 衍生品: 数据不可用（数据缺失）")
        else:
            dv_line = (
                f"- 衍生品: 资金费率 {_fmt_ind(dv.get('funding_rate_pct'), 4)}%；"
                f"OI {_fmt_ind(dv.get('open_interest'), 0)}；OI 短周期变化 {_fmt_ind(dv.get('open_interest_change_pct'), 2)}%；"
                f"基差 {_fmt_ind(dv.get('basis_pct'), 3)}%；量比 {_fmt_ind(dv.get('volume_ratio'), 2)}；"
                f"多空比 {_fmt_ind(dv.get('long_short_ratio'), 2)}；拥挤度 {dv.get('crowding_label') or '—'}"
            )
            lines.append(dv_line)
            if dv.get("divergence_warnings"):
                lines.append(f"- 衍生品背离警告: {'；'.join(str(x) for x in dv.get('divergence_warnings')[:3])}")
            ins = dv.get("insights") or {}
            for it in (ins.get("items") or [])[:6]:
                lines.append(f"- 衍生品解读·{it.get('label', '')}: {it.get('value', '')}；{it.get('reading', '')}")
    if sig.get("derivatives_veto"):
        lines.append(f"- 衍生品否决: 是（{sig.get('veto_reason') or '衍生品否决'}）")
    return "\n".join(lines)


def build_plan_review_user_prompt(
    mode: str,
    plan: Dict[str, Any],
    target_signals: Dict[str, Optional[Dict[str, Any]]],
    btc_signals: Optional[Dict[str, Optional[Dict[str, Any]]]],
    intelligence: Dict[str, Any],
    fear_greed: Dict[str, Any],
) -> str:
    best = plan.get("best") or {}
    symbol = best.get("symbol") or ""
    direction = _DIR_CN.get(best.get("direction"), best.get("direction") or "")
    entry_type = "限价挂单" if best.get("entry_type") == "limit" else "现价"
    lines = [
        "请复核以下程序下单建议。所有数值均为程序计算结果，只做引用与判断，不要重算。",
        "",
        "【程序下单建议（程序已计算）】",
        f"- 测算模式: {mode.upper()}",
        f"- 币种: {symbol}；方向: {direction}；入场方式: {entry_type}",
        f"- 入场价: ${_fmt_price(best.get('entry_price'))}；实时价: ${_fmt_price(best.get('live_price'))}",
        f"- 保证金: {_fmt_ind(best.get('margin'), 2)}；数量: {_fmt_ind(best.get('qty'), 4)}；名义价值: {_fmt_ind(best.get('notional'), 2)}",
        f"- 止损: ${_fmt_price(best.get('stop_loss'))}；止盈1: ${_fmt_price(best.get('take_profit_1'))}；止盈2: ${_fmt_price(best.get('take_profit_2'))}",
        f"- 盈亏比: {_fmt_ind(best.get('rr'), 2)}；最大亏损: {_fmt_ind(best.get('max_loss'), 2)}"
        f"（占余额 {_fmt_ind(best.get('loss_pct_of_balance'), 3)}%）；止损距离: {_fmt_ind(best.get('sl_dist_pct'), 3)}%；ADX: {_fmt_ind(best.get('adx'), 1)}",
        f"- 程序备注: {'；'.join(str(x) for x in (best.get('notes') or [])) or '无'}",
        f"- 计划告警: {'；'.join(str(x) for x in (plan.get('warnings') or [])) or '无'}",
        f"- 其他跳过原因: {'；'.join(str(x.get('reasons')) for x in (plan.get('skips') or [])[:3]) if plan.get('skips') else '无'}",
        "",
        f"【目标币种 {symbol} 跨周期信号（程序计算结果）】",
        _fmt_signal_block("4h", (target_signals or {}).get("4h")),
        "",
        _fmt_signal_block("1h", (target_signals or {}).get("1h")),
        "",
    ]
    if symbol and symbol != "BTC/USDT":
        lines.append("【BTC/USDT 参照信号（仅作风向参考，不替代目标币种结构）】")
        lines.append(_fmt_signal_block("4h", (btc_signals or {}).get("4h")))
        lines.append("")
        lines.append(_fmt_signal_block("1h", (btc_signals or {}).get("1h")))
    else:
        lines.append("【BTC 参照】建议币种即 BTC/USDT，无需额外参照。")
    lines += ["", "【市场背景（程序已整理）】"]
    fg_today = (fear_greed or {}).get("today") or {}
    if fg_today:
        lines.append(f"- 恐慌贪婪指数: {fg_today.get('value')}（{fg_today.get('classification', '')}）")
    else:
        lines.append("- 恐慌贪婪指数: 数据缺失")
    for key, label in (("fed_macro", "美联储·宏观"), ("wall_street", "华尔街·机构"), ("crypto_giants", "加密巨头·监管")):
        items = (intelligence or {}).get(key) or []
        lines.append(f"- {label}情报:")
        if items:
            for it in items[:5]:
                lines.append(f"  - {it.get('tag', '')} {it.get('title', '')}")
        else:
            lines.append("  - 暂无")
    lines += [
        "",
        "【数据口径】",
        "- 以上指标、点位、实时价距离百分比均为程序计算结果；禁止自行计算或推算任何指标与点位。",
        "- 4H 方向、EMA、ADX、ATR 只基于 30m 聚合的已收盘 K 线；实时价（ticker）仅作 1H/短期参照。",
        "- 两个周期的数据时间可能不同：本次测算只刷新了所选的模式，另一周期来自最近一版信号。",
        "",
        "请严格按系统提示词中的 6 项检查流程与判定算法输出 JSON。",
    ]
    return "\n".join(lines)


async def generate_plan_review(
    mode: str,
    plan: Dict[str, Any],
    target_signals: Dict[str, Optional[Dict[str, Any]]],
    btc_signals: Optional[Dict[str, Optional[Dict[str, Any]]]],
    intelligence: Dict[str, Any],
    fear_greed: Dict[str, Any],
) -> Dict[str, Any]:
    """复核程序下单建议（只读程序算好的结果，不让 AI 重算）。"""
    if not get_config_value("enable_ai", True):
        return {"enabled": False, "error": "AI 分析已禁用"}
    user_prompt = build_plan_review_user_prompt(
        mode, plan, target_signals, btc_signals, intelligence, fear_greed
    )
    messages = [
        {"role": "system", "content": PLAN_REVIEW_SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]
    try:
        response = await call_llm(messages)
        result = _extract_json(response)
        if not isinstance(result, dict) or "verdict" not in result:
            raise ValueError("AI 返回缺少 verdict")
        result["enabled"] = True
        return result
    except Exception as e:
        print(f"AI 复核失败: {e}")
        return {"enabled": True, "error": str(e)}


def _fmt_price(v) -> str:
    """价格按量级保留合理小数位，避免把 0.58034829 这类长尾喂给模型"""
    if v is None:
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    a = abs(x)
    if a >= 1000:
        return f"{x:,.2f}"
    if a >= 100:
        return f"{x:.2f}"
    if a >= 1:
        return f"{x:.3f}"
    if a >= 0.01:
        return f"{x:.4f}"
    return f"{x:.5f}"


def _fmt_ind(v, digits: int = 1) -> str:
    if v is None:
        return "—"
    try:
        return f"{float(v):.{digits}f}"
    except (TypeError, ValueError):
        return str(v)


def _fmt_macd(v) -> str:
    if v is None:
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if abs(x) >= 0.01:
        return f"{x:.4f}"
    return f"{x:.3g}"


async def generate_briefing(
    intelligence: Dict[str, List[Dict[str, str]]],
    fear_greed: Dict[str, Any],
    signals: Dict[str, Dict[str, Any]]
) -> Dict[str, Any]:
    """
    生成 AI 投研简报
    """
    enable_ai = get_config_value("enable_ai", True)

    if not enable_ai:
        return {
            "enabled": False,
            "macro_and_fed": "AI 分析已禁用",
            "wall_street_flow": "",
            "crypto_giants": "",
            "market_sentiment_label": "未知",
            "coins": {}
        }

    # 构建提示词
    # 1. 整理情报摘要
    fed_news = "\n".join([f"- {item['tag']} {item['title']}" for item in intelligence.get("fed_macro", [])[:5]])
    wall_street_news = "\n".join([f"- {item['tag']} {item['title']}" for item in intelligence.get("wall_street", [])[:5]])
    crypto_giants_news = "\n".join([f"- {item['tag']} {item['title']}" for item in intelligence.get("crypto_giants", [])[:5]])

    # 2. 恐慌贪婪指数
    fg_today = fear_greed.get("today", {})
    fg_label = fg_today.get("classification", "未知") if fg_today else "未知"
    fg_value = fg_today.get("value", 0) if fg_today else 0

    # 3. 币种技术信号
    signals_summary = ""
    realtime_lines: List[str] = []
    for symbol, signal in signals.items():
        if "error" in signal:
            signals_summary += f"\n{symbol}: 数据异常"
            continue

        # 兼容 V2（direction_4h/timing_1h）、v4 1H（direction/timing_1h）与旧结构
        strategy_mode = signal.get("strategy_mode", "4h")
        d4 = signal.get("direction_4h") or (signal.get("direction") if strategy_mode == "1h" else None) or {}
        t1 = signal.get("timing_1h") or {}
        if d4 or t1:
            _dir_map = {"bullish": "多头", "bearish": "空头", "neutral": "震荡"}
            status = _dir_map.get(d4.get("direction"), "未知")
            direction_label = "1H 方向" if strategy_mode == "1h" else "4H 方向"
            if strategy_mode == "1h":
                ema_line = (
                    f"- 1H EMA: EMA9 {_fmt_price(d4.get('ema9'))} / "
                    f"EMA21 {_fmt_price(d4.get('ema21'))} / EMA55 {_fmt_price(d4.get('ema55'))}"
                )
            else:
                ema_line = (
                    f"- 4H EMA: EMA21 {_fmt_price(d4.get('ema21'))} / "
                    f"EMA55 {_fmt_price(d4.get('ema55'))} / EMA144 {_fmt_price(d4.get('ema144'))}"
                )
            price = t1.get("close", signal.get("current_price"))
            rt = signal.get("realtime") or {}
            rt_pos = rt.get("position") or {}
            if rt:
                bits = []
                if rt_pos.get("vs_last_close_pct") is not None:
                    bits.append(f"较最新30m收盘 {rt_pos['vs_last_close_pct']:+.2f}%")
                if rt_pos.get("vs_ema21_pct") is not None:
                    side = "上方" if rt_pos["vs_ema21_pct"] >= 0 else "下方"
                    bits.append(f"1H EMA21 {side} {abs(rt_pos['vs_ema21_pct']):.2f}%")
                if rt_pos.get("bb_pct_b") is not None:
                    bits.append(f"布林带{rt_pos.get('bb_zone', '')}（%B {rt_pos['bb_pct_b']:.2f}）")
                if rt_pos.get("vs_stop_loss_pct") is not None:
                    bits.append(f"距止损 {rt_pos['vs_stop_loss_pct']:+.2f}%")
                if rt_pos.get("vs_tp1_pct") is not None:
                    bits.append(f"距止盈1 {rt_pos['vs_tp1_pct']:+.2f}%")
                if rt_pos.get("vs_tp2_pct") is not None:
                    bits.append(f"距止盈2 {rt_pos['vs_tp2_pct']:+.2f}%")
                realtime_lines.append(
                    f"- {symbol}: ${_fmt_price(rt.get('price'))}"
                    f"（{rt.get('source')}，{rt.get('ts')}，所属30m区间 {rt.get('kline_range')}；"
                    + "；".join(bits) + "）"
                )
            signals_summary += f"""
{symbol}:
- {direction_label}: {status}（策略 {strategy_mode}，趋势强度 {d4.get('trend_strength', '未知')}, ADX {_fmt_ind(d4.get('adx'), 1)}）
{ema_line}
- 1H RSI: {_fmt_ind(t1.get('rsi'), 1)}（{t1.get('rsi_signal', '')}）
- 1H MACD柱: {_fmt_macd(t1.get('macd_hist'))}（{t1.get('macd_signal', '')}）
- 1H 布林带位置: {t1.get('bb_position', '')}（%B {_fmt_ind(t1.get('bb_pct_b'), 2)}）
- 最新收盘价（30m 聚合）: ${_fmt_price(price)}
"""
        else:
            signals_summary += f"""
{symbol}:
- 状态: {signal.get('status', '未知')}
- 综合评分: {signal.get('total_score')}
- 当前价格: ${signal.get('current_price')}
"""
        if signal.get("wait_for_pullback"):
            signals_summary += "- 提示: 建议等待回踩/反弹再入场\n"
        if signal.get("entry_zone"):
            ez = signal["entry_zone"]
            signals_summary += f"- 建议入场区间: ${_fmt_price(ez['entry_lower'])} - ${_fmt_price(ez['entry_upper'])}\n"

        if (signal.get("risk_levels") or {}).get("stop_loss"):
            rl = signal["risk_levels"]
            signals_summary += f"- 止损: ${_fmt_price(rl.get('stop_loss'))}, 止盈1: ${_fmt_price(rl.get('take_profit_1'))}, 止盈2: ${_fmt_price(rl.get('take_profit_2'))}\n"
            if rl.get("risk_reward_ratio") is not None:
                signals_summary += f"- 盈亏比: {_fmt_ind(rl.get('risk_reward_ratio'), 2)}, 仓位: {rl.get('position_size')}\n"

    realtime_summary = "\n".join(realtime_lines) if realtime_lines else "暂无实时价"

    # 构建完整 prompt
    user_prompt = f"""
请基于以下信息，生成一份投研简报（JSON 格式）：

**宏观与美联储动态**:
{fed_news if fed_news else "暂无重要新闻"}

**华尔街与机构资金**:
{wall_street_news if wall_street_news else "暂无重要新闻"}

**加密巨头与监管**:
{crypto_giants_news if crypto_giants_news else "暂无重要新闻"}

**市场情绪**:
- 恐慌贪婪指数: {fg_value} ({fg_label})

**技术面信号**（4H/1H 指标基于数据库 30m 已收盘 K 线聚合）:
{signals_summary}

**实时参照价（仅用于 1H/短期判断，禁止用于推导 4H 趋势）**:
{realtime_summary}

**数据口径**:
- 4H 方向、EMA/ADX/ATR 等指标只基于 30m 聚合的已收盘 K 线；不得用实时价推导或修改 4H 趋势结论。
- 实时价仅作为 1H/短期入场时机的参照；引用实时价时必须说明其所属 30m 区间和来源（ticker）。

**输出格式**（严格 JSON）:
{{
  "macro_and_fed": "宏观与美联储分析（50-100字）",
  "wall_street_flow": "华尔街资金流向分析（50-100字）",
  "crypto_giants": "加密巨头与监管动向分析（50-100字）",
  "market_sentiment_label": "市场整体情绪标签（极度恐慌/恐慌/中性/贪婪/极度贪婪）",
  "coins": {{
    "BTC/USDT": "BTC 分析（100-200字，包含对技术信号的解读）",
    "ETH/USDT": "ETH 分析（100-200字）",
    ...
  }}
}}

注意：
1. 不要修改技术指标给出的价格和点位
2. 如果信号是"等回踩关注"，明确说明等什么位置，不要敷衍成"观望"
3. 保持客观专业，避免过度乐观或悲观
4. 引用数字时必须保持给定精度：指标 1 位小数、%B 2 位小数、价格按给定格式；禁止在正文里输出超过 4 位小数的长尾数字
"""

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt}
    ]

    try:
        response = await call_llm(messages)

        # 解析 JSON（容忍代码围栏和前后说明文字）
        briefing = _extract_json(response)
        briefing["enabled"] = True

        return briefing

    except Exception as e:
        print(f"AI 分析失败: {e}")
        # 降级返回
        return {
            "enabled": True,
            "error": str(e),
            "macro_and_fed": "AI 分析暂时不可用",
            "wall_street_flow": "",
            "crypto_giants": "",
            "market_sentiment_label": fg_label,
            "coins": {symbol: "分析失败" for symbol in signals.keys()}
        }
