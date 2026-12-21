"""衍生品数据解读（规则模板）：把原始指标翻译成「一般含义 + 当前判断」。纯函数，不做 IO。"""
from typing import Any, Dict, List, Optional


def _f(v: Any) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _item(key: str, label: str, value: str, meaning: str, reading: str, tone: str) -> Dict[str, str]:
    return {
        "key": key,
        "label": label,
        "value": value,
        "meaning": meaning,
        "reading": reading,
        "tone": tone,
    }


def build_derivative_insights(snapshot: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    """根据衍生品快照生成 6 项解读与一句整体倾向。缺字段的项直接跳过。"""
    items: List[Dict[str, str]] = []

    # 1. 资金费率
    funding = _f(snapshot.get("funding_rate_pct"))
    f_high = float(cfg.get("funding_rate_high_pct", 0.05))
    f_low = float(cfg.get("funding_rate_low_pct", -0.05))
    if funding is not None:
        if funding >= f_high:
            tone = "risk"
            reading = f"资金费率 {funding:+.4f}% 偏高：多头拥挤，多头持仓成本高，追多风险大"
        elif funding <= f_low:
            tone = "risk"
            reading = f"资金费率 {funding:+.4f}% 偏低：空头拥挤，空头持仓成本高，逼空风险大"
        elif funding > 0.01:
            tone = "bullish"
            reading = f"资金费率 {funding:+.4f}% 为正：多头略占优，看多情绪偏强但未拥挤"
        elif funding < -0.01:
            tone = "bearish"
            reading = f"资金费率 {funding:+.4f}% 为负：空头略占优，看空情绪偏强但未拥挤"
        else:
            tone = "neutral"
            reading = f"资金费率 {funding:+.4f}% 接近 0：多空成本均衡，情绪中性"
        items.append(_item(
            "funding", "资金费率", f"{funding:+.4f}%",
            "资金费率是多空之间的付费：正值=多头付空头（看多占优），负值=空头付多头（看空占优）；±0.05% 以上算拥挤。",
            reading, tone,
        ))

    # 2. 价量仓组合（24h 价格变化 + 24h OI 变化 四象限）
    perp_chg = _f(snapshot.get("perp_change_24h_pct"))
    oi_chg = _f(snapshot.get("open_interest_change_24h_pct"))
    price_high = float(cfg.get("price_change_high_pct", 3.0))
    oi_high = float(cfg.get("oi_change_24h_high_pct", 10.0))
    if perp_chg is not None and oi_chg is not None:
        up = perp_chg >= price_high
        down = perp_chg <= -price_high
        oi_up = oi_chg >= oi_high
        oi_down = oi_chg <= -oi_high
        if up and oi_up:
            tone, reading = "bullish", f"涨 {perp_chg:+.2f}% 且 OI {oi_chg:+.2f}%：新多入场，趋势增强"
        elif up and oi_down:
            tone, reading = "risk", f"涨 {perp_chg:+.2f}% 但 OI {oi_chg:+.2f}% 下降：空头回补上涨，持续性存疑"
        elif down and oi_up:
            tone, reading = "bearish", f"跌 {perp_chg:+.2f}% 且 OI {oi_chg:+.2f}% 上升：新空入场，注意逼空"
        elif down and oi_down:
            tone, reading = "bearish", f"跌 {perp_chg:+.2f}% 且 OI {oi_chg:+.2f}% 下降：多头去杠杆，抛压释放中"
        elif abs(perp_chg) < price_high and abs(oi_chg) < oi_high:
            tone, reading = "neutral", f"价格 {perp_chg:+.2f}%、OI {oi_chg:+.2f}% 变化都不大，驱动信号不强"
        else:
            tone, reading = "neutral", f"价格 {perp_chg:+.2f}%、OI {oi_chg:+.2f}% 未形成一致的价量仓组合"
        items.append(_item(
            "price_oi", "价量仓组合", f"价 {perp_chg:+.2f}% · OI {oi_chg:+.2f}%",
            "价格与持仓量（OI）的 24h 变化组合用于判断行情驱动：涨+OI增=新多入场；涨+OI降=空头回补（持续性存疑）；跌+OI增=新空入场；跌+OI降=多头去杠杆。",
            reading, tone,
        ))

    # 3. OI 短周期变化（相对上次采集）
    oi_short = _f(snapshot.get("open_interest_change_pct"))
    oi_high_short = float(cfg.get("oi_change_high_pct", 3.0))
    if oi_short is not None:
        if oi_short >= oi_high_short:
            tone, reading = "risk", f"OI 短周期 {oi_short:+.2f}%：新仓位进场明显，波动可能放大"
        elif oi_short <= -oi_high_short:
            tone, reading = "neutral", f"OI 短周期 {oi_short:+.2f}%：仓位离场，趋势可能降温"
        else:
            tone, reading = "neutral", f"OI 短周期 {oi_short:+.2f}%：变化不大，仓位稳定"
        items.append(_item(
            "oi_short", "OI 短周期变化", f"{oi_short:+.2f}%",
            "短周期 OI 变化（相对上次采集）：上升说明有新仓位进场、波动可能放大；下降说明仓位离场、趋势可能降温。",
            reading, tone,
        ))

    # 4. 多空比
    lsr = _f(snapshot.get("long_short_ratio"))
    if lsr is not None and lsr > 0:
        if lsr >= 2.0:
            tone, reading = "risk", f"多空比 {lsr:.2f}：多头明显拥挤，反向警惕回调"
        elif lsr <= 0.5:
            tone, reading = "risk", f"多空比 {lsr:.2f}：空头明显拥挤，反向警惕逼空"
        elif lsr >= 1.2:
            tone, reading = "bullish", f"多空比 {lsr:.2f}：多头占优"
        elif lsr <= 0.8:
            tone, reading = "bearish", f"多空比 {lsr:.2f}：空头占优"
        else:
            tone, reading = "neutral", f"多空比 {lsr:.2f}：多空相对均衡"
        items.append(_item(
            "long_short_ratio", "多空比", f"{lsr:.2f}",
            "多空比=多头持仓/空头持仓：>1 多头占优，<1 空头占优；极端值（≥2 或 ≤0.5）常作反向指标。",
            reading, tone,
        ))

    # 5. 基差
    basis = _f(snapshot.get("basis_pct"))
    basis_high = float(cfg.get("basis_extreme_pct", 0.5))
    if basis is not None:
        if basis >= basis_high:
            tone, reading = "risk", f"基差 {basis:+.3f}%：永续溢价极端，看多情绪过热，谨慎追多"
        elif basis <= -basis_high:
            tone, reading = "risk", f"基差 {basis:+.3f}%：永续贴水极端，看空情绪过热，谨慎追空"
        elif basis > 0:
            tone, reading = "bullish", f"基差 {basis:+.3f}%：轻微溢价，永续略偏多"
        elif basis < 0:
            tone, reading = "bearish", f"基差 {basis:+.3f}%：轻微贴水，永续略偏空"
        else:
            tone, reading = "neutral", f"基差 {basis:+.3f}%：永续与现货持平"
        items.append(_item(
            "basis", "基差", f"{basis:+.3f}%",
            "基差=(永续价−现货价)/现货价：正值=永续溢价（看多更强），负值=贴水（看空更强）；±0.5% 以上算极端。",
            reading, tone,
        ))

    # 6. 永续/现货量比
    vr = _f(snapshot.get("volume_ratio"))
    vr_high = float(cfg.get("volume_ratio_high", 5.0))
    if vr is not None:
        if vr >= vr_high:
            tone, reading = "risk", f"量比 {vr:.2f}：杠杆/投机主导，波动可能放大"
        elif vr >= 1:
            tone, reading = "neutral", f"量比 {vr:.2f}：合约成交大于现货，正常偏投机"
        else:
            tone, reading = "neutral", f"量比 {vr:.2f}：现货成交为主，投机成分低"
        items.append(_item(
            "volume_ratio", "永续/现货量比", f"{vr:.2f}",
            "永续/现货 24h 成交额比：越高说明行情越由合约杠杆/投机主导；≥5 倍视为杠杆主导。",
            reading, tone,
        ))

    # 汇总
    risk = [i for i in items if i["tone"] == "risk"]
    bulls = sum(1 for i in items if i["tone"] == "bullish")
    bears = sum(1 for i in items if i["tone"] == "bearish")
    if risk:
        summary = {
            "tone": "risk",
            "text": "衍生品提示风险：" + "；".join(i["reading"] for i in risk),
        }
    elif bulls > bears:
        summary = {"tone": "bullish", "text": f"衍生品整体偏多（偏多 {bulls} 项 / 偏空 {bears} 项）"}
    elif bears > bulls:
        summary = {"tone": "bearish", "text": f"衍生品整体偏空（偏多 {bulls} 项 / 偏空 {bears} 项）"}
    else:
        summary = {"tone": "neutral", "text": f"衍生品整体中性（偏多 {bulls} 项 / 偏空 {bears} 项）"}
    return {"items": items, "summary": summary}
