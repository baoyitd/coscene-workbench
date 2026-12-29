import React, { useEffect, useState } from "react";
import Board from "./Board.jsx";
import Quote from "./Quote.jsx";
import "./flagship.css";

// 本领域合成演示：整表和单行上下文共享页面，但每次请求固定当前选择。
export default function MixedBoard({ api, setPageSnapshot, changeToken, locateObject, focusObject,
  onFocusConsumed, accessBlocked, pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, PageTemplates, decide, refreshExternal }) {
  const [rows, setRows] = useState([]);
  const [selected, setSelected] = useState(null);
  const [discount, setDiscount] = useState(0);
  const [base, setBase] = useState(null);
  const [dirty, setDirty] = useState(false);
  const [drafts, setDrafts] = useState({});
  const [message, setMessage] = useState("");
  function choose(row) {
    const saved = drafts[row.id];
    setSelected(row); setDiscount(saved?.discount ?? row.discount);
    setBase(saved?.base ?? row.version); setDirty(Boolean(saved));
  }
  useEffect(() => {
    let active = true;
    if (accessBlocked) { setRows([]); return () => { active = false; }; }
    api.get("/api/business/quotes").then((items) => {
      if (!active) return;
      setRows(items);
      if (selected) {
        const fresh = items.find((row) => row.id === selected.id);
        if (!fresh) { setSelected(null); return; }
        setSelected(fresh);
        if (!dirty) { setDiscount(fresh.discount); setBase(fresh.version); }
      }
    }).catch((error) => { if (active) setMessage(error.message); });
    return () => { active = false; };
  }, [changeToken, accessBlocked]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!focusObject?.objectId) return;
    const row = rows.find((item) => item.id === focusObject.objectId);
    if (row) { choose(row); onFocusConsumed?.(); }
  }, [focusObject, rows]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    setPageSnapshot(selected ? { object: { type: "pricing_lab.quote", id: selected.id, version: selected.version },
      draft: { discount }, draft_base_version: base } : { object: null, draft: {} });
  }, [selected, discount, base, dirty, setPageSnapshot]);
  if (accessBlocked) return <div><h2>报价协同看板</h2><p>当前对象的访问已受限制。</p>
    <button type="button" onClick={() => { setRows([]); setSelected(null); setBase(null); }}>返回整表</button></div>;
  const Template = PageTemplates.Board;
  return <Template title="报价协同看板" description="在当前页面选择报价、查看事实，并由领域规则形成可确认的建议。"
    context={selected ? `已选报价 ${selected.id} · v${selected.version}` : "当前查看整表"}>
    <button type="button" className="secondary" onClick={() => { setSelected(null); setBase(null); }}>查看整表</button>
    <PageOps scenes={pageScenes.filter((scene) => selected || scene.requires_object === false)}
      defaultSceneId={selected ? "pricing_lab.check_quote" : "pricing_lab.board_summary"} runScene={runScene} />
    <div className="e2-table-wrap"><table className="e2-table"><thead><tr><th>报价</th><th>品名 / 业务背景</th><th>渠道</th><th>正式折扣</th><th>操作</th></tr></thead>
      <tbody>{rows.map((row) => <tr key={row.id} aria-selected={selected?.id === row.id}>
        <td>{row.id}</td><td>{row.product_name || "未补充"}{row.price_context && <><br /><small>{row.price_context}</small></>}</td><td>{row.channel}</td><td>{row.discount}%</td>
        <td><button type="button" onClick={() => choose(row)}>在本页选中 {row.id}</button>
          <button type="button" onClick={() => locateObject?.("pricing_lab.quote", row.id)}>定位报价并继续工作</button></td>
      </tr>)}</tbody></table>{!rows.length && <p className="e2-empty">暂无可展示的报价。</p>}</div>
    {selected && <div className="draft-panel"><label>报价 {selected.id} 折扣草稿（%）
      <input type="number" aria-label="看板折扣草稿" value={discount} onChange={(event) => { const value = Number(event.target.value);
        setDiscount(value); setDirty(true); setDrafts((prev) => ({ ...prev, [selected.id]: { discount: value, base } })); }} /></label>
      {base !== selected.version && <p role="status">草稿基于旧版本，请核对最新数据</p>}
      {base !== selected.version && <button type="button" onClick={() => { setBase(selected.version);
        if (dirty) setDrafts((prev) => ({ ...prev, [selected.id]: { discount, base: selected.version } })); }}>已核对最新数据</button>}
    </div>}
    {message && <p role="alert">{message}</p>}
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} refreshExternal={refreshExternal} />}
  </Template>;
}
MixedBoard.resultView = (run) => Board.resultView?.(run) || Quote.resultView?.(run) || null;
MixedBoard.candidateField = Quote.candidateField;
MixedBoard.candidateImpact = Quote.candidateImpact;
