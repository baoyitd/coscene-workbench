import React, { useEffect, useState } from "react";
import "./flagship.css";

const statusNames = { draft: "草稿", reviewed: "已审阅" };
// 仅把现有领域说明中的字段名翻译成业务称呼，不推导阈值或更改口径。
const businessNote = (text) => typeof text === "string" ? text
  .replace(/status\/by_status/g, "状态统计")
  .replace(/draft=/g, "草稿=")
  .replace(/reviewed=/g, "已审阅=")
  .replace(/low_margin=/g, "毛利过薄=")
  .replace(/margins=/g, "毛利明细=")
  .replace(/risk=/g, "低于成本=") : text;

// 报价看板：无选中对象的页面。允许运行适用的只读场景（看板汇总）。
export default function Board({ api, setPageSnapshot, runs, changeToken, decide, locateObject,
                                 pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, defaultSceneId, refreshExternal }) {
  const [quotes, setQuotes] = useState([]);
  const [message, setMessage] = useState("");
  const [filter, setFilter] = useState("all");
  const summary = pageRuns.find((run) => run.scene_id === "pricing_lab.board_summary"
    && run.status === "succeeded" && run.result?.value && !run.derived_masked)?.result.value;
  const matches = (row) => filter === "all" || (filter === "risk" && summary?.risk?.includes(row.id))
    || (filter === "low_margin" && summary?.low_margin?.includes(row.id));
  useEffect(() => {
    api.get("/api/business/quotes").then(setQuotes).catch((error) => setMessage(error.message));
  }, [changeToken]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { setPageSnapshot({ object: null, draft: {} }); }, [setPageSnapshot]);
  return <div>
    <div className="price-hero"><div><h2>报价看板</h2>
      <p>查看渠道报价与毛利状态；汇总后可定位需要处理的报价。</p></div><span className="fact-tag">合成业务数据</span></div>
    <div className="price-kpis"><div className="price-kpi"><small>当前报价</small><strong>{quotes.length}<small>条</small></strong></div>
      <div className="price-kpi warn"><small>上次汇总 · 毛利过薄</small><strong>{summary ? summary.low_margin.length : "—"}<small>{summary ? "条" : "请先汇总"}</small></strong></div>
      <div className="price-kpi"><small>上次汇总 · 低于成本</small><strong>{summary ? summary.risk.length : "—"}<small>{summary ? "条" : "请先汇总"}</small></strong></div></div>
    <PageOps scenes={pageScenes} defaultSceneId={defaultSceneId} runScene={runScene} />
    {summary && <div className="summary-chips" aria-label="上次汇总事实筛选">
      <span>上次汇总时（可能与当前报价不同）</span>
      <span>共 {summary.count} 条</span>
      <button type="button" aria-pressed={filter === "all"} onClick={() => setFilter("all")}>全部</button>
      <button type="button" aria-pressed={filter === "risk"} onClick={() => setFilter("risk")}>低于成本</button>
      <button type="button" aria-pressed={filter === "low_margin"} onClick={() => setFilter("low_margin")}>毛利过薄</button>
      <span className="hint">{businessNote(summary.margin_note)}</span>
    </div>}
    <div className="quote-table-wrap price-table" role="region" aria-label="报价表格（可用左右方向键滚动）" tabIndex={0}
      onKeyDown={(event) => {
        if (event.target !== event.currentTarget) return;
        if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
          event.preventDefault();
          event.currentTarget.scrollBy({ left: event.key === "ArrowRight" ? 120 : -120 });
        } else if (event.key === "Home" || event.key === "End") {
          event.preventDefault();
          event.currentTarget.scrollLeft = event.key === "Home" ? 0 : event.currentTarget.scrollWidth;
        }
      }}>
      <table className="domain-table quote-table">
        <thead><tr><th>报价</th><th>品名 / 业务背景</th><th>渠道</th><th>基准价(分)</th><th>成本(分)</th><th>折扣</th><th>折后价(分)</th><th>上次汇总毛利(分)</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>{quotes.filter(matches).map((row) => <tr key={row.id} className={summary?.low_margin?.includes(row.id) ? "price-anomaly" : ""}>
          <td>{row.id}</td><td>{row.product_name || "未补充"}{row.price_context && <><br /><small>{row.price_context}</small></>}</td><td>{row.channel}</td><td>{row.base_price}</td><td>{row.cost}</td>
          <td>{row.discount}%</td>
          <td>{row.final_price}</td><td>{summary?.margins?.[row.id] ?? "请运行看板汇总"}</td>
          <td><span className="fact-tag" title={row.status_label || undefined}>{statusNames[row.status] || row.status}</span>{summary?.low_margin?.includes(row.id) && <span className="price-label">上次汇总：毛利过薄</span>}{!row.margin_ok && <span className="fact-tag danger">低于成本</span>}</td>
          <td><details className="row-menu"><summary>⋯ 操作</summary>
            <button type="button" onClick={() => locateObject?.("pricing_lab.quote", row.id)}>定位报价并继续工作</button>
          </details></td></tr>)}</tbody>
      </table>
    </div>
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} refreshExternal={refreshExternal} />}
    {message && <p className="notice error" role="alert">{message}</p>}
  </div>;
}

// 只呈现该领域实际返回的看板汇总，不在公共宿主推测字段或重新计算业务事实。
Board.resultView = (run) => {
  const value = run.result?.value;
  if (run.scene_id !== "pricing_lab.board_summary" || !value || value.masked
      || typeof value.count !== "number" || !value.by_status || typeof value.by_status !== "object"
      || Array.isArray(value.by_status) || Object.values(value.by_status).some((item) => typeof item !== "number")
      || !Array.isArray(value.risk) || value.risk.some((item) => typeof item !== "string")
      || !Array.isArray(value.low_margin) || value.low_margin.some((item) => typeof item !== "string")
      || !value.margins || typeof value.margins !== "object" || Array.isArray(value.margins)
      || Object.values(value.margins).some((item) => typeof item !== "number")
      || (value.status_note != null && typeof value.status_note !== "string")
      || (value.margin_note != null && typeof value.margin_note !== "string")) return null;
  return <div className="result-fields" data-testid="board-result">
    <strong>看板汇总</strong>
    <div className="result-summary"><span>共 {value.count} 条</span>
      {Object.entries(value.by_status).map(([key, count]) =>
        <span key={key}>{Object.hasOwn(statusNames, key) ? statusNames[key] : key} {count}</span>)}</div>
    <div className="result-groups">
      <p>低于成本：{value.risk.length ? value.risk.join("、") : "无"}</p>
      <p>毛利过薄：{value.low_margin.length ? value.low_margin.join("、") : "无"}</p>
    </div>
    <div className="result-table-wrap"><table aria-label="各报价折后毛利">
      <thead><tr><th>报价</th><th>折后毛利（分）</th></tr></thead>
      <tbody>{Object.entries(value.margins).map(([id, margin]) =>
        <tr key={id}><td>{id}</td><td>{margin}</td></tr>)}</tbody>
    </table></div>
    {(value.status_note || value.margin_note) && <details><summary>口径说明</summary>
      {value.status_note && <p>{businessNote(value.status_note)}</p>}{value.margin_note && <p>{businessNote(value.margin_note)}</p>}
    </details>}
  </div>;
};
