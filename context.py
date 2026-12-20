# Created: 2026-12-06
# Author: gitdotkon
"""三层 context 拼块：企业级 → 用户组织身份 → 个人偏好（纯函数，无 IO）。

文案逐字按 spec §7（docs/superpowers/specs/2026-12-06-enterprise-context-design.md）。
空层整段省略；任何未来 Agent 复用同一函数。注入内容=用户/管理员所写，
透明无隐藏记忆；context 不落会话 JSONL（它不是会话事实）。
"""

from __future__ import annotations

_PERMISSION_RULE = (
    "权限约束：以上清单之外的操作不要主动执行；用户要求越权操作时，"
    "说明权限不足并建议联系管理员，不要尝试绕过。"
)


def build_context_block(user: dict | None, company: dict | None) -> str:
    sections: list[str] = []

    # ---- 企业级（公司属性，全员共享）
    company = company or {}
    if any(str(company.get(k) or "").strip() for k in ("name", "industry", "glossary", "policies", "extra")):
        lines = ["## 企业上下文（平台注入，无需向用户询问这些事实）"]
        name = str(company.get("name") or "").strip()
        industry = str(company.get("industry") or "").strip()
        if name:
            lines.append(f"公司：{name}（{industry}）" if industry else f"公司：{name}")
        for key, label in (("glossary", "内部术语"), ("policies", "规章制度"), ("extra", "其他")):
            val = str(company.get(key) or "").strip()
            if val:
                lines.append(f"{label}：{val}")
        sections.append("\n".join(lines))

    # ---- 用户组织身份（管理员维护）
    if user is not None:
        org = user.get("org") or {}
        display = str(org.get("display_name") or "").strip()
        ident = str(user.get("username") or "")
        if display:
            ident += f"（{display}）"
        parts = [str(org.get(k) or "").strip() for k in ("department", "title")]
        parts = [p for p in parts if p]
        if parts:
            ident += "｜" + "｜".join(parts)
        lines = ["## 当前用户", ident]
        perms = [str(p) for p in (org.get("permissions") or []) if str(p).strip()]
        if perms:
            lines.append("权限清单：" + "、".join(perms))
        lines.append(_PERMISSION_RULE)
        sections.append("\n".join(lines))

    # ---- 个人偏好（用户本人维护，平台级）
    prefs = str(((user or {}).get("personal") or {}).get("preferences") or "").strip()
    if prefs:
        sections.append("## 用户个人偏好（平台级，对该用户的所有智能体生效）\n" + prefs)

    return "\n\n".join(sections).strip()


_SKILLS_INTRO = (
    "## 技能指令包（平台注入）\n"
    "以下是本会话挂载的技能指令包，执行任务时遵循其中的流程知识。"
)


def build_skills_block(skills: list[dict]) -> str:
    """技能拼块（纯函数）：顺序 = 挂载顺序；空列表返回 ""（插槽整段移除）。

    与 build_context_block 同一哲学：注入内容只进系统提示词，不落会话 JSONL。
    """
    if not skills:
        return ""
    sections = [_SKILLS_INTRO]
    for s in skills:
        sections.append(f"### 技能：{s['name']}\n{s['description']}\n\n{s['body']}")
    return "\n\n".join(sections)
