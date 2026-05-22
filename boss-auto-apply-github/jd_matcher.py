"""
JD-简历匹配打分器（产品增长方向 — 你的姓名）

目的：避免无脑海投。在点"立即沟通"之前算匹配分，太低的直接skip，不浪费招呼语额度也不给HR留坏印象。

策略：
1. 硬过滤（立即pass=0，不投）：
   - title 含明显不匹配词（纯技术岗：前端/后端/算法/C++/Go等）
   - JD要求年限 > 我+3年
2. 关键词加权打分（满分100）：
   - 产品/增长/投放核心能力命中：每命中一项+8
   - 业务领域匹配（互联网/消费/电商/AI产品等）：每命中一项+10
   - 加分项（从0到1/大用户量/团队管理/ROI等）：每命中一项+5
   - 减分项（外包/驻场/短期项目）：每命中一项-15
3. 返回 (score, reasons) 方便日志+调试

不走LLM，纯规则 —— 每秒能过几百条JD，零成本。
LLM留给"招呼语生成"和"疑难回复"。
"""
import re
from typing import Tuple, List, Dict


# === 核心能力匹配 ===
# 增长/投放专属关键词（命中+12分）— 你的核心优势
CORE_GROWTH = [
    r"用户增长", r"增长黑客", r"AARRR", r"漏斗分析", r"裂变",
    r"媒介投放", r"信息流", r"广告投放", r"投放策略", r"投放优化",
    r"私域", r"社群运营", r"KOC", r"KOL", r"裂变增长",
    r"渠道增长", r"增长策略", r"用户获取", r"获客", r"拉新",
    r"内容营销", r"口碑营销", r"品牌营销", r"品牌传播",
]

# 产品核心关键词（命中+8分）
CORE_PRODUCT = [
    r"产品规划", r"产品设计", r"用户研究", r"需求分析",
    r"原型设计", r"Axure", r"线框图", r"交互设计",
    r"PRD", r"产品文档", r"功能设计",
    r"B端", r"C端", r"SAAS", r"SaaS", r"后台系统", r"CRM", r"ERP",
    r"项目管理", r"跨部门协作", r"竞品分析",
]

# 数据/分析关键词（命中+8分）
CORE_DATA = [
    r"数据分析", r"AB测试", r"A/B测试", r"数据驱动", r"埋点", r"指标体系",
    r"SQL", r"Excel", r"Tableau", r"数据看板",
    r"ROI", r"转化率", r"留存率", r"复购", r"GMV",
]

# === 业务领域匹配（命中+10分） ===
DOMAIN_MATCH = [
    r"互联网", r"消费", r"电商", r"金融科技", r"金融", r"教育", r"医疗", r"企业服务",
    r"社交", r"内容", r"短视频", r"直播", r"社区",
    r"AI应用", r"大模型应用", r"AI产品", r"AIGC",
    r"平台", r"移动端", r"小程序", r"APP", r"SaaS",
    r"智能硬件", r"消费电子", r"硬件",
]

# === 明显不相关的行业/领域（命中-20分） ===
DOMAIN_MISMATCH = [
    r"卫浴", r"建材", r"家具", r"家装", r"装修",
    r"化工", r"材料", r"制造", r"工厂", r"生产",
    r"农业", r"养殖", r"种植",
    r"物流", r"仓储", r"供应链",
    r"房地产", r"物业", r"中介",
    r"餐饮", r"食品", r"饮料",
    r"服装", r"纺织", r"鞋帽",
    r"珠宝", r"首饰", r"奢侈品",
]

# === 强偏好：产品+增长/投放组合同时出现（命中+18分） ===
PREFERRED_PRODUCT_GROWTH = [
    r"产品.{0,20}(增长|投放|用户|商业化|数据)",
    r"(增长|投放|用户|商业化|数据).{0,20}产品",
]

