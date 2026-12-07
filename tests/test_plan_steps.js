// Created: 2026-11-28
// Author: gitdotkon
// derivePlanSteps / extractPlan 的零依赖自测：`node tests/test_plan_steps.js`
// 不复制实现：从 static/index.html 里把这两个纯函数扣出来 eval，防止测试与页面漂移。
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "static", "index.html"), "utf8");

function slice(startMark, endMark) {
  const i = html.indexOf(startMark);
  const j = html.indexOf(endMark, i);
  if (i < 0 || j < 0) throw new Error("抠不出代码段：" + startMark);
  return html.slice(i, j);
}

const code =
  slice("  const PLAN_ITEM_RE", "  function planCardNode") + "\nmodule.exports = { extractPlan, derivePlanSteps };";
const mod = { exports: {} };
new Function("module", code)(mod);
const { extractPlan, derivePlanSteps } = mod.exports;

let fails = 0;
const check = (name, cond, detail = "") => {
  console.log((cond ? "  ok   " : "  FAIL ") + name + (!cond && detail ? "  <- " + detail : ""));
  if (!cond) fails++;
};
const st = (r) => r.steps.map((s) => s.state).join(",");

// ------------------------------------------------------------------ extractPlan
console.log("\n[extractPlan]");
check("识别编号列表", extractPlan("1. 收集资料\n2. 分析\n3. 写报告")?.length === 3);
check("支持「1、」和「1)」", extractPlan("1、甲\n2）乙")?.length === 2);
check("只有一条不算计划", extractPlan("1. 只做一件事") === null);
check("超过 8 条不算计划", extractPlan(Array.from({ length: 9 }, (_, i) => `${i + 1}. 步骤`).join("\n")) === null);
check("单项超 40 字不算计划", extractPlan("1. " + "长".repeat(41) + "\n2. 乙") === null);
check("列表被正文打断不算计划", extractPlan("1. 甲\n正文插入\n2. 乙") === null);

// ------------------------------------------------------------------ 打勾推进
console.log("\n[derivePlanSteps]");
const planEv = { role: "assistant", content: "1. 收集资料\n2. 分析定价\n3. 写报告" };
let r = derivePlanSteps([planEv], "running");
check("刚出计划全 pending", st(r) === "pending,pending,pending", st(r));

r = derivePlanSteps([planEv, { role: "assistant", content: "开始", tool_calls: [{ id: "c1", name: "execute" }] }], "running");
check("工具调用把第一条置 running", st(r) === "running,pending,pending", st(r));

r = derivePlanSteps([
  planEv,
  { role: "tool", name: "execute", content: "ok", tool_call_id: "c1" },
], "running");
check("tool 事件同样能推进", st(r) === "running,pending,pending", st(r));

r = derivePlanSteps([
  planEv,
  { role: "assistant", content: "✅ 步骤 1 完成：拿到 12 篇资料", tool_calls: [] },
], "running");
check("✅ 步骤 1 划掉第一条", st(r) === "done,pending,pending", st(r));

r = derivePlanSteps([
  planEv,
  { role: "assistant", content: "✅ 步骤 1 完成", tool_calls: [{ id: "c", name: "execute" }] },
  { role: "tool", content: "x", tool_call_id: "c" },
  { role: "assistant", content: "✅ 步骤 2 完成", tool_calls: [{ id: "d", name: "execute" }] },
], "running");
check("逐条推进：前两条 done，第三条 running", st(r) === "done,done,running", st(r));

// ------------------------------------------------------------------ 收尾规则
console.log("\n[收尾]");
r = derivePlanSteps([planEv, { role: "assistant", content: "✅ 步骤 1 完成" }], "done");
check("done 收尾不谎报后面步骤", st(r) === "done,pending,pending", st(r));
check("未逐条汇报给出浅色提示", (r.note || "").includes("未逐条汇报"), r.note);

r = derivePlanSteps([
  planEv,
  { role: "assistant", content: "✅ 步骤 1 完成", tool_calls: [{ id: "c", name: "execute" }] },
], "cancelled");
check("打断把 running 标 failed（已报的仍算 done）", st(r) === "done,failed,pending", st(r));

r = derivePlanSteps([
  planEv,
  { role: "assistant", content: "先看数据：1.5 倍增长\n2. 不是列表项" },
], "running");
check("「1.5 倍」这种正文不会被误判成计划", !r.steps.some(s => s.text === "倍增长"), st(r));

r = derivePlanSteps([
  planEv,
  { role: "assistant", content: "✅ 步骤 3 完成：直接报最后一步" },
], "running");
check("跳号只划命中的那条", st(r) === "pending,pending,done", st(r));

// ------------------------------------------------------------------ 改计划
console.log("\n[改计划]");
r = derivePlanSteps([
  planEv,
  { role: "assistant", content: "✅ 步骤 1 完成", tool_calls: [{ id: "c", name: "execute" }] },
  { role: "assistant", content: "计划调整：\n1. 换个数据源\n2. 补定价表\n3. 重写结论" },
], "running");
check("改计划不重置清单", st(r) === "done,running,pending", st(r));
check("改计划以附注呈现", (r.note || "").includes("Agent 调整了计划"), r.note);

// ------------------------------------------------------------------ 无计划
console.log("\n[无计划]");
check("没有列表就不出卡",
  derivePlanSteps([{ role: "assistant", content: "直接给你结论" }], "running") === null);
check("system/error 不参与推导",
  derivePlanSteps([{ role: "error", content: "1. 这不是计划\n2. 也不是" }], "running") === null);

console.log("\n" + (fails ? `${fails} 条失败` : "全部通过"));
process.exit(fails ? 1 : 0);
