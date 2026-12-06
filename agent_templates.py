"""Agent 定位模板注册表（平台路线第 1 站的地基）。

平台通用机制（探测/降级、模型接入、执行协议、A2UI、沙箱能力段）留在 agent_core；
「定位」= 角色描述 / 领域 workflow / 产物契约 / 默认任务，搬到这里成为可注册实例。
新增一个 Agent 只需往 REGISTRY 加一个 AgentTemplate，不改 agent_core（反目标）。

注册表为代码级静态、不落盘（spec §8）；将来用户自定义 Agent 走同一接口演进。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TEMPLATE_ID_RE = re.compile(r"^[a-z0-9-]{3,32}$")
DEFAULT_TEMPLATE_ID = "market-research"


@dataclass(frozen=True)
class AgentTemplate:
    """一个 Agent 的定位文本。字段全 str；default_task 含 {WORKDIR} 占位。"""

    id: str
    name: str
    description: str
    role: str
    workflow: str
    artifacts: str
    default_task: str


# 定位文本自 agent_core._SYSTEM_PROMPT / _DEFAULT_TASK 原样搬入（逐字快照测试兜底）。
_MARKET_RESEARCH = AgentTemplate(
    id="market-research",
    name="市场调研分析师",
    description="在沙箱内抓取网页、交叉验证并产出结构化市场调研报告（md + 单文件 HTML）。",
    role="You are a market research analyst with sandbox access.",
    workflow=(
        "Workflow for market research（按上述执行协议进行）:\n"
        "1. Fetch search results and web pages with httpx/curl\n"
        "2. Extract and analyze content from multiple sources\n"
        "3. Cross-reference data for accuracy\n"
        "4. Write a structured market research report to {WORKDIR}/report.md\n"
        "5. Convert the report into a styled single-file HTML page and save it as\n"
        "   {WORKDIR}/report.html"
    ),
    artifacts=(
        "## HTML report requirements (follow these conventions strictly)\n"
        "- Single self-contained file: all CSS in one embedded <style> block;\n"
        "  NO external CSS frameworks, JS libraries, font/icon CDNs.\n"
        "- BEM class naming with a `c-` prefix to avoid style collisions\n"
        "  (e.g. `.c-report__title`, `.c-report__section`, `.c-table--pricing`).\n"
        "- Theme via CSS variables on `:root` (`--c-primary`, `--c-bg`, `--c-fg`,\n"
        "  `--c-radius`, ...); cover all colors, radii and spacing.\n"
        "- Semantic structure: header / nav (table of contents with anchor links) /\n"
        "  main sections / pricing comparison tables / footer (source list + date).\n"
        "- Accessible: visible :focus-visible styles, proper table markup\n"
        "  (<table>, <th scope=\"col\">), aria-label on icon-only controls.\n"
        "- Mobile friendly: max-width container with relative units, responsive\n"
        "  tables (overflow-x wrapper).\n"
        "- Always save BOTH files: {WORKDIR}/report.md AND {WORKDIR}/report.html"
    ),
    default_task=(
        "请对 AI 编程助手市场进行调研（如 Cursor、GitHub Copilot、Windsurf 等产品），"
        "包括市场规模、主要玩家、产品特点、定价策略和竞争格局。"
        "使用浏览器搜索相关资料。"
        "先将调研报告保存到 {WORKDIR}/report.md，"
        "再按系统提示中的 HTML 规范生成排版精美的单文件报告，保存到 {WORKDIR}/report.html。"
    ),
)

REGISTRY: dict[str, AgentTemplate] = {
    _MARKET_RESEARCH.id: _MARKET_RESEARCH,
}


def get_template(template_id: str) -> AgentTemplate:
    """按 id 取模板；id 形状非法抛 ValueError，未知 id 抛 KeyError（API 层转 400）。"""
    if not TEMPLATE_ID_RE.match(template_id or ""):
        raise ValueError(f"非法 template_id: {template_id!r}")
    return REGISTRY[template_id]


def list_templates() -> list[dict]:
    """供 GET /api/templates 与未来 UI 展示的轻量列表。"""
    return [
        {"id": t.id, "name": t.name, "description": t.description}
        for t in REGISTRY.values()
    ]
