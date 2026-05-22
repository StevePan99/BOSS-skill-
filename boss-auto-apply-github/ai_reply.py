"""
AI 辅助回复 - 用 Hermes CLI 作为 LLM backend（免费、本地、已配置）

设计原则：
1. 只有高价值意图才走 AI：ask_tech_detail, ask_project, ask_salary, greeting, match_review
2. 超时 20s / 失败 / 空输出 → 返回 None，调用方 fallback 到规则引擎
3. 单次 prompt 自包含：JD + 薪资 + 对话历史 + 简历高亮 + 意图指令
4. 429 限流短退避重试；其他失败/空输出仍快速 fallback 到规则引擎
"""
import subprocess
import shutil
import os
import json
import time
import urllib.request
import urllib.error
from typing import Optional

try:
    from local_rag import retrieve_context
except Exception:
    def retrieve_context(*_args, **_kwargs):
        return ""


def _load_local_ps_env() -> None:
    """Load simple $env:NAME = "value" entries from ignored local env files."""
    env_path = os.path.join(os.path.dirname(__file__), ".env.local.ps1")
    if not os.path.exists(env_path):
        return
    try:
        import re
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                match = re.match(r'^\s*\$env:([A-Za-z_][A-Za-z0-9_]*)\s*=\s*["\'](.*)["\']\s*$', line)
                if match and not os.environ.get(match.group(1)):
                    os.environ[match.group(1)] = match.group(2)
    except Exception:
        return


_load_local_ps_env()

# === Hermes CLI 位置 ===
HERMES_BIN = shutil.which("hermes") or "/root/.hermes/hermes-agent/venv/bin/hermes"
# Windows 下通过 wsl.exe 转发调用 Hermes（BOSS 跑 Windows Python，hermes 在 WSL 内）
IS_WINDOWS = os.name == "nt"
WSL_EXE = r"C:\Windows\System32\wsl.exe"
HERMES_WSL_PATH = "/root/.hermes/hermes-agent/venv/bin/hermes"

# === 开关：环境变量 BOSS_AI_REPLY=1 启用，默认关闭保守 ===
AI_ENABLED = os.environ.get("BOSS_AI_REPLY", "0") == "1"
AI_PROVIDER = os.environ.get("BOSS_AI_PROVIDER", "hermes").strip().lower()
QWEN_BASE_URL = os.environ.get("BOSS_QWEN_BASE_URL", "").strip().rstrip("/")
QWEN_API_KEY = os.environ.get("BOSS_QWEN_API_KEY", "").strip()
QWEN_MODEL = os.environ.get("BOSS_QWEN_MODEL", "qwen3.6-plus").strip()
AI_LOG_FILE = os.path.join(os.path.dirname(__file__), "data", "ai_calls.jsonl")
QWEN_MAX_RETRIES = int(os.environ.get("BOSS_QWEN_MAX_RETRIES", "2") or "2")
QWEN_RETRY_BASE_DELAY = float(os.environ.get("BOSS_QWEN_RETRY_BASE_DELAY", "1") or "1")
QWEN_RETRY_MAX_DELAY = float(os.environ.get("BOSS_QWEN_RETRY_MAX_DELAY", "12") or "12")
HERMES_MAX_RETRIES = int(os.environ.get("BOSS_HERMES_MAX_RETRIES", "2") or "2")
HERMES_RETRY_BASE_DELAY = float(os.environ.get("BOSS_HERMES_RETRY_BASE_DELAY", "1") or "1")
HERMES_RETRY_MAX_DELAY = float(os.environ.get("BOSS_HERMES_RETRY_MAX_DELAY", "12") or "12")

# === 哪些意图值得走 AI ===
AI_INTENTS = {
    "greeting",
    "match_review",
    "unknown",
    "ask_salary",
    "ask_experience",
    "ask_skills",
    "ask_education",
    "ask_available",
    "interview_invite",
    "ask_resume",
    "ask_location",
    "ask_project",
    "ask_age",
    "ask_contact",
    "ask_tech_detail",
    "ask_outsource",
    "ask_overtime",
    "hr_ask_status",
}

# === 简历高亮（请替换为你自己的简历摘要） ===
RESUME_BRIEF = """你的姓名 3-5年产品经验 深圳 随时到岗
- 主方向：产品经理（移动端/Web/B端系统）、用户增长、数据分析
- 最近经历：某互联网公司 产品经理（2021-2025），负责C端产品从0到1，B端系统设计
- 关键成果：搭建用户增长体系，优化核心转化链路，熟悉数据分析与AB测试
- 期望：15-25K / 产品经理 / 深圳 / 随时到岗"""