# === 加分项（命中+5分） ===
BONUS = [
    r"从0到1", r"0-1", r"0到1", r"MVP", r"冷启动",
    r"百万用户", r"千万用户", r"DAU", r"MAU",
    r"团队管理", r"带团队", r"20人", r"10人",
    r"ROI", r"GMV", r"转化率", r"留存率", r"复购",
    r"商业化", r"变现", r"盈利",
]

# === 减分项（命中-15分） ===
PENALTY = [
    r"外包", r"驻场", r"人力外派", r"乙方",
    r"短期", r"临时", r"三个月", r"项目制",
]

# === 硬过滤：岗位类型不匹配（直接pass=0） ===
HARD_EXCLUDE_TITLE = [
    r"前端开发", r"前端工程师", r"web前端",
    r"后端开发", r"后端工程师", r"服务端开发",
    r"大数据算法", r"算法工程师", r"机器学习", r"深度学习",
    r"c\+\+", r"go\s*开发", r"golang", r"java开发", r"java工程师",
    r"测试开发", r"测试工程师", r"dba\b", r"运维工程师", r"运维开发",
    r"安卓", r"ios", r"flutter", r"react\s*native",
    r"python开发", r"python工程师", r"爬虫",
    r"嵌入式", r"硬件", r"芯片", r"FPGA",
    r"DBA",
]

# === 标题必须贴近产品/增长/运营方向 ===
TITLE_INCLUDE_HINTS = [
    r"产品", r"产品经理", r"产品增长", r"用户增长", r"增长产品",
    r"媒介投放", r"投放", r"增长", r"商业化", r"运营",
    r"策略产品", r"数据产品",
]

# === 硬过滤：年限要求过高 ===
YEARS_REGEX = re.compile(r"(\d+)\s*年以上|经验\s*(\d+)\s*年|(\d+)\s*[-~]\s*\d+\s*年")
MY_YEARS = 4
MAX_EXTRA_YEARS = 3  # 允许 JD 要 7 年以下


def _lower(text: str) -> str:
    return (text or "").lower()


def _hit_count(text: str, patterns: List[str]) -> Tuple[int, List[str]]:
    """返回命中次数 + 命中的关键词列表（去重）"""
    hits = []
    for p in patterns:
        if re.search(p, text, re.IGNORECASE):
            hits.append(p.replace("\\s*", "").replace("\\b", ""))
    return len(hits), hits


def _extract_required_years(jd_text: str) -> int:
    """提取JD要求的最低年限，没明说返回0"""
    if not jd_text:
        return 0
    m = YEARS_REGEX.search(jd_text)
    if not m:
        return 0
    for g in m.groups():
        if g:
            try:
                return int(g)
            except ValueError:
                continue
    return 0


