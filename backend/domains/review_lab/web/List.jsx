import React, { useEffect, useRef, useState } from "react";

// 列表页：领域自己加载业务数据；选中资料后向公共层提供页面/对象快照（无草稿）。
export default function List({ api, setPageSnapshot, decide, changeToken, focusObject, onFocusConsumed, locateObject, accessBlocked,
                               pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, defaultSceneId, refreshExternal }) {
  const [rows, setRows] = useState([]);
  const [selected, setSelected] = useState(null);
  useEffect(() => {
    if (!accessBlocked) api.get("/api/business/documents").then(setRows).catch(() => {});
  }, [accessBlocked]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    api.get("/api/business/documents").then(setRows).catch(() => {});
  }, [changeToken]); // eslint-disable-line react-hooks/exhaustive-deps
  // F07/R2-04：跨页候选找回入口——一次性定位，应用后消费，不再抢占手动选择
  useEffect(() => {
    if (focusObject?.objectId) {
      const match = rows.find((row) => row.id === focusObject.objectId);
      if (match) {
        setSelected(match);
        onFocusConsumed?.();
      }
    }
  }, [focusObject, rows]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    setPageSnapshot(selected ? { object: { type: "review_lab.document", id: selected.id, version: selected.version }, draft: {} } : null);
  }, [selected, setPageSnapshot]);
  // CF-WO-011：列表选择支持完整键盘操作（不依赖鼠标）：Tab 聚焦行，Enter/Space
  // 选择，↑/↓ 在行间移动；aria-activedescendant 语义由 focus + aria-selected 提供
  const listRef = useRef(null);
  const rowRefs = useRef({});
  function onRowKeyDown(event, row) {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      setSelected(row);
      return;
    }
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const index = rows.findIndex((item) => item.id === row.id);
      const next = rows[event.key === "ArrowDown" ? index + 1 : index - 1];
      if (next) rowRefs.current[next.id]?.focus();
    }
  }
  if (accessBlocked) return <div><h2>资料列表</h2><p>当前对象的访问已受限制。</p></div>;
  return <div>
    <h2>资料列表</h2>
    <p className="hint">选择一份资料（鼠标点击或键盘 Enter/方向键）后可查看详情或运行页面操作；数据由领域服务加载。</p>
    {selected && <PageOps scenes={pageScenes} defaultSceneId={defaultSceneId} runScene={runScene} />}
    <table className="domain-table" ref={listRef}>
      <thead><tr><th>编号</th><th>标题</th><th>类别 / 来源</th><th>备注（正式数据）</th><th>版本</th><th>操作</th></tr></thead>
      <tbody>{rows.map((row) => <tr key={row.id} tabIndex={0}
        aria-selected={selected?.id === row.id} aria-label={`选择资料 ${row.id} ${row.title}`}
        ref={(el) => { rowRefs.current[row.id] = el; }}
        className={`selectable ${selected?.id === row.id ? "selected" : ""}`}
        onKeyDown={(event) => onRowKeyDown(event, row)}
        onClick={() => setSelected(row)}><td>{row.id}</td><td>{row.title}</td><td>{row.category || "未补充"}{row.source_context && <><br /><small>{row.source_context}</small></>}</td><td>{row.note}</td><td>v{row.version}</td>
        <td><details className="row-menu" onClick={(event) => event.stopPropagation()}>
          <summary>⋯ 操作</summary><button type="button" onClick={() => locateObject?.("review_lab.document", row.id)}>定位资料并继续工作</button>
        </details></td></tr>)}</tbody>
    </table>
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} refreshExternal={refreshExternal} />}
  </div>;
}

// 标签来自领域语义；缺失字段时保留服务端已有回答文本。
List.resultView = (run) => {
  const value = run.result?.value;
  const doc = value?.document;
  const compliance = value?.compliance;
  if (run.scene_id !== "review_lab.read_document" || !doc || doc.masked || !compliance || compliance.masked
      || typeof doc.id !== "string" || typeof doc.title !== "string" || typeof doc.note !== "string"
      || !["string", "number"].includes(typeof doc.version) || typeof compliance.passed !== "boolean"
      || typeof compliance.length !== "number") return null;
  return <div className="result-fields" data-testid="document-result">
    <strong>资料现状</strong>
    <div className="result-summary"><span>资料 {doc.id}</span><span>版本 v{doc.version}</span>
      <span>合规{compliance.passed ? "通过" : "未通过"}</span></div>
    <dl><dt>标题</dt><dd>{doc.title}</dd><dt>正式备注</dt><dd>{doc.note}</dd>
      <dt>备注长度</dt><dd>{compliance.length} 字符</dd></dl>
  </div>;
};
