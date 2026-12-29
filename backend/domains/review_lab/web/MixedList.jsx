import React, { useEffect, useState } from "react";
import List from "./List.jsx";
import Document from "./Document.jsx";

// 本领域合成演示：先看整表，选择资料后在同页为该行准备草稿与 AI 请求。
export default function MixedList({ api, setPageSnapshot, changeToken, locateObject, focusObject,
  onFocusConsumed, accessBlocked, pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, PageTemplates, decide, refreshExternal }) {
  const [rows, setRows] = useState([]);
  const [selected, setSelected] = useState(null);
  const [note, setNote] = useState("");
  const [base, setBase] = useState(null);
  const [dirty, setDirty] = useState(false);
  const [drafts, setDrafts] = useState({});
  const [message, setMessage] = useState("");
  function choose(row) {
    const saved = drafts[row.id];
    setSelected(row); setNote(saved?.note ?? row.note);
    setBase(saved?.base ?? row.version); setDirty(Boolean(saved));
  }
  useEffect(() => {
    let active = true;
    if (accessBlocked) { setRows([]); return () => { active = false; }; }
    api.get("/api/business/documents").then((items) => {
      if (!active) return;
      setRows(items);
      if (selected) {
        const fresh = items.find((row) => row.id === selected.id);
        if (!fresh) { setSelected(null); return; }
        setSelected(fresh);
        if (!dirty) { setNote(fresh.note); setBase(fresh.version); }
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
    setPageSnapshot(selected ? { object: { type: "review_lab.document", id: selected.id, version: selected.version },
      draft: { note }, draft_base_version: base } : { object: null, draft: {} });
  }, [selected, note, base, dirty, setPageSnapshot]);
  if (accessBlocked) return <div><h2>资料协同列表</h2><p>当前对象的访问已受限制。</p>
    <button type="button" onClick={() => { setRows([]); setSelected(null); setNote(""); setBase(null); }}>返回整表</button></div>;
  const Template = PageTemplates.List;
  return <Template title="资料协同列表" description="未选资料时查看整表；选中后在本页围绕该资料工作。"
    context={selected ? `已选资料 ${selected.id} · v${selected.version}` : "当前查看整表"}>
    <button type="button" className="secondary" onClick={() => { setSelected(null); setNote(""); setBase(null); }}>查看整表</button>
    <PageOps scenes={pageScenes.filter((scene) => selected || scene.requires_object === false)}
      defaultSceneId={selected ? "review_lab.read_document" : "review_lab.overview_digest"} runScene={runScene} />
    <div className="e2-table-wrap"><table className="e2-table"><thead><tr><th>编号</th><th>标题</th><th>类别 / 来源</th><th>正式备注</th><th>操作</th></tr></thead>
      <tbody>{rows.map((row) => <tr key={row.id} aria-selected={selected?.id === row.id}>
        <td>{row.id}</td><td>{row.title}</td><td>{row.category || "未补充"}{row.source_context && <><br /><small>{row.source_context}</small></>}</td><td>{row.note}</td>
        <td><button type="button" onClick={() => choose(row)}>在本页选中 {row.id}</button>
          <button type="button" onClick={() => locateObject?.("review_lab.document", row.id)}>定位资料并继续工作</button></td>
      </tr>)}</tbody></table>{!rows.length && <p className="e2-empty">暂无可展示的资料。</p>}</div>
    {selected && <div className="draft-panel"><label>资料 {selected.id} 备注草稿
      <input aria-label="列表备注草稿" value={note} onChange={(event) => { const value = event.target.value;
        setNote(value); setDirty(true); setDrafts((prev) => ({ ...prev, [selected.id]: { note: value, base } })); }} /></label>
      {base !== selected.version && <p role="status">草稿基于旧版本，请核对最新数据</p>}
      {base !== selected.version && <button type="button" onClick={() => { setBase(selected.version);
        if (dirty) setDrafts((prev) => ({ ...prev, [selected.id]: { note, base: selected.version } })); }}>已核对最新数据</button>}
    </div>}
    {message && <p role="alert">{message}</p>}
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} refreshExternal={refreshExternal} />}
  </Template>;
}
MixedList.resultView = (run) => List.resultView?.(run) || null;
MixedList.candidateField = Document.candidateField;
MixedList.candidateAmendInput = Document.candidateAmendInput;
