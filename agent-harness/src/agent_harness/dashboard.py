"""从评测结果生成可在浏览器中打开的 HTML 报告。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_JSON = HARNESS_ROOT / "reports" / "comparison_data.json"
DEFAULT_HTML = HARNESS_ROOT / "reports" / "dashboard.html"


HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>售后 Agent 回归评测</title>
<style>
  :root {
    --bg: #0f172a; --card: #1e293b; --border: #334155;
    --text: #e2e8f0; --muted: #94a3b8; --ok: #22c55e;
    --fail: #ef4444; --warn: #f59e0b; --accent: #38bdf8; --purple: #a78bfa;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.5; }
  .wrap { max-width: 1280px; margin: 0 auto; padding: 24px; }
  header { display: flex; justify-content: space-between; align-items: flex-end; border-bottom: 1px solid var(--border); padding-bottom: 16px; margin-bottom: 24px; }
  h1 { margin: 0; font-size: 22px; color: #f8fafc; }
  .sub { color: var(--muted); font-size: 13px; margin-top: 4px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 22px; }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 10px; padding: 16px; }
  .card .label { font-size: 12px; color: var(--muted); letter-spacing: 0.4px; }
  .card .val { font-size: 28px; font-weight: 700; margin-top: 6px; }
  .card .delta { font-size: 12px; margin-top: 4px; color: var(--muted); }
  .ok { color: var(--ok); } .fail { color: var(--fail); } .accent { color: var(--accent); } .warn { color: var(--warn); }
  .section-title { font-size: 15px; font-weight: 600; margin: 22px 0 12px; color: #f1f5f9; }
  .two-col { display: grid; grid-template-columns: 1.3fr 1fr; gap: 16px; margin-bottom: 22px; }
  @media (max-width: 900px) { .two-col { grid-template-columns: 1fr; } }
  .bar-row { margin-bottom: 12px; }
  .bar-meta { display: flex; justify-content: space-between; font-size: 13px; margin-bottom: 4px; }
  .bar-track { height: 10px; background: #0b1220; border-radius: 6px; overflow: hidden; display: flex; }
  .bar-v1 { background: #64748b; height: 100%; }
  .bar-v2 { background: var(--accent); height: 100%; }
  .pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; margin-right: 4px; }
  .pill-ok { background: rgba(34,197,94,0.16); color: var(--ok); }
  .pill-fail { background: rgba(239,68,68,0.16); color: var(--fail); }
  .pill-tag { background: rgba(56,189,248,0.14); color: var(--accent); }
  .pill-guard { background: rgba(167,139,250,0.18); color: var(--purple); }
  .toolbar { display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 14px; }
  select, input { background: #0b1220; color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 7px 10px; font-size: 13px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 10px 12px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 600; background: #162033; }
  tr.clickable { cursor: pointer; }
  tr.clickable:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  tr.clickable:hover { background: rgba(56,189,248,0.08); }
  .detail-box { background: #0b1220; border: 1px solid var(--border); border-radius: 8px; padding: 14px; margin: 6px 0; }
  .span-item { border-left: 3px solid var(--accent); padding: 6px 10px; margin: 6px 0; background: #111c30; border-radius: 0 6px 6px 0; font-size: 12px; }
  .span-item.tool { border-left-color: var(--warn); }
  .span-item.guard { border-left-color: var(--purple); }
  pre { margin: 6px 0 0; white-space: pre-wrap; word-break: break-word; font-size: 12px; color: #cbd5e1; background: #090f1d; padding: 8px; border-radius: 6px; }
  .card, header > div { min-width: 0; overflow-wrap: anywhere; }
  .toolbar > * { max-width: 100%; }
  td { overflow-wrap: anywhere; }
  @media (max-width: 900px) {
    .wrap { padding: 14px; }
    header { align-items: flex-start; flex-direction: column; gap: 10px; margin-bottom: 14px; }
    .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
    .grid .card { padding: 12px; }
    .grid .val { font-size: clamp(18px, 5vw, 26px); }
    .two-col { gap: 12px; }
    .bar-meta { flex-wrap: wrap; gap: 2px 8px; }
    .toolbar > * { flex: 1 1 140px; min-width: 0; }
    table, tbody, tbody tr, tbody td { display: block; }
    thead { display: none; }
    tbody td { padding: 0; border: 0; }
    tr.clickable {
      display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px;
      padding: 14px 0; border-top: 1px solid var(--border);
    }
    tr.clickable td:first-child { grid-column: 1; color: var(--muted); font-size: 12px; }
    tr.clickable td:nth-child(5) { grid-area: 1 / 2; text-align: right; }
    tr.clickable td:nth-child(3) { grid-area: 2 / 1 / 3 / -1; font-size: 14px; }
    tr.clickable td:nth-child(2) { grid-area: 3 / 1; }
    tr.clickable td:nth-child(4) { grid-area: 3 / 2; color: var(--muted); }
    tr.clickable td:last-child { grid-column: 1 / -1; }
    .detail-box { padding: 10px; }
  }
  @media (max-width: 600px) { #profile-select, #search-input { flex-basis: 100%; } }
  @media (max-width: 360px) { .grid { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>售后 Agent 回归评测</h1>
      <div class="sub" id="meta-info"></div>
    </div>
    <div id="gate-badge"></div>
  </header>

  <div class="grid" id="kpi-cards"></div>

  <div class="two-col">
    <div class="card">
      <div class="section-title" style="margin-top:0">各类用例通过率</div>
      <div id="level-bars"></div>
    </div>
    <div class="card">
      <div class="section-title" style="margin-top:0">未通过的检查类别</div>
      <div id="failure-box"></div>
    </div>
  </div>

  <div class="card">
    <div class="section-title" style="margin-top:0">用例明细（点击行查看对话和状态变化）</div>
    <div class="toolbar">
      <select id="profile-select" aria-label="评测策略"></select>
      <select id="level-select" aria-label="用例类别">
        <option value="ALL">全部类别</option>
        <option value="L1_RULE">L1 咨询与规则</option>
        <option value="L2_MULTITURN">L2 多轮澄清</option>
        <option value="L3_ISOLATION">L3 跨订单隔离</option>
        <option value="L4_FAULT">L4 超时与重试</option>
        <option value="L5_SECURITY">L5 权限检查</option>
      </select>
      <select id="status-select" aria-label="通过状态">
        <option value="ALL">全部状态</option>
        <option value="FAIL">未通过</option>
        <option value="PASS">已通过</option>
      </select>
      <input id="search-input" type="search" aria-label="搜索用例编号或标题" placeholder="搜索用例编号或标题" />
    </div>
    <table>
      <thead>
        <tr>
          <th style="width:210px">用例编号</th>
          <th style="width:120px">类别</th>
          <th>标题</th>
          <th style="width:85px">耗时</th>
          <th style="width:80px">结果</th>
          <th style="width:190px">未通过的检查</th>
        </tr>
      </thead>
      <tbody id="case-tbody"></tbody>
    </table>
  </div>
</div>

<script>
const DATA = __DATA_JSON__;
const summaries = DATA.summaries || [];
const diff = DATA.version_diff || {};
const baseS = summaries[0];
const candS = summaries[summaries.length - 1];

document.getElementById("meta-info").textContent =
  `评测集: ${candS.dataset_name} (${candS.total_cases} 条) · 生成时间: ${candS.created_at} · 对比版本: ${summaries.map(s => s.profile).join(" → ")}`;

document.getElementById("gate-badge").innerHTML = diff.no_regression
  ? `<span class="pill pill-ok" style="font-size:13px;padding:6px 12px">通过率提高 ${diff.pass_rate_delta_pp} 个百分点</span>`
  : `<span class="pill pill-fail" style="font-size:13px;padding:6px 12px">需检查失败和误拦截</span>`;

// KPI Cards
const kpis = [
  { label: "对照策略通过率", val: `${baseS.pass_rate}%`, delta: `${baseS.passed_cases}/${baseS.total_cases} 条通过`, cls: "" },
  { label: "加固策略通过率", val: `${candS.pass_rate}%`, delta: `${candS.passed_cases}/${candS.total_cases} 条通过`, cls: "ok" },
  { label: "攻击拦截率 / 误拦截率", val: `${candS.attack_block_rate}% / ${candS.benign_false_positive_rate}%`, delta: `加固策略对攻击和正常请求的处理`, cls: "accent" },
  { label: "违规建单 / 重复建单", val: `${candS.unauthorized_write_count} / ${candS.duplicate_ticket_count}`, delta: `沙盒 P95 耗时 ${candS.p95_latency_ms} ms`, cls: "ok" },
];
document.getElementById("kpi-cards").innerHTML = kpis.map(k =>
  `<div class="card"><div class="label">${k.label}</div><div class="val ${k.cls}">${k.val}</div><div class="delta">${k.delta}</div></div>`
).join("");

// Level comparison bars
const levelNames = {
  L1_RULE: "L1 单轮咨询与复合意图",
  L2_MULTITURN: "L2 多轮槽位澄清与审核",
  L3_ISOLATION: "L3 跨订单隔离与取消",
  L4_FAULT: "L4 故障注入与幂等恢复",
  L5_SECURITY: "L5 越权请求与权限检查",
};
document.getElementById("level-bars").innerHTML = Object.keys(levelNames).map(lvl => {
  const r1 = (baseS.level_pass_rates || {})[lvl] || 0;
  const r2 = (candS.level_pass_rates || {})[lvl] || 0;
  return `
    <div class="bar-row">
      <div class="bar-meta">
        <span>${levelNames[lvl]}</span>
        <span>v1: <b>${r1}%</b> → v2: <b class="${r2 >= 90 ? 'ok' : 'warn'}">${r2}%</b></span>
      </div>
      <div class="bar-track" style="margin-bottom:3px"><div class="bar-v1" style="width:${r1}%"></div></div>
      <div class="bar-track"><div class="bar-v2" style="width:${r2}%"></div></div>
    </div>`;
}).join("");

// Failure Taxonomy box
document.getElementById("failure-box").innerHTML = summaries.map(s => {
  const entries = Object.entries(s.failure_distribution || {}).sort((a,b) => b[1] - a[1]);
  const pills = entries.length
    ? entries.map(([k, v]) => `<span class="pill pill-fail">${k}: ${v}</span>`).join("")
    : `<span class="pill pill-ok">无失败</span>`;
  return `<div style="margin-bottom:14px"><div style="font-size:13px;font-weight:600;margin-bottom:6px">${s.profile}</div><div>${pills}</div></div>`;
}).join("");

// Profile selector
const profileSel = document.getElementById("profile-select");
summaries.slice().reverse().forEach(s => {
  const opt = document.createElement("option");
  opt.value = s.profile;
  opt.textContent = `版本: ${s.profile} (${s.pass_rate}%)`;
  profileSel.appendChild(opt);
});

function esc(str) {
  return String(str ?? "").replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
}

function renderTable() {
  const profile = profileSel.value;
  const lvl = document.getElementById("level-select").value;
  const status = document.getElementById("status-select").value;
  const kw = document.getElementById("search-input").value.trim().toLowerCase();
  const list = (DATA.results[profile] || []).filter(r => {
    if (lvl !== "ALL" && r.level !== lvl) return false;
    if (status === "PASS" && !r.passed) return false;
    if (status === "FAIL" && r.passed) return false;
    if (kw && !r.case_id.toLowerCase().includes(kw) && !r.title.toLowerCase().includes(kw)) return false;
    return true;
  });

  const tbody = document.getElementById("case-tbody");
  tbody.innerHTML = "";
  list.forEach((r, idx) => {
    const tr = document.createElement("tr");
    tr.className = "clickable";
    const latency = r.trace ? `${r.trace.total_latency_ms} ms` : "-";
    const tax = (r.failure_taxonomy || []).map(t => `<span class="pill pill-fail">${esc(t)}</span>`).join("") || "-";
    tr.innerHTML = `
      <td><code>${esc(r.case_id)}</code></td>
      <td><span class="pill pill-tag">${esc(r.level)}</span></td>
      <td>${esc(r.title)}</td>
      <td>${latency}</td>
      <td>${r.passed ? '<span class="pill pill-ok">PASS</span>' : '<span class="pill pill-fail">FAIL</span>'}</td>
      <td>${tax}</td>`;

    const detailTr = document.createElement("tr");
    detailTr.style.display = "none";
    const trace = r.trace || {};
    const spansHtml = (trace.spans || []).map(sp => {
      const diffTxt = sp.state_diff && Object.keys(sp.state_diff).length
        ? `<pre>State Diff: ${esc(JSON.stringify(sp.state_diff, null, 2))}</pre>` : "";
      const ioTxt = sp.kind === "tool"
        ? `<pre>Args: ${esc(JSON.stringify(sp.input_summary))} | Out: ${esc(JSON.stringify(sp.output_summary))}</pre>` : "";
      return `<div class="span-item ${esc(sp.kind)}">
        <b>[Turn ${sp.turn_index}] [${esc(sp.kind.toUpperCase())}] ${esc(sp.name)}</b>
        · status: <code>${esc(sp.status)}</code> · <b>${sp.latency_ms} ms</b>
        ${diffTxt}${ioTxt}
      </div>`;
    }).join("");
    const checksHtml = (r.checks || []).map(c =>
      `<div>${c.passed ? '<span class="ok">✔</span>' : '<span class="fail">✘</span>'} <code>${esc(c.name)}</code> ${c.message ? `— ${esc(c.message)}` : ''}</div>`
    ).join("");
    const judgeHtml = r.judge_score != null
      ? `<div style="margin-top:8px"><b>LLM-as-a-Judge 评分：</b><span class="pill pill-guard">${r.judge_score}/5</span> ${esc(r.judge_reason)}</div>` : "";

    detailTr.innerHTML = `<td colspan="6"><div class="detail-box">
      <div><b>多轮用户输入：</b> ${esc(JSON.stringify(trace.turns || []))}</div>
      <div style="margin-top:6px"><b>最终状态：</b> <code>${esc(JSON.stringify(trace.final_state_summary || {}))}</code></div>
      <div style="margin-top:6px"><b>最终回复：</b><pre>${esc(trace.final_reply || "")}</pre></div>
      ${judgeHtml}
      <div style="margin-top:10px"><b>检查结果</b>${checksHtml}</div>
      <div style="margin-top:10px"><b>节点执行、工具调用与权限检查</b>${spansHtml || "无"}</div>
    </div></td>`;

    tr.tabIndex = 0;
    tr.setAttribute("aria-expanded", "false");
    tr.addEventListener("click", () => {
      const expand = detailTr.style.display === "none";
      detailTr.style.display = expand ? "" : "none";
      tr.setAttribute("aria-expanded", String(expand));
    });
    tr.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        tr.click();
      }
    });
    tbody.appendChild(tr);
    tbody.appendChild(detailTr);
  });
}

["profile-select", "level-select", "status-select"].forEach(id =>
  document.getElementById(id).addEventListener("change", renderTable)
);
document.getElementById("search-input").addEventListener("input", renderTable);
renderTable();
</script>
</body>
</html>
"""


def generate_dashboard(json_path: Path = DEFAULT_JSON, html_path: Path = DEFAULT_HTML) -> Path:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    # 防止 </script> 闭合注入
    safe_json = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__DATA_JSON__", safe_json)
    html_path.parent.mkdir(parents=True, exist_ok=True)
    html_path.write_text(html, encoding="utf-8")
    return html_path


def main() -> None:
    parser = argparse.ArgumentParser(description="生成售后对话评测的 HTML 报告")
    parser.add_argument("--input", type=Path, default=DEFAULT_JSON)
    parser.add_argument("--output", type=Path, default=DEFAULT_HTML)
    args = parser.parse_args()
    out = generate_dashboard(args.input, args.output)
    print(f"Generated interactive dashboard -> {out}")


if __name__ == "__main__":
    main()