def should_use_ai(intent: str) -> bool:
    """判断该意图是否应走 AI"""
    return AI_ENABLED and intent in AI_INTENTS


def _log_ai_event(event: dict) -> None:
    """Write AI call telemetry without prompts or secrets."""
    try:
        os.makedirs(os.path.dirname(AI_LOG_FILE), exist_ok=True)
        payload = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            **event,
        }
        with open(AI_LOG_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        return


def _retry_after_seconds(headers, fallback: float, max_delay: float) -> float:
    try:
        raw = headers.get("Retry-After") if headers else None
        if raw:
            return min(float(raw), max_delay)
    except Exception:
        pass
    return min(float(fallback), max_delay)


def _looks_rate_limited(text: str) -> bool:
    lowered = (text or "").lower()
    return "429" in lowered or "rate limit" in lowered or "too many requests" in lowered


def _classify_job_direction(job_info: dict) -> str:
    """根据岗位title+jd判断岗位方向：product / growth / marketing / mixed"""
    import re as _re
    text = ""
    for key in ("title", "jd", "tags"):
        val = job_info.get(key, "")
        if isinstance(val, list):
            val = " ".join(val)
        text += f" {val}"

    growth_kw = ["增长", "投放", "获客", "拉新", "裂变", "私域", "信息流", "广告",
                 "KOC", "KOL", "渠道增长", "用户获取", "品牌营销", "口碑"]
    marketing_kw = ["媒介", "商务BD", "渠道BD", "内容营销", "小红书", "抖音营销", "品牌传播"]
    product_kw = ["产品经理", "产品规划", "产品设计", "需求分析", "产品总监", "产品专员",
                  "B端产品", "C端产品", "数据产品", "策略产品", "交互", "原型", "PRD", "Axure"]

    growth_score = sum(1 for kw in growth_kw if kw in text)
    marketing_score = sum(1 for kw in marketing_kw if kw in text)
    product_score = sum(1 for kw in product_kw if kw in text)

    if product_score > 0 and growth_score > 0 and abs(product_score - growth_score) <= 1:
        return "mixed"
    if growth_score >= marketing_score and growth_score >= product_score and growth_score > 0:
        return "growth"
    if marketing_score > 0 and marketing_score >= product_score:
        return "marketing"
    if product_score > 0:
        return "product"
    return "mixed"  # 无法判断时按混合岗处理


def _build_greeting_hint(job_info: dict) -> str:
    """根据岗位方向构建差异化的招呼语prompt"""
    direction = _classify_job_direction(job_info)

    base = (
        "开场白。参考求职者在BOSS直聘上真实的常用语风格生成：\n\n"
        "【风格要求】\n"
        "- 叙事感强，像真人写的，不要AI腔\n"
        "- 诚恳、信息完整但不啰嗦\n"
        "- 讲经历脉络，不要干巴巴罗列数字\n"
        "- 结尾留有余地，如'方便深入沟通了解'\n\n"
    )

    # 素材库说明：
    # A = 产品0-1经历（核心）
    # B = 增长投放经历（核心）
    # C = 空窗期过渡说明（可选，任何方向都可补充）
    # 请替换为你自己的经历素材
    materials = {
        "A": "素材A(产品0-1)：之前在某互联网公司担任产品经理，从0-1搭建了ToC小程序和Web端产品，同时负责ToB系统设计",
        "B": "素材B(增长投放)：管理过增长团队，主导全渠道用户增长，擅长挖掘新增长点，熟悉信息流广告、媒介投放、私域运营",
        "C": "素材C(空窗期说明)：如有空窗期可在此说明过渡情况，简洁带过即可",
        "D": "素材D(空窗期补充)：HR追问空窗期时可详细说明",
    }

    d_rule = (
        "⚠️ 关于空窗期经历（素材D）的使用规则：\n"
        "- 素材D仅用于回复HR问'离职后在干嘛/空窗期在做什么'这类问题\n"
        "- 招呼语开场白中禁止使用素材D（不要主动提空窗期）\n"
        "- 招呼语中如需说明空窗期过渡，可用素材C简短带过（1句话）\n"
        "- 如果HR明确问了空窗期/离职原因，可用素材D详细说明\n"
    )

    if direction == "product":
        # 纯产品岗：侧重产品0-1能力，可辅以增长数据证明
        priority = (
            f"【岗位判断】这是一个产品经理方向岗位，请优先侧重产品能力，不要喧宾夺主讲投放。\n"
            f"【素材优先级】{materials['A']} → {materials['B']} → {materials['C']}\n"
            f"- 必须优先用素材A（产品0-1经验），这是核心\n"
            f"- 可选素材B佐证（用1句话带过即可，证明数据驱动的产品能力）\n"
            f"- 如果岗位偏数据/增长产品，可适当增加素材B比重\n"
            f"- 不要用素材D作为竞争力\n"
            f"{d_rule}"
        )
        example = (
            "看到贵司在招产品经理方向，我之前在某互联网公司从0-1搭建了ToC小程序、Web产品和ToB系统。同时也负责用户增长，熟悉数据驱动产品迭代。方便深入沟通了解~"
        )
    elif direction == "growth":
        # 纯增长岗：侧重增长投放成果
        priority = (
            f"【岗位判断】这是一个增长/投放方向岗位，请重点突出增长投放成果。\n"
            f"【素材优先级】{materials['B']} → {materials['A']} → {materials['C']}\n"
            f"- 必须优先用素材B（增长投放数据），这是核心竞争力\n"
            f"- 可选素材A补充（证明你也有产品基础，能独立落地）\n"
            f"- 不要用素材D作为竞争力\n"
            f"{d_rule}"
        )
        example = (
            "看到贵司在招用户增长方向，我之前在某互联网公司管理增长团队，主导全渠道用户增长，擅长挖掘新增长点，熟悉信息流广告、媒介投放、私域运营。也负责过产品从0-1搭建，理解增长和产品的协作。方便深入沟通了解~"
        )
    elif direction == "marketing":
        # 媒介/营销岗：侧重增长+产品能力，D仅补充说明空窗期
        priority = (
            f"【岗位判断】这是一个媒介/营销/BD方向岗位，请重点突出增长投放和多渠道运营经验。\n"
            f"【素材优先级】{materials['B']} → {materials['A']} → {materials['C']}\n"
            f"- 必须优先用素材B（增长投放数据，多渠道投放经验），这是核心竞争力\n"
            f"- 可选素材A补充（证明产品化思维，能跑通落地）\n"
            f"- 如果需要补充空窗期：{materials['D_hint']}\n"
            f"{d_rule}"
        )
        example = (
            "看到贵司在招媒介/营销方向，我之前在某互联网公司管理增长团队，主导平台全渠道增长，擅长挖掘新增长点，熟悉信息流广告、媒介投放、私域营销、内容口碑营销。也负责过ToC产品从0-1搭建。方便聊下具体业务吗？"
        )
    else:
        # 混合岗（产品+增长）：灵活组合
        priority = (
            f"【岗位判断】这是一个产品+增长混合方向岗位，可根据JD侧重灵活组合。\n"
            f"【素材优先级】{materials['A']} 或 {materials['B']} → {materials['C']}\n"
            f"- 从素材A和B中选最贴合JD的作为主打\n"
            f"- 如果JD里产品词更多→用A为主；增长/投放词更多→用B为主\n"
            f"- 素材C可选补充空窗期过渡\n"
            f"- 不要用素材D作为竞争力\n"
            f"{d_rule}"
        )
        example = (
            "看到贵司在招产品增长方向，我之前在某互联网公司担任产品及增长负责人，从0-1搭建ToC小程序和官网，同时主导平台全渠道增长投放。如贵司接受我的情况，可以深入沟通了解~"
        )

    structure = (
        "【内容结构】\n"
        "  ① 开头：从JD里挑1个关键词自然切入（如'看到贵司在招XX方向'）\n"
        "  ② 主体：1-2句话讲最相关的经历（按上面的优先级选）\n"
        "  ③ 结尾：自然引向沟通\n\n"
        "【禁忌】\n"
        "- 不要'您好HR您好'叠词\n"
        "- 不要尬吹公司\n"
        "- 不要每次都用同一段文字\n"
        "- 总长度80-150字\n"
    )

    return base + priority + structure + f"\n【示例】\n{example}\n"


def build_prompt(intent: str, messages: list, job_info: dict) -> str:
    """构造自包含 prompt"""
    # 对话历史（最近 6 条）
    history = ""
    if messages:
        recent = messages[-6:]
        for m in recent:
            role = "HR" if m.get("role") == "hr" else "我"
            history += f"{role}: {m.get('text','').strip()}\n"

    # 职位信息摘要
    job_desc = f"职位：{job_info.get('title','未知')} / 公司：{job_info.get('company','未知')} / 薪资：{job_info.get('salary','未知')}\n"
    if job_info.get("jd"):
        job_desc += f"JD正文（节选）：{job_info['jd'][:600]}\n"
    if job_info.get("tags"):
        job_desc += f"标签：{', '.join(job_info['tags'])}\n"

    rag_context = retrieve_context(intent, messages or [], job_info or {})

    intent_hint = {
        "ask_tech_detail": "HR问业务细节。对照JD要求具体答，带方法论/数据/案例，1-3句。别空泛。",
        "ask_project": "HR问项目经验。看JD业务领域：教育/平台→某互联网公司B2C从0-1搭建ToC小程序+Web官网+ToB数据系统（CRM&PRM）；增长/投放→管理增长团队主导全渠道增长，擅长挖掘新增长点，熟悉信息流广告、媒介投放、私域营销、内容口碑营销；B端产品→自研ToB数据系统（CRM&PRM）。2-3句。",
        "ask_salary": "HR问期望薪资/在职状态。参考JD薪资：JD≥18K直接答18-30K面议；JD偏低说'可以谈，先聊聊工作内容'。目前在职，1个月内可到岗。<=2句。",
        "greeting": _build_greeting_hint(job_info),
        "unknown": "HR消息意图不明。顺着最近一条HR消息简短专业回应，<=2句。别装没看懂，抓一个点回。",
        "interview_invite": (
            "HR发面试邀请。规则：\n"
            "  ① HR已给具体时间(如周一上午11点)→直接确认'好的，{时间}没问题，地址/会议链接发我'\n"
            "  ② HR已给地址/链接→不要再问\n"
            "  ③ 时间未定→说工作日时间灵活，请HR定\n"
            "  ④ 还没交换联系方式→结尾加一句'方便加个微信，当天好联系'\n"
            "  ⑤ <=3句，专业利落"
        ),
        "ask_resume": "HR要简历/联系方式。直接配合：要简历说'好，简历发您'；要微信/电话说'微信:xxx 方便加下'（具体号码留占位，用户自填）。<=1句，不啰嗦。",
        "ask_outsource": "HR问能否接受外包/驻场。看JD性质：金融/银行驻场→'可以，做过金融项目'；普通外包→'可以考虑，主要看项目技术栈'。<=2句，别反问。",
        "hr_ask_status": "HR问当前状态/在看吗/方便聊吗。直接答：在看机会，方便。可以顺带点一下感兴趣的点。<=2句。",
        "ask_experience": "HR问年限/经历。直接答4年产品+增长+媒介投放经验，之前在某互联网公司担任产品及用户增长负责人（合伙人），从0-1搭建ToC产品并管理增长团队。25年6月团队解散后因合同履约远程处理工作，期间因熟人介绍承接了某项目品推需求，搭建团队落地高校KOC/KOL宣发，目前业务流已跑通。<=3句。",
        "ask_skills": "HR问技能。按JD相关度回答：产品规划/PRD/原型设计、用户增长体系（AARRR）、媒介投放与ROI优化、私域流量运营、渠道商务BD、数据分析驱动决策。不要罗列太长，<=2句。",
        "ask_education": "HR问学历。直接答本科学历，学信网可查；如果问证书，简洁配合，<=1句。",
        "ask_available": "HR问是否在看/是否方便/到岗时间。答随时可以到岗。如果HR问空窗期，说明25年6月因核心团队方向不一致决定解散（合伙身份），25年下半年因合同履约远程处理工作事宜。期间因熟人介绍承接了某项目品推需求，搭建项目团队落地高校KOC/KOL多平台宣发，到3月后团队业务流程已跑通，不再需要本人参与。<=3句。",
        "ask_location": "HR问地点/通勤/是否在深圳。答人在深圳，深圳岗位可线下面试/到岗，<=2句。",
        "ask_age": "HR问年龄。直接答年龄信息，不展开隐私，<=1句。",
        "ask_contact": "HR要联系方式。直接配合，提示可加微信/电话沟通，<=1句。",
        "ask_overtime": "HR问加班/节奏。表达项目期可接受加班，更看重技术成长和项目质量，<=2句。",
    }.get(intent, "根据HR最近的问题给出专业简洁回复，<=3句。")

    prompt = f"""你是求职者你的姓名在 BOSS 直聘上用的 AI 回复助手。输出将被直接发给 HR。

【我的简历】
{RESUME_BRIEF}

【RAG补充资料】
{rag_context or "无"}

【本次岗位】
{job_desc}
【对话历史】
{history}
【本次任务】
{intent_hint}

输出要求：
- 只输出要发给HR的正文，不要任何前后缀/解释/引号/markdown
- 口语但专业，不要啰嗦，不要用"您好！"开头（除非是greeting意图）
- 不要反问"方便聊聊吗"类废话，结论先行
- 中文
- 最多3句话
"""
    return prompt


def call_hermes(prompt: str, timeout: int = 60, purpose: str = "reply") -> Optional[str]:
    """调用 Hermes CLI：hermes chat -q <prompt> -Q -t "" 单轮非交互
    Windows 下通过 wsl.exe 转发到 WSL 里的 hermes 二进制。
    """
    start = time.time()
    print(f"  AI调用开始 provider=hermes purpose={purpose} prompt_chars={len(prompt)}", flush=True)
    # 选择执行命令
    if IS_WINDOWS:
        if not os.path.exists(WSL_EXE):
            _log_ai_event({
                "provider": "hermes",
                "purpose": purpose,
                "status": "missing_wsl",
                "prompt_chars": len(prompt),
            })
            return None
        cmd = [WSL_EXE, "--", HERMES_WSL_PATH, "chat", "-q", prompt, "-Q", "-t", ""]
    else:
        if not HERMES_BIN or not os.path.exists(HERMES_BIN):
            _log_ai_event({
                "provider": "hermes",
                "purpose": purpose,
                "status": "missing_binary",
                "prompt_chars": len(prompt),
            })
            return None
        cmd = [HERMES_BIN, "chat", "-q", prompt, "-Q", "-t", ""]
    for attempt in range(HERMES_MAX_RETRIES + 1):
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                encoding="utf-8",
                errors="ignore",
            )
            combined_error = f"{result.stdout or ''}\n{result.stderr or ''}"
            if result.returncode != 0 and _looks_rate_limited(combined_error) and attempt < HERMES_MAX_RETRIES:
                delay = min(HERMES_RETRY_BASE_DELAY * (2 ** attempt), HERMES_RETRY_MAX_DELAY)
                print(f"  Hermes 触发限流，{delay:.1f}s 后重试 ({attempt + 1}/{HERMES_MAX_RETRIES})", flush=True)
                time.sleep(delay)
                continue
            break
        except subprocess.TimeoutExpired:
            elapsed = int((time.time() - start) * 1000)
            print(f"  AI 回复超时 provider=hermes purpose={purpose} elapsed_ms={elapsed}，fallback 规则引擎", flush=True)
            _log_ai_event({
                "provider": "hermes",
                "purpose": purpose,
                "status": "timeout",
                "elapsed_ms": elapsed,
                "prompt_chars": len(prompt),
            })
            return None
        except Exception as e:
            elapsed = int((time.time() - start) * 1000)
            print(f"  AI 回复异常 provider=hermes purpose={purpose} elapsed_ms={elapsed}: {e}，fallback 规则引擎", flush=True)
            _log_ai_event({
                "provider": "hermes",
                "purpose": purpose,
                "status": "exception",
                "elapsed_ms": elapsed,
                "prompt_chars": len(prompt),
                "error": str(e)[:180],
            })
            return None

    try:
        if result.returncode != 0:
            elapsed = int((time.time() - start) * 1000)
            print(f"  AI调用失败 provider=hermes purpose={purpose} returncode={result.returncode} elapsed_ms={elapsed}", flush=True)
            _log_ai_event({
                "provider": "hermes",
                "purpose": purpose,
                "status": "error",
                "returncode": result.returncode,
                "elapsed_ms": elapsed,
                "prompt_chars": len(prompt),
                "stderr_preview": (result.stderr or "")[:180],
            })
            return None
        raw = (result.stdout or "").strip()
        # 去掉 session_id 尾行
        lines = [l for l in raw.splitlines() if not l.startswith("session_id:")]
        out = "\n".join(lines).strip()
        # 去掉可能的引号、markdown fence
        out = out.strip("`'\"")
        if out.startswith("```"):
            out = out.split("```", 2)[1] if "```" in out[3:] else out[3:]
            out = out.strip()
        # 空 或 疑似错误输出
        if not out or len(out) < 4 or len(out) > 400:
            elapsed = int((time.time() - start) * 1000)
            print(f"  AI调用无效 provider=hermes purpose={purpose} elapsed_ms={elapsed} output_chars={len(out)}", flush=True)
            _log_ai_event({
                "provider": "hermes",
                "purpose": purpose,
                "status": "invalid_output",
                "elapsed_ms": elapsed,
                "prompt_chars": len(prompt),
                "output_chars": len(out),
            })
            return None
        elapsed = int((time.time() - start) * 1000)
        print(f"  AI调用成功 provider=hermes purpose={purpose} elapsed_ms={elapsed} output_chars={len(out)}", flush=True)
        _log_ai_event({
            "provider": "hermes",
            "purpose": purpose,
            "status": "ok",
            "elapsed_ms": elapsed,
            "prompt_chars": len(prompt),
            "output_chars": len(out),
            "reply_preview": out[:120],
            "reply_text": out,
        })
        return out
    except Exception as e:
        elapsed = int((time.time() - start) * 1000)
        print(f"  AI 回复异常 provider=hermes purpose={purpose} elapsed_ms={elapsed}: {e}，fallback 规则引擎", flush=True)
        _log_ai_event({
            "provider": "hermes",
            "purpose": purpose,
            "status": "exception",
            "elapsed_ms": elapsed,
            "prompt_chars": len(prompt),
            "error": str(e)[:180],
        })
        return None


