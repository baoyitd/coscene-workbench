import React, { useEffect, useRef, useState } from "react";

// 折扣上限规则列表页（CF-WO-007 受限写辅助的普通页面示例，无对象页面）：
// 列表/新增/更新/删除全部经领域业务读取 API 与普通直存入口（领域规则、行权限
// 与版本前提在服务端生效），正式数据永远从领域服务回读，不把操作当已保存。
export default function Rules({ api, setPageSnapshot }) {
  const [rows, setRows] = useState([]);
  const [channel, setChannel] = useState("");
  const [ceiling, setCeiling] = useState(20);
  const [edits, setEdits] = useState({});   // { [ruleId]: ceiling 草稿 }
  const [message, setMessage] = useState("");
  const seq = useRef(0);

  useEffect(() => { setPageSnapshot(null); }, [setPageSnapshot]);

  function refresh() {
    const token = ++seq.current;
    api.get("/api/business/rules")
      .then((result) => { if (token === seq.current) setRows(result); })
      .catch((error) => { if (token === seq.current) setMessage(error.message); });
  }
  useEffect(refresh, []); // eslint-disable-line react-hooks/exhaustive-deps

  async function createRule() {
    try {
      await api.post("/api/domain/operations/pricing_lab.create_rule",
                     { channel, ceiling: Number(ceiling) });
      setChannel("");
      setMessage("新规则已直接保存（领域规则：渠道唯一、上限 1–50）");
      refresh();
    } catch (error) {
      setMessage(`新增被拒绝：${error.message}`);
      refresh();
    }
  }
  async function adjust(row) {
    try {
      const saved = await api.post("/api/domain/operations/pricing_lab.adjust_ceiling",
                                   { id: row.id, version: row.version,
                                     ceiling: Number(edits[row.id] ?? row.ceiling) });
      setEdits((prev) => { const next = { ...prev }; delete next[row.id]; return next; });
      setMessage(`规则 ${saved.channel} 上限已直接保存为 ${saved.ceiling}%（v${saved.version}）`);
      refresh();
    } catch (error) {
      setMessage(`调整被拒绝：${error.message}`);
      refresh();
    }
  }
  async function remove(row) {
    try {
      await api.post("/api/domain/operations/pricing_lab.delete_rule",
                     { id: row.id, version: row.version });
      setMessage(`规则 ${row.channel} 已删除`);
      refresh();
    } catch (error) {
      setMessage(`删除被拒绝：${error.message}`);
      refresh();
    }
  }

  return <div>
    <h2>折扣上限规则</h2>
    <p className="hint">每条规则属创建者本人；上限 1–50%，渠道唯一。这里的新增/调整/删除是普通
      页面直存（不经 Chat），AI 修改候选须人工确认。</p>
    <div className="pending-card">
      <strong>新增规则</strong>
      <div style={{ display: "flex", gap: 8, marginTop: 6, flexWrap: "wrap" }}>
        <label>渠道<input aria-label="新规则渠道" data-testid="rule-channel-input"
          value={channel} onChange={(event) => setChannel(event.target.value)}
          placeholder="如：试点渠道" /></label>
        <label>上限（%）<input aria-label="新规则上限" data-testid="rule-ceiling-input"
          type="number" min="1" max="50" value={ceiling}
          onChange={(event) => setCeiling(event.target.value)} /></label>
        <button className="save" type="button" data-testid="rule-create"
          onClick={createRule}>保存新规则</button>
      </div>
    </div>
    <table>
      <thead><tr><th>渠道</th><th>上限</th><th>版本</th><th>操作</th></tr></thead>
      <tbody>
        {rows.map((row) => <tr key={row.id} data-rule-id={row.id}>
          <td data-testid={`rule-channel-${row.id}`}>{row.channel}</td>
          <td><span data-testid={`rule-ceiling-${row.id}`}>{row.ceiling}%</span>
            <input aria-label={`${row.channel} 上限草稿`} data-testid={`rule-draft-${row.id}`}
              type="number" min="1" max="50" value={edits[row.id] ?? row.ceiling}
              onChange={(event) => setEdits({ ...edits, [row.id]: event.target.value })} /></td>
          <td data-testid={`rule-version-${row.id}`}>v{row.version}</td>
          <td>
            <button className="save" type="button" data-testid={`rule-adjust-${row.id}`}
              onClick={() => adjust(row)}>直接保存上限</button>
            {" "}
            <button type="button" className="secondary" data-testid={`rule-delete-${row.id}`}
              onClick={() => remove(row)}>删除</button>
          </td>
        </tr>)}
        {rows.length === 0 && <tr><td colSpan="4" data-testid="rules-empty">还没有规则</td></tr>}
      </tbody>
    </table>
    {message && <p className="notice" role="status" data-testid="rules-notice">{message}</p>}
  </div>;
}
