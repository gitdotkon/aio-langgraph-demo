// skillSelectionBudget 的零依赖自测：`node tests/test_skill_picker.js`
// 不复制实现：从 static/index.html 抠出纯函数 eval，防测试与页面漂移。
const fs = require("node:fs");
const path = require("node:path");
const html = fs.readFileSync(path.join(__dirname, "..", "static", "index.html"), "utf8");
function slice(startMark, endMark) {
  const i = html.indexOf(startMark);
  const j = html.indexOf(endMark, i);
  if (i < 0 || j < 0) throw new Error("抠不出代码段：" + startMark);
  return html.slice(i, j);
}
const code = slice("  const SKILL_MAX_COUNT", "  function syncSkillBadge")
  + "\nmodule.exports = { skillSelectionBudget, SKILL_MAX_COUNT, SKILL_MAX_BYTES };";
const mod = { exports: {} };
new Function("module", code)(mod);
const { skillSelectionBudget } = mod.exports;
let fails = 0;
const check = (name, cond, detail = "") => {
  console.log((cond ? "  ok   " : "  FAIL ") + name + (!cond && detail ? "  <- " + detail : ""));
  if (!cond) fails++;
};
const skills = [
  { id: "a", name: "甲", size: 60 * 1024 },
  { id: "b", name: "乙", size: 60 * 1024 },
  { id: "c", name: "丙", size: 8 * 1024 },
  { id: "bad", corrupted: true },
];
check("预算内 ok", skillSelectionBudget(["a", "b", "c"], skills).ok === true);
check("字节数正确", skillSelectionBudget(["a", "c"], skills).bytes === 68 * 1024);
check("超数量不 ok", skillSelectionBudget(["a", "b", "c", "a", "b", "c"], skills).ok === false);
check("超总量不 ok", skillSelectionBudget(["a", "b", "c"], skills.map(s =>
  s.id === "c" ? { ...s, size: 64 * 1024 } : s)).ok === false);
check("损坏项不计字节", skillSelectionBudget(["a", "bad"], skills).bytes === 60 * 1024);
check("空选择 ok", skillSelectionBudget([], skills).ok === true);
console.log();
if (fails) { console.log(fails + " 条失败"); process.exit(1); }
console.log("全部通过");