def score_job(job: Dict) -> Tuple[int, List[str], bool]:
    """
    对岗位打分。
    返回 (score, reasons, hard_skip)：
        score: 0-100
        reasons: 可读的打分依据（日志用）
        hard_skip: True 代表硬过滤命中，无论分数都应跳过
    """
    title = _lower(job.get("title", ""))
    jd = _lower(job.get("jd", ""))
    combined = f"{title}\n{jd}"
    reasons: List[str] = []

    # === 硬过滤：title 含明显不匹配词（纯技术岗） ===
    for pat in HARD_EXCLUDE_TITLE:
        if re.search(pat, title):
            return 0, [f"HARD_SKIP: title命中排除词 {pat}"], True

    # === 标题必须包含产品/增长方向词 ===
    if title and not any(re.search(pat, title, re.IGNORECASE) for pat in TITLE_INCLUDE_HINTS):
        return 0, ["HARD_SKIP: title不含产品/增长/运营方向词"], True

    # === 硬过滤：年限要求过高 ===
    req_years = _extract_required_years(jd)
    if req_years and req_years > MY_YEARS + MAX_EXTRA_YEARS:
        return 0, [f"HARD_SKIP: JD要求{req_years}年，超过我{MY_YEARS}+{MAX_EXTRA_YEARS}年上限"], True

    # === 评分 ===
    if not jd:
        reasons.append("JD正文为空，给中性分65（抓取失败保守放行）")
        score = 65
    else:
        score = 30  # 基础分降低（从40降到30），需要更多关键词才能及格

    # 增长/投放专属关键词（权重最高+12）
    growth_n, growth_hits = _hit_count(combined, CORE_GROWTH)
    score += growth_n * 12
    if growth_n:
        reasons.append(f"增长投放+{growth_n*12}({','.join(growth_hits[:5])})")

    # 产品核心关键词（+8）
    product_n, product_hits = _hit_count(combined, CORE_PRODUCT)
    score += product_n * 8
    if product_n:
        reasons.append(f"产品能力+{product_n*8}({','.join(product_hits[:5])})")

    # 数据/分析关键词（+8）
    data_n, data_hits = _hit_count(combined, CORE_DATA)
    score += data_n * 8
    if data_n:
        reasons.append(f"数据分析+{data_n*8}({','.join(data_hits[:5])})")

    preferred_n, preferred_hits = _hit_count(combined, PREFERRED_PRODUCT_GROWTH)
    score += preferred_n * 18
    if preferred_n:
        reasons.append(f"产品+增长强匹配+{preferred_n*18}({','.join(preferred_hits[:2])})")

    domain_n, domain_hits = _hit_count(combined, DOMAIN_MATCH)
    score += domain_n * 10
    if domain_n:
        reasons.append(f"业务领域+{domain_n*10}({','.join(domain_hits[:5])})")

    # 行业不匹配惩罚（-20）
    mismatch_n, mismatch_hits = _hit_count(combined, DOMAIN_MISMATCH)
    score -= mismatch_n * 20
    if mismatch_n:
        reasons.append(f"行业不匹配-{mismatch_n*20}({','.join(mismatch_hits[:3])})")

    bonus_n, bonus_hits = _hit_count(combined, BONUS)
    score += bonus_n * 5
    if bonus_n:
        reasons.append(f"加分项+{bonus_n*5}({','.join(bonus_hits[:3])})")

    penalty_n, penalty_hits = _hit_count(combined, PENALTY)
    score -= penalty_n * 15
    if penalty_n:
        reasons.append(f"减分项-{penalty_n*15}({','.join(penalty_hits[:3])})")

    # clamp 0-100
    score = max(0, min(100, score))
    return score, reasons, False


def should_apply(job: Dict, min_score: int = 55) -> Tuple[bool, int, str]:
    """
    主入口：决定是否投递该岗位。
    返回 (go, score, reason_str)
        go=True  → 继续投递
        go=False → skip
    """
    score, reasons, hard_skip = score_job(job)
    reason_str = " | ".join(reasons) if reasons else "无关键词命中"
    if hard_skip:
        return False, score, reason_str
    if score < min_score:
        return False, score, f"score={score}<{min_score} | {reason_str}"
    return True, score, f"score={score} | {reason_str}"


# === 自测 ===
if __name__ == "__main__":
    test_jobs = [
        {"title": "产品增长经理", "jd": "负责用户增长体系建设，AB测试，数据分析，有裂变增长经验优先，3-5年经验"},
        {"title": "媒介投放主管", "jd": "负责信息流广告投放，ROI优化，素材策划，有百万级投放预算管理经验"},
        {"title": "卫浴产品经理", "jd": "负责卫浴产品规划，需求分析，C端用户研究，项目管理"},
        {"title": "Java后端开发", "jd": "Spring Cloud微服务、Redis、Kafka"},
        {"title": "产品经理", "jd": "10年以上经验，分布式架构设计"},
        {"title": "高级产品经理", "jd": ""},  # JD抓不到
        {"title": "投放策略产品经理", "jd": "负责广告投放策略设计，ROI优化，用户增长，数据分析，A/B测试"},
    ]
    for j in test_jobs:
        go, s, r = should_apply(j)
        print(f"[{'投' if go else '跳'}] {s:3d} {j['title'][:20]:20s} | {r}")

