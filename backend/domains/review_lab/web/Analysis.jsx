import React, { useEffect, useMemo, useRef, useState } from "react";

// 审阅分析页：另一种业务对象（报告），Chat 位置由清单声明为 bottom，主题色不同。
// 布局与列表/详情页确实不同：上方指标区 + 评分草稿，公共 Chat 在页面下方。
// F06/R4-05：草稿按对象保存且记录真实基础版本；首次输入锚定当前正式版本，
//       正式数据变化后追加输入不会悄悄重绑（须显式"已核对最新数据"）；
//       确认回读/版本变化不覆盖用户输入，明确提示草稿未保存且需核对新版本；
//       切对象不带入前一对象草稿；数据刷新用统一序号，迟到响应不覆盖新状态。
export default function Analysis({ api, setPageSnapshot, runs, decide, changeToken, focusObject, onFocusConsumed, accessBlocked,
                                   pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, defaultSceneId, refreshExternal }) {
  const [reports, setReports] = useState([]);
  const [picked, setPicked] = useState("001");
  const [drafts, setDrafts] = useState({}); // { [reportId]: { score, baseVersion } }
  const [message, setMessage] = useState("");
  const fetchSeq = useRef(0);

  function refresh() {
    const seq = ++fetchSeq.current;
    api.get("/api/domain/query/review_lab.reports?limit=20")
      .then((result) => {
        if (seq !== fetchSeq.current) return; // 更新的读取在途：丢弃迟到响应
        setReports(result.rows.map((row) => ({ ...row, version: String(row.revision) })));
      })
      .catch((error) => { if (seq === fetchSeq.current) setMessage(error.message); });
  }

  useEffect(() => { if (!accessBlocked) refresh(); }, [changeToken, accessBlocked]); // eslint-disable-line react-hooks/exhaustive-deps
  const current = useMemo(() => reports.find((row) => row.id === picked) || reports[0], [reports, picked]);
  // F07/R2-04：跨页候选找回入口——一次性定位；应用后立即消费，
  // 后续数据刷新（如其他对象确认引发的回读）不再抢占用户手动选择的对象
  useEffect(() => {
    if (focusObject?.objectId && reports.some((row) => row.id === focusObject.objectId)) {
      setPicked(focusObject.objectId);
      onFocusConsumed?.();
    }
  }, [focusObject, reports]); // eslint-disable-line react-hooks/exhaustive-deps
  const entry = current ? drafts[current.id] : null;
  const draft = entry ? entry.score : (current ? Number(current.score) : 0);
  // 版本回读：用户草稿基于旧版本时保留并提示核对，不静默覆盖/绑定新版本
  useEffect(() => {
    if (current && entry && entry.baseVersion !== current.version) {
      setMessage(`正式数据已更新到 v${current.version}；你的草稿 ${entry.score}（基于 v${entry.baseVersion}）未保存，请核对后再使用`);
    }
  }, [current?.id, current?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (current) {
      // 快照对象版本始终为当前正式版本；草稿另附真实基础版本（R3-04/R4-05）：
      // 旧草稿发起候选场景时由服务端明确拒绝，只读/试算不受影响
      setPageSnapshot({
        object: { type: "review_lab.report", id: current.id, version: current.version },
        draft: { score: draft },
        draft_base_version: entry ? entry.baseVersion : current.version,
      });
    }
  }, [current, draft, entry, setPageSnapshot]); // eslint-disable-line react-hooks/exhaustive-deps
  function editDraft(event) {
    if (!current) return;
    const existing = drafts[current.id];
    if (existing && existing.baseVersion !== current.version) {
      // R4-05/L02：旧草稿的一次普通输入不能自动视为已核对——保留真实旧基准，
      // 须经显式核对（acknowledgeDraft）后才重新锚定
      setMessage(`草稿基于 v${existing.baseVersion}，当前正式版本 v${current.version}；`
                 + "追加输入不会自动视为已核对，请点击「已核对最新数据」后再发起候选");
      setDrafts({ ...drafts, [current.id]: { ...existing, score: Number(event.target.value) } });
      return;
    }
    const base = existing ? existing.baseVersion : current.version;
    setDrafts({ ...drafts, [current.id]: { score: Number(event.target.value), baseVersion: base } });
  }
  function acknowledgeDraft() {
    if (!current) return;
    setDrafts((previous) => {
      const existing = previous[current.id];
      if (!existing) return previous;
      return { ...previous, [current.id]: { ...existing, baseVersion: current.version } };
    });
    setMessage(`已核对：最新正式评分为 v${current.version}（${current.score} 分）；草稿已重新锚定到当前版本`);
  }
  const stale = entry && current && entry.baseVersion !== current.version;
  if (accessBlocked) return <div><h2>审阅分析</h2><p>当前对象的访问已受限制。</p></div>;
  if (!current) return <div><h2>审阅分析</h2>{message && <p className="notice">{message}</p>}</div>;
  return <div>
    <h2>审阅分析</h2>
    <p className="hint">通过底座声明式数据辅助读取（分页/筛选入口由领域声明），展示布局与列表页不同。</p>
    <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
      {reports.map((row) => <button key={row.id} type="button" className={row.id === picked ? "save" : "secondary"}
        data-testid={`report-${row.id}`} onClick={() => { setPicked(row.id); setMessage(""); }}>{row.id} · 分数 {row.score}（v{row.version}）</button>)}
    </div>
    <div className="draft-panel"><label className="field">建议评分草稿<span className="draft-tag">未保存，不写入正式数据</span>
      <input aria-label="评分草稿" data-testid="score-draft" type="number" min="0" max="100" value={draft}
        onChange={editDraft} /></label></div>
    {stale && <p className="notice" role="status" data-testid="draft-stale-hint">
      草稿基于 v{entry.baseVersion}，当前正式版本 v{current.version}，请核对</p>}
    {stale && <button className="secondary" type="button" data-testid="acknowledge-stale"
      onClick={acknowledgeDraft}>已核对最新数据，重新锚定草稿</button>}
    <PageOps scenes={pageScenes} defaultSceneId={defaultSceneId} runScene={runScene} />
    {message && <p className="notice error" role="alert" data-testid="page-notice">{message}</p>}
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} refreshExternal={refreshExternal} />}
  </div>;
}

Analysis.candidateField = (key) => key === "score" ? { label: "评分", format: (value) => `${value} 分` } : null;
