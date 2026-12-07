"""本地 R18 / 成人剧情内容识别与处理策略（不依赖外部 API，防审核报错与记忆污染）。"""
from __future__ import annotations

import re

# 策略枚举：
# - "mute"     : 静默回避（不发给 LLM、不污染记忆，首次进入时本地弹一句搭子回避提示）
# - "sanitize" : 脱敏占位（不传露骨原文，只给时间线记一条中性标记，保留情感进展连贯性）
# - "off"      : 关闭本地过滤（仅保留 API 审核报错时的优雅兜底）
VALID_NSFW_MODES = ("mute", "sanitize", "off")

# 强特征露骨词（单次命中即判定为成人描写片段）
_STRONG_NSFW_RE = re.compile(
    r"(肉棒|阴茎|阴蒂|阴道|龟头|精液|射精|内射|颜射|中出|口交|乳交|足交|潮吹|高潮|失禁|"
    r"抽插|顶进|插进|捅进|肉壁|花穴|小穴|蜜穴|嫩穴|后庭|菊穴|阴唇|肉壶|子宫口|"
    r"淫水|爱液|白浊|发情|淫荡|自慰|手淫|做爱|性交|交合|绝顶|榨精|母狗|肉便器|"
    r"鸡巴|几把|屌|屄|操死|干死|肏)"
)

# 弱特征词（需同句命中 >= 2 个才判定，避免误伤普通纯爱表白/换衣日常）
_SOFT_NSFW_RE = re.compile(
    r"(呻吟|喘息|娇喘|敏感带|乳头|乳晕|胸脯|大腿内侧|私处|下体|湿透|湿润|"
    r"脱光|褪下|内裤|股间|吮吸|舔舐|揉捏|顶到|好深|不行了|要去了|射出来|里面好热)"
)

# API 安全审核拦截关键词（当模型侧返回审核拒绝或空回复时识别）
_SAFETY_ERROR_RE = re.compile(
    r"(content_filter|safety|prohibited_content|sexual|blocked|unsafe|recitation|policy|敏感|违禁|审核)",
    re.IGNORECASE,
)


def is_nsfw_line(text: str) -> bool:
    """判断一条游戏台词是否属于明显的 R18 / 露骨成人描写。"""
    s = (text or "").strip()
    if not s:
        return False
    if _STRONG_NSFW_RE.search(s):
        return True
    soft_hits = set(_SOFT_NSFW_RE.findall(s))
    return len(soft_hits) >= 2


def is_safety_block_error(error_text: str) -> bool:
    return bool(_SAFETY_ERROR_RE.search(error_text or ""))


def build_avoidance_line(persona_name: str, mode: str) -> str:
    if mode == "sanitize":
        return f"（{persona_name}默默转过头）咳咳，这段亲密剧情我就不细看啦，等你们温存完继续喊我～"
    return f"（{persona_name}捂住眼睛）非礼勿视！这段我先自动回避静音啦，回归正篇剧情后我再出来陪你～"
