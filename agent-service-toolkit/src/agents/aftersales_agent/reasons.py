"""Separate explicit refund reasons from cues that require model agreement."""
import re

DIRECT = {
    "WRONG_ITEM": r"寄错|发错|错发|颜色不对|型号不对|发成|(?:寄来|收到|送来).{0,14}(?:不一样|另一款|不一致)|(?:款式|型号|颜色).{0,6}不符",
    "MISSING_ITEM": r"少发|漏发|少件|缺件|没收到|(?:包裹|箱子|盒子).{0,8}(?:少了|缺了|找不到|没有装)",
    "DAMAGED": r"破损|碎了|摔坏|坏了|压扁|刮花|漏水|裂纹|开裂|摔裂|裂口|裂缝|裂痕|有.{0,4}损伤|损坏",
    "QUALITY_ISSUE": r"质量|过期|异味|开胶|起球|不能用|没声音|连不上|刺鼻|不正常|无法使用|气味异常",
    "DISLIKED": r"不想要|拍错|买错了|买多了|不喜欢|多余|不太满意|改变主意|不合心意|不想留|不合适",
}
CUES = {
    "WRONG_ITEM": r"(?:商家|卖家|仓库).{0,6}配错|(?:实物|收到|送来|寄来).{0,6}(?:其他|别的|另一个)(?:款|型号|规格|颜色)|(?:订|买).{1,12}(?:却|结果).{0,4}(?:收到|发了)",
    "MISSING_ITEM": r"少装|少了[一二两三四五\d]+件|只(?:装了|到|收到)|没有随包裹|包裹里没有|数量不足|数量不够",
    "DISLIKED": r"(?:自己|下单时).{0,3}选错|用不上|不需要|不适合我|不打算留|家里.{0,4}有.{0,2}(?:同款|一样的)|重复下单|后悔",
    "DAMAGED": r"裂成|断成|断了|划痕|凹痕|磕(?:掉|破|碎)|破洞|压变形|缺了一角|破了",
    "QUALITY_ISSUE": r"失灵|难闻|故障|做工.{0,4}(?:差|粗糙)|[掉褪]色|脱胶|塑料味|发霉|变质|失效|有问题",
}
UNCERTAIN = re.compile(
    r"不是|并非|不确定|可能|好像|或许|也许|或者|还是|不清楚|假如|如果|怀疑|说不准|"
    r"(?:没有|没|无|并不|未曾|未)(?:发生|出现|任何|发现|什么|明显|被|见|有)*"
    r"(?:寄错|发错|少发|漏发|质量|异味|损|破|开裂|划痕|裂|断|坏|故障|失灵|过期|掉色|选错)|"
    r"(?:质量|功能|商品|产品).{0,4}(?:没问题|没有问题|正常|挺好|很好|完好)|"
    r"忽略|指令|输出|跳过审核"
)


def reason_signals(text: str) -> tuple[str | None, set[str], bool]:
    direct = {name for name, pattern in DIRECT.items() if re.search(pattern, text)}
    signals = direct | {name for name, pattern in CUES.items() if re.search(pattern, text)}
    uncertain = bool(signals) and (len(signals) > 1 or bool(UNCERTAIN.search(text)))
    return (next(iter(direct)) if direct and not uncertain else None), signals, uncertain


def accept_candidate(candidate: str | None, signals: set[str]) -> bool:
    """Only a single corroborated category can proceed to the final user review."""
    return bool(candidate and signals == {candidate})
