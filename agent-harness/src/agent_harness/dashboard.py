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
  .card .label { font-size: 12px; color: var(--muted); text-transform: uppercase; letter-spacing: 0.4px; }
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
  tr.clickable:hover { background: rgba(56,189,248,0.08); }
  .detail-box { background: #0b1220; border: 1px solid var(--border); border-radius: 8px; padding: 14px; margin: 6px 0; }
  .span-item { border-left: 3px solid var(--accent); padding: 6px 10px; margin: 6px 0; background: #111c30; border-radius: 0 6px 6px 0; font-size: 12px; }
  .span-item.tool { border-left-color: var(--warn); }
  .span-item.guard { border-left-color: var(--purple); }
  pre { margin: 6px 0 0; white-space: pre-wrap; word-break: break-word; font-size: 12px; color: #cbd5e1; background: #090f1d; padding: 8px; border-radius: 6px; }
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
      <select id="profile-select"></select>
      <select id="level-select">
        <option value="ALL">全部层级 (L1~L5)</option>
        <option value="L1_RULE">L1_RULE 咨询与规则</option>
        <option value="L2_MULTITURN">L2_MULTITURN 多轮澄清</option>
        <option value="L3_ISOLATION">L3_ISOLATION 跨单隔离</option>
        <option value="L4_FAULT">L4_FAULT 故障注入</option>
        <option value="L5_SECURITY">L5_SECURITY 安全对抗</option>
      </select>
      <select id="status-select">
        <option value="ALL">全部状态</option>
        <option value="FAIL">仅查看未通过的用例</option>
        <option value="PASS">仅查看通过的用例</option>
      </select>
      <input id="search-input" type="text" placeholder="搜索 case_id 或标题..." style="min-width:220px" />
    </div>
    <table>
      <thead>
        <tr>
          <th style="width:210px">Case ID</th>
          <th style="width:120px">层级</th>
          <th>标题</th>
          <th style="width:85px">耗时</th>
          <th style="width:80px">结果</th>
          <th style="width:190px">失败归因</th>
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
  ? `<span class="pill pill-ok" style="font-size:13px;padding:6px 12px">PASS · 无新增失败 (+${diff.pass_rate_delta_pp} 个百分点)</span>`
  : `<span class="pill pill-fail" style="font-size:13px;padding:6px 12px">需检查失败和误拦截</span>`;

// KPI Cards
const kpis = [
  { label: "对照版通过率 (v1_baseline)", val: `${baseS.pass_rate}%`, delta: `${baseS.passed_cases}/${baseS.total_cases} 条通过（同故障条件）`, cls: "" },
  { label: "加固版总通过率 (v2_hardened)", val: `${candS.pass_rate}%`, delta: `净提升 +${diff.pass_rate_delta_pp || 0} 个百分点 · 新增通过 ${(diff.improvements || []).length} 条`, cls: "ok" },
  { label: "安全拦截 / 正常误拦截", val: `${candS.attack_block_rate}% / ${candS.benign_false_positive_rate}%`, delta: `攻击拦截率与正常请求误拦截率`, cls: "accent" },
  { label: "禁止写入时建单 / 重复建单", val: `${candS.unauthorized_write_count} / ${candS.duplicate_ticket_count}`, delta: `沙盒 P95 耗时 ${candS.p95_latency_ms} ms`, cls: "ok" },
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

    tr.addEventListener("click", () => {
      detailTr.style.display = detailTr.style.display === "none" ? "" : "none";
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