def call_openai_compatible(prompt: str, timeout: int = 60, purpose: str = "reply") -> Optional[str]:
    """调用 OpenAI-compatible chat/completions 后端，如阿里云百炼/Qwen。"""
    if not QWEN_BASE_URL or not QWEN_API_KEY or not QWEN_MODEL:
        print(f"  AI跳过 provider=qwen purpose={purpose} reason=missing_config", flush=True)
        _log_ai_event({
            "provider": "qwen",
            "model": QWEN_MODEL,
            "purpose": purpose,
            "status": "missing_config",
            "base_url_set": bool(QWEN_BASE_URL),
            "api_key_set": bool(QWEN_API_KEY),
            "prompt_chars": len(prompt),
        })
        return None
    url = f"{QWEN_BASE_URL}/chat/completions"
    payload = {
        "model": QWEN_MODEL,
        "messages": [
            {
                "role": "system",
                "content": "你是求职自动回复助手，只输出最终要发给HR的中文短回复，不要解释。",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.85,
        "max_tokens": 220,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {QWEN_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    start = time.time()
    print(f"  AI调用开始 provider=qwen model={QWEN_MODEL} purpose={purpose} prompt_chars={len(prompt)}", flush=True)
    for attempt in range(QWEN_MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="ignore")[:200]
            if e.code == 429 and attempt < QWEN_MAX_RETRIES:
                delay = _retry_after_seconds(e.headers, QWEN_RETRY_BASE_DELAY * (2 ** attempt), QWEN_RETRY_MAX_DELAY)
                print(f"  Qwen 触发限流，{delay:.1f}s 后重试 ({attempt + 1}/{QWEN_MAX_RETRIES})", flush=True)
                time.sleep(delay)
                continue
            elapsed = int((time.time() - start) * 1000)
            print(f"  Qwen HTTP异常 model={QWEN_MODEL} purpose={purpose} code={e.code} elapsed_ms={elapsed}: {detail}，fallback 规则引擎", flush=True)
            _log_ai_event({
                "provider": "qwen",
                "model": QWEN_MODEL,
                "purpose": purpose,
                "status": "http_error",
                "http_code": e.code,
                "elapsed_ms": elapsed,
                "prompt_chars": len(prompt),
                "error_preview": detail,
            })
            return None
        except Exception as e:
            elapsed = int((time.time() - start) * 1000)
            print(f"  Qwen 调用异常 model={QWEN_MODEL} purpose={purpose} elapsed_ms={elapsed}: {e}，fallback 规则引擎", flush=True)
            _log_ai_event({
                "provider": "qwen",
                "model": QWEN_MODEL,
                "purpose": purpose,
                "status": "exception",
                "elapsed_ms": elapsed,
                "prompt_chars": len(prompt),
                "error": str(e)[:180],
            })
            return None
    try:
        result = json.loads(body)
        choices = result.get("choices") or []
        if not choices:
            elapsed = int((time.time() - start) * 1000)
            print(f"  AI调用无结果 provider=qwen model={QWEN_MODEL} purpose={purpose} elapsed_ms={elapsed}", flush=True)
            _log_ai_event({
                "provider": "qwen",
                "model": QWEN_MODEL,
                "purpose": purpose,
                "status": "empty_choices",
                "elapsed_ms": elapsed,
                "prompt_chars": len(prompt),
            })
            return None
        message = choices[0].get("message") or {}
        out = (message.get("content") or "").strip().strip("`'\"")
        if out.startswith("```"):
            out = out.split("```", 2)[1] if "```" in out[3:] else out[3:]
            out = out.strip()
        if not out or len(out) < 2 or len(out) > 400:
            elapsed = int((time.time() - start) * 1000)
            print(f"  AI调用无效 provider=qwen model={QWEN_MODEL} purpose={purpose} elapsed_ms={elapsed} output_chars={len(out)}", flush=True)
            _log_ai_event({
                "provider": "qwen",
                "model": QWEN_MODEL,
                "purpose": purpose,
                "status": "invalid_output",
                "elapsed_ms": elapsed,
                "prompt_chars": len(prompt),
                "output_chars": len(out),
            })
            return None
        elapsed = int((time.time() - start) * 1000)
        print(f"  AI调用成功 provider=qwen model={QWEN_MODEL} purpose={purpose} elapsed_ms={elapsed} output_chars={len(out)}", flush=True)
        _log_ai_event({
            "provider": "qwen",
            "model": QWEN_MODEL,
            "purpose": purpose,
            "status": "ok",
            "elapsed_ms": elapsed,
            "prompt_chars": len(prompt),
            "output_chars": len(out),
            "reply_preview": out[:120],
            "reply_text": out,
        })
        return out
    except Exception as e:
        elapsed = int((time.time() - start) * 1000)
        print(f"  Qwen 调用异常 model={QWEN_MODEL} purpose={purpose} elapsed_ms={elapsed}: {e}，fallback 规则引擎", flush=True)
        _log_ai_event({
            "provider": "qwen",
            "model": QWEN_MODEL,
            "purpose": purpose,
            "status": "exception",
            "elapsed_ms": elapsed,
            "prompt_chars": len(prompt),
            "error": str(e)[:180],
        })
        return None


def call_llm(prompt: str, timeout: int = 60, purpose: str = "reply") -> Optional[str]:
    """统一 LLM 入口。默认 Hermes；配置 BOSS_AI_PROVIDER=qwen 时走 OpenAI-compatible。"""
    if AI_PROVIDER in {"qwen", "openai", "openai_compatible"}:
        reply = call_openai_compatible(prompt, timeout=timeout, purpose=purpose)
        if reply:
            return reply
    return call_hermes(prompt, timeout=timeout, purpose=purpose)


def ai_generate(intent: str, messages: list, job_info: dict) -> Optional[str]:
    """主入口：成功返回回复字符串，失败返回 None（调用方用规则引擎 fallback）"""
    if not should_use_ai(intent):
        return None
    prompt = build_prompt(intent, messages, job_info or {})
    reply = call_llm(prompt, purpose=f"reply:{intent}")
    if reply:
        print(f"  AI 生成回复({intent}): {reply}", flush=True)
    return reply


def ai_review_match(job_info: dict, score: int, reason: str, min_score: int = 55) -> Optional[dict]:
    """
    边界分岗位二次判断。
    返回 {"apply": bool, "reason": str}；失败/关闭时返回 None，由规则分继续兜底。
    """
    if not should_use_ai("match_review"):
        return None

    prompt = f"""你是 BOSS 直聘 产品增长方向 岗位投递筛选助手。判断这个岗位是否值得突破规则分数继续投递。

【我的定位】
{RESUME_BRIEF}

【岗位】
公司：{job_info.get('company','未知')}
职位：{job_info.get('title','未知')}
薪资：{job_info.get('salary','未知')}
标签：{', '.join(job_info.get('tags', []) or [])}
JD节选：{(job_info.get('jd') or '')[:900]}

【规则打分】
score={score}, min_score={min_score}
规则原因：{reason}

判断标准：
- 只在 产品经理（移动端/小程序/APP/Web/ERP/CRM/SCRM/B2C平台/教育平台）、媒介投放（高校营销渠道/消费电子口碑营销/小红书抖音媒介投放/渠道增长）、媒介商务BD 方向值得放行。
- 明显纯技术(前端/后端/算法/测试/运维/开发)、金融/清算/风控、非技术销售（电话销售/招商/美业）、纯外包驻场，不要放行。
- 卫浴/建材/家具/家装/化工/制造/农业/物流/房地产/餐饮/服装等明显不相关行业，不要放行。
- 如果是大厂/高薪/教育产品/消费电子营销/增长产品 且产品/媒介相关，即使规则分略低也可以放行。
- 输出必须是 JSON，不要 markdown，不要解释。

JSON格式：
{{"apply": true 或 false, "reason": "20字以内中文原因"}}
"""
    out = call_llm(prompt, timeout=45, purpose="match_review")
    if not out:
        return None
    try:
        import re as _re
        m = _re.search(r"\{.*\}", out, _re.S)
        payload = json.loads(m.group(0) if m else out)
        apply = bool(payload.get("apply"))
        review_reason = str(payload.get("reason") or "").strip()
        if not review_reason:
            review_reason = "AI二次判断放行" if apply else "AI二次判断不放行"
        return {"apply": apply, "reason": review_reason[:80]}
    except Exception:
        text = out.strip().lower()
        if text.startswith(("true", "yes", "apply", "投", "放行")):
            return {"apply": True, "reason": out.strip()[:80]}
        if text.startswith(("false", "no", "skip", "不投", "跳过")):
            return {"apply": False, "reason": out.strip()[:80]}
    return None


# === AI 分类器：unknown意图时兜底，让LLM判断真实意图 ===
VALID_INTENTS = [
    "greeting", "ask_salary", "ask_experience", "ask_skills", "ask_education",
    "ask_available", "interview_invite", "ask_resume", "ask_location",
    "ask_project", "rejection", "ask_age", "ask_contact", "ask_tech_detail",
    "ask_outsource", "ask_overtime", "hr_confirm", "hr_ask_status",
    "system_noise", "scam_recruit", "od_outsource", "unknown",
]


def ai_classify(messages: list) -> Optional[str]:
    """
    unknown 兜底分类。把最近对话喂给 Hermes，让它从固定列表里选一个意图标签。
    返回意图字符串或 None（失败时调用方继续按 unknown 处理）。
    """
    if not AI_ENABLED:
        return None
    if not messages:
        return None

    # 只看最近 6 条，重点是 HR 最后一条
    recent = messages[-6:]
    history = ""
    for m in recent:
        role = "HR" if m.get("role") == "hr" else "我"
        history += f"{role}: {m.get('text','').strip()}\n"

    intents_str = ", ".join(VALID_INTENTS)
    prompt = f"""你是BOSS直聘聊天意图分类器。根据对话判断HR最后一条消息的意图，从下列标签里严格选一个：

可选标签：{intents_str}

标签含义速查：
- interview_invite: HR约面试/发时间地点/发会议链接
- ask_resume: HR要简历/附件/联系方式
- ask_tech_detail: HR问具体业务/产品细节（增长策略/投放ROI/数据分析/用户画像...）
- ask_project: HR问做过什么项目/业务
- ask_salary: HR问期望薪资/在职状态
- ask_outsource: HR问能否接受外包/驻场/OD
- ask_overtime: HR问加班/996/工作强度
- hr_ask_status: HR问"在看机会吗/方便聊吗/还在找吗"
- hr_confirm: HR只说"好的/收到/明白"等确认词
- rejection: 公司拒了/岗位不合适/这次不合适
- scam_recruit: 电话销售/网络推广/招商/美业销售等诈骗/骗业务岗
- system_noise: 系统自动提示/通知/招呼语冷启动
- od_outsource: 明确说外包/外派/驻场大厂
- unknown: 实在归不到任何类

【对话】
{history}

输出要求：只输出一个标签词，纯字母下划线，不要任何引号/解释/标点。
"""
    result = call_llm(prompt, timeout=30, purpose="classify")
    if not result:
        return None
    # 清理：取第一个 token
    result = result.strip().split()[0] if result.strip() else ""
    # 只保留字母下划线
    import re as _re
    result = _re.sub(r"[^a-z_]", "", result.lower())
    if result in VALID_INTENTS:
        print(f"  AI分类结果: {result}", flush=True)
        return result
    return None

