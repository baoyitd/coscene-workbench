import React, { useEffect, useState } from "react";

// 资料概览页（CF-WO-002 接入练习新增）：不绑定业务对象的页面。
// - 正式数据由领域服务回读；页面直接运行只读场景（概览摘要），无需打开或选择
//   Chat 会话，也不产生 Chat 消息；结果经公共 PageActivity 面板按真实状态展示。
export default function Overview({ api, setPageSnapshot, changeToken, pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, defaultSceneId }) {
  const [documents, setDocuments] = useState([]);
  const [message, setMessage] = useState("");
  useEffect(() => {
    api.get("/api/business/documents").then(setDocuments).catch((error) => setMessage(error.message));
  }, [changeToken]); // eslint-disable-line react-hooks/exhaustive-deps
  // 无对象页面：快照固定为无对象、无草稿
  useEffect(() => { setPageSnapshot({ object: null, draft: {} }); }, [setPageSnapshot]);
  return <div>
    <h2>资料概览</h2>
    <p className="hint">此页面不绑定业务对象；可在页面操作中运行只读汇总（不经过 Chat，不产生会话消息）。</p>
    <table className="domain-table">
      <thead><tr><th>编号</th><th>标题</th><th>类别 / 来源</th><th>备注（正式数据）</th><th>版本</th></tr></thead>
      <tbody>{documents.map((row) => <tr key={row.id}>
        <td>{row.id}</td><td>{row.title}</td><td>{row.category || "未补充"}{row.source_context && <><br /><small>{row.source_context}</small></>}</td><td>{row.note}</td><td>v{row.version}</td></tr>)}</tbody>
    </table>
    <PageOps scenes={pageScenes} defaultSceneId={defaultSceneId} runScene={runScene} />
    {message && <p className="notice error" role="alert">{message}</p>}
    {PageActivity && <PageActivity runs={pageRuns} />}
  </div>;
}

Overview.resultView = (run) => {
  const digest = run.result?.value?.digest;
  if (run.scene_id !== "review_lab.overview_digest" || !digest || digest.masked
      || typeof digest.documents !== "number" || typeof digest.reports !== "number"
      || !Array.isArray(digest.flagged_documents) || digest.flagged_documents.some((id) => typeof id !== "string")
      || (digest.average_score !== null && typeof digest.average_score !== "number")) return null;
  return <div className="result-fields" data-testid="overview-result">
    <strong>资料概览</strong>
    <div className="result-summary"><span>资料 {digest.documents} 份</span><span>报告 {digest.reports} 份</span>
      {digest.average_score !== null && <span>平均评分 {digest.average_score}</span>}</div>
    <p>含不合规词的资料：{digest.flagged_documents.length ? digest.flagged_documents.join("、") : "无"}</p>
  </div>;
};
