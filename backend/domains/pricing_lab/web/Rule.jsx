import React, { useEffect, useMemo, useRef, useState } from "react";

// 规则编辑页（CF-WO-007）：选中本人一条折扣上限规则，草稿经候选场景形成修改
// 候选，须人工确认后才由领域规则经受限写辅助写入；确认前正式数据不变，
// 确认后从领域服务回读。与报价编辑页同样使用 bottom Chat 位置的一致机制。
export default function Rule({ api, setPageSnapshot, runs, decide, changeToken, accessBlocked,
                               pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, defaultSceneId }) {
  const [rows, setRows] = useState([]);
  const [picked, setPicked] = useState(null);
  const [draft, setDraft] = useState(null);   // { ceiling, baseVersion }
  const [message, setMessage] = useState("");
  const seq = useRef(0);

  function refresh() {
    const token = ++seq.current;
    api.get("/api/business/rules")
      .then((result) => {
        if (token !== seq.current) return;
        setRows(result);
        setPicked((current) => {
          if (current && result.some((row) => row.id === current)) return current;
          return result.length ? result[0].id : null;
        });
      })
      .catch((error) => { if (token === seq.current) setMessage(error.message); });
  }
  useEffect(() => { if (!accessBlocked) refresh(); }, [changeToken, accessBlocked]); // eslint-disable-line react-hooks/exhaustive-deps

  const current = useMemo(() => rows.find((row) => row.id === picked), [rows, picked]);
  const ceiling = draft ? draft.ceiling : (current ? current.ceiling : 0);

  useEffect(() => {
    if (current) {
      setPageSnapshot({
        object: { type: "pricing_lab.discount_rule", id: current.id, version: current.version },
        draft: { ceiling: Number(ceiling) },
        draft_base_version: draft ? draft.baseVersion : current.version,
      });
    } else {
      setPageSnapshot(null);
    }
  }, [current, ceiling, draft, setPageSnapshot]); // eslint-disable-line react-hooks/exhaustive-deps

  function editCeiling(event) {
    if (!current) return;
    setDraft({ ceiling: Number(event.target.value),
               baseVersion: draft ? draft.baseVersion : current.version });
  }

  if (accessBlocked) return <div><h2>规则编辑</h2><p>当前对象的访问已受限制。</p></div>;
  return <div>
    <h2>规则编辑</h2>
    <p className="hint">上限修改是 AI 候选场景（人工确认后写入）；也可在列表页普通直存——
      两者共用同一领域校验与版本前提。</p>
    { !current && <p data-testid="rule-empty">还没有本人创建的规则，请先到「折扣上限规则」页新增。</p> }
    { current && <>
      <p className="hint" data-testid="formal-rule">正式数据：{current.channel} 上限 {current.ceiling}% · v{current.version}</p>
      <label>选择规则<select aria-label="选择规则" data-testid="rule-select" value={picked}
        onChange={(event) => { setPicked(event.target.value); setDraft(null); }}>
        {rows.map((row) => <option key={row.id} value={row.id}>{row.channel}（v{row.version}）</option>)}
      </select></label>
      <label className="field">上限草稿（%）<span className="draft-tag">未保存</span>
        <input aria-label="上限草稿" data-testid="ceiling-draft" type="number" min="1" max="50"
          value={ceiling} onChange={editCeiling} /></label>
      <PageOps scenes={pageScenes} defaultSceneId={defaultSceneId} runScene={runScene} />
    </>}
    {message && <p className="notice" role="status" data-testid="rule-notice">{message}</p>}
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} />}
  </div>;
}

Rule.candidateField = (key) => key === "ceiling" ? { label: "折扣上限", format: (value) => `${value}%` } : null;
