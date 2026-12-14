"""
稳健波段派 AI 投研简报
"""
import json
from typing import Dict, Any, List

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


async def call_llm(messages: List[Dict[str, str]]) -> str:
    """
    调用 OpenAI 兼容接口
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
        "max_tokens": 2000
    }

    headers = {
        "Authorization": f"Bearer {llm_api_key}",
        "Content-Type": "application/json"
    }

    last_err = None
    for attempt in range(2):
        try:
            async with make_async_client(timeout=45) as client:
                response = await client.post(url, json=payload, headers=headers)
                response.raise_for_status()

                result = response.json()
                content = result["choices"][0]["message"].get("content")
                if not content:
                    raise ValueError("LLM 返回空内容（可能被截断或触发推理模式）")
                return content
        except Exception as e:
            last_err = e
            if attempt == 0:
                import asyncio as _asyncio
                await _asyncio.sleep(2)
    raise Exception(f"LLM 调用失败: {type(last_err).__name__}: {last_err}")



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
    for symbol, signal in signals.items():
        if "error" in signal:
            signals_summary += f"\n{symbol}: 数据异常"
            continue

        # 兼容 V2（direction_4h/timing_1h）与旧结构（status/total_score）
        d4 = signal.get("direction_4h") or {}
        t1 = signal.get("timing_1h") or {}
        if d4 or t1:
            _dir_map = {"bullish": "多头", "bearish": "空头", "neutral": "震荡"}
            status = _dir_map.get(d4.get("direction"), "未知")
            price = t1.get("close", signal.get("current_price"))
            signals_summary += f"""
{symbol}:
- 4H 方向: {status}（趋势强度 {d4.get('trend_strength', '未知')}, ADX {_fmt_ind(d4.get('adx'), 1)}）
- 4H EMA: EMA21 {_fmt_price(d4.get('ema21'))} / EMA55 {_fmt_price(d4.get('ema55'))} / EMA144 {_fmt_price(d4.get('ema144'))}
- 1H RSI: {_fmt_ind(t1.get('rsi'), 1)}（{t1.get('rsi_signal', '')}）
- 1H MACD柱: {_fmt_macd(t1.get('macd_hist'))}（{t1.get('macd_signal', '')}）
- 1H 布林带位置: {t1.get('bb_position', '')}（%B {_fmt_ind(t1.get('bb_pct_b'), 2)}）
- 当前价格: ${_fmt_price(price)}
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

**技术面信号**:
{signals_summary}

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

        # 尝试解析 JSON
        # 移除可能的 markdown 代码块标记
        response = response.strip()
        if response.startswith("```json"):
            response = response[7:]
        if response.startswith("```"):
            response = response[3:]
        if response.endswith("```"):
            response = response[:-3]
        response = response.strip()

        briefing = json.loads(response)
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
