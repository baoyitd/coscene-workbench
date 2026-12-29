import React, { useEffect, useMemo, useRef, useState } from "react";
import "./flagship.css";

// 报价编辑页：不同业务对象与规则；折扣保存声明为 confirm（页面直存入口被拒绝），
// 复核标记声明为 direct。Chat 位置为 bottom（与 review 列表/详情不同）。
// F06/R4-05：草稿按报价对象保存（切换不带入前一对象草稿，切回可恢复）；
//      首次输入锚定当前正式版本，旧草稿追加输入不悄悄重绑（须显式核对）；
//      普通直存成功后用服务端回执更新当前对象与版本，后续 Chat 使用新版本；
//      数据读取/直存回执用统一序号，迟到响应不覆盖新状态。
export default function Quote({ api, setPageSnapshot, runs, decide, changeToken, focusObject, onFocusConsumed, settledTarget, rejectedTarget, accessBlocked,
                               pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, defaultSceneId, refreshExternal }) {
  const [rows, setRows] = useState([]);
  const [picked, setPicked] = useState("Q101");
  const [drafts, setDrafts] = useState({}); // { [quoteId]: { discount, baseVersion } }
  const [message, setMessage] = useState("");
  const [highlighted, setHighlighted] = useState(false);
  const opSeq = useRef(0);   // 读取/直存统一序号：只有最新一次响应可应用

  function refresh() {
    const seq = ++opSeq.current;
    api.get("/api/business/quotes")
      .then((result) => { if (seq === opSeq.current) setRows(result); })
      .catch((error) => { if (seq === opSeq.current) setMessage(error.message); });
  }

  useEffect(() => { if (!accessBlocked) refresh(); }, [changeToken, accessBlocked]); // eslint-disable-line react-hooks/exhaustive-deps
  const current = useMemo(() => rows.find((row) => row.id === picked), [rows, picked]);
  const settled = current && settledTarget?.type === "pricing_lab.quote"
    && settledTarget.id === current.id && settledTarget.savedVersion === current.version;
  // F07/R2-04：跨页候选找回入口——一次性定位，应用后消费，不再抢占手动选择
  useEffect(() => {
    if (focusObject?.objectId && rows.some((row) => row.id === focusObject.objectId)) {
      setPicked(focusObject.objectId);
      setHighlighted(true);
      window.setTimeout(() => setHighlighted(false), 1800);
      onFocusConsumed?.();
    }
  }, [focusObject, rows]); // eslint-disable-line react-hooks/exhaustive-deps
  const entry = current ? drafts[current.id] : null;
  const discount = entry ? entry.discount : (current ? current.discount : 0);
  // 版本回读：草稿基于旧版本时保留并提示核对，不静默覆盖
  useEffect(() => {
    if (current && entry && entry.baseVersion !== current.version) {
      setMessage(`正式数据已更新到 v${current.version}；你的草稿 ${entry.discount}%（基于 v${entry.baseVersion}）未保存，请核对后再使用`);
    }
  }, [current?.id, current?.version]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (current) {
      // 快照对象版本始终为当前正式版本；草稿另附真实基础版本（R3-04/R4-05）：
      // 旧草稿发起候选场景时由服务端明确拒绝，只读/试算不受影响
      setPageSnapshot({
        object: { type: "pricing_lab.quote", id: current.id, version: current.version },
        draft: { discount },
        draft_base_version: entry ? entry.baseVersion : current.version,
      });
    }
  }, [current, discount, entry, setPageSnapshot]); // eslint-disable-line react-hooks/exhaustive-deps
  function editDiscount(event) {
    if (!current) return;
    const existing = drafts[current.id];
    if (existing && existing.baseVersion !== current.version) {
      // R4-05/L02：旧草稿的一次普通输入不能自动视为已核对——保留真实旧基准
      setMessage(`草稿基于 v${existing.baseVersion}，当前正式版本 v${current.version}；`
                 + "追加输入不会自动视为已核对，请点击「已核对最新数据」后再发起候选");
      setDrafts({ ...drafts, [current.id]: { ...existing, discount: Number(event.target.value) } });
      return;
    }
    const base = existing ? existing.baseVersion : current.version;
    setDrafts({ ...drafts, [current.id]: { discount: Number(event.target.value), baseVersion: base } });
  }
  function acknowledgeDiscount() {
    if (!current) return;
    const existing = drafts[current.id];
    if (!existing) return;
    setDrafts({ ...drafts, [current.id]: { ...existing, baseVersion: current.version } });
    setMessage(`已核对：最新正式折扣为 v${current.version}（${current.discount}%）；草稿已重新锚定到当前版本`);
  }
  function switchQuote(event) {
    const next = event.target.value;
    // 前一对象的未保存草稿留在 drafts 中，切回时可恢复；不悄悄丢弃
    setPicked(next);
    setMessage(drafts[next]
      ? `已切换到 ${next}：显示你此前对该报价的未保存草稿（基于 v${drafts[next].baseVersion}）`
      : `已切换到 ${next}：草稿从该报价正式数据读取`);
  }
  const stale = entry && current && entry.baseVersion !== current.version;
  async function markReviewed() {
    const seq = ++opSeq.current;
    try {
      const saved = await api.post("/api/domain/operations/pricing_lab.mark_reviewed", { id: current.id, version: current.version });
      if (seq !== opSeq.current) {
        // 更新的读取在途：由随后回读统一收敛，不应用旧响应
        refresh();
        return;
      }
      // F06：直存成功即更新当前对象与版本；后续 Chat 请求使用新版本
      setRows((previous) => previous.map((row) => (row.id === saved.id ? saved : row)));
      setMessage(`复核标记已直接保存（领域规则：仅草稿可标记；当前 v${saved.version}）`);
    } catch (error) { setMessage(error.message); }
  }
  if (accessBlocked) return <div><h2>报价编辑</h2><p>当前对象的访问已受限制。</p></div>;
  if (!current) return <div><h2>报价编辑</h2>{message && <p className="notice">{message}</p>}</div>;
  return <div className={highlighted ? "object-highlight" : ""}>
    <div className="price-hero"><div><h2>报价编辑 · {current.channel}</h2><p>先核对正式报价，再提出建议；推送调价单需另行确认。</p></div><span className="fact-tag">{current.id} · v{current.version}</span></div>
    {(current.product_name || current.price_context) && <p className="hint">{current.product_name}{current.price_context && ` · ${current.price_context}`}</p>}
    <p className="hint" data-testid="formal-quote">正式数据：折扣 {current.discount}% · 折后 {current.final_price} 分 · v{current.version}
      {settled && <span className="fact-tag">已确认回读 · v{current.version}</span>}</p>
    <div className="price-kpis"><div className="price-kpi"><small>正式折扣</small><strong>{current.discount}<small>%</small></strong></div>
      <div className="price-kpi"><small>折后价</small><strong>{current.final_price}<small>分</small></strong></div>
      <div className="price-kpi"><small>成本</small><strong>{current.cost}<small>分</small></strong></div></div>
    {(settled
      || (rejectedTarget?.id === current.id && rejectedTarget?.type === "pricing_lab.quote")) &&
      <div className="task-thread" aria-label="协作进度"><span>① 工作请求</span><span>② 已形成候选</span>
        <span>{settled ? "③ 已确认" : "③ 未采用"}</span><span>{settled ? `④ 回读 v${current.version}` : "④ 本次未写入"}</span></div>}
    <label>选择报价<select aria-label="选择报价" data-testid="quote-select" value={picked} onChange={switchQuote}>
      {rows.map((row) => <option key={row.id} value={row.id}>{row.id} {row.channel}{row.product_name ? ` · ${row.product_name}` : ""}</option>)}</select></label>
    <div className="draft-panel"><label className="field">折扣草稿（%）<span className="draft-tag">未保存，不写入正式数据</span>
      <input aria-label="折扣草稿" data-testid="discount-draft" type="number" min="1" max="50" value={discount}
        onChange={editDiscount} /></label></div>
    {stale && <p className="notice" role="status" data-testid="draft-stale-hint">
      草稿基于 v{entry.baseVersion}，当前正式版本 v{current.version}，请核对</p>}
    {stale && <button className="secondary" type="button" data-testid="acknowledge-stale"
      onClick={acknowledgeDiscount}>已核对最新数据，重新锚定草稿</button>}
    <PageOps scenes={pageScenes} defaultSceneId={defaultSceneId} runScene={runScene}
      directOps={[{ id: "mark-reviewed", label: "标记已复核", onClick: markReviewed }]} />
    {message && <p className="notice" role="status" data-testid="page-notice">{message}</p>}
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} refreshExternal={refreshExternal} />}
  </div>;
}

// 仅负责领域字段的展示，不参与计算或修改候选。
Quote.candidateField = (key) => key === "discount"
  ? { label: "折扣", format: (value) => `${value}%` } : null;

// 候选对比所需的当前值由领域读取，不由公共宿主推断字段与接口。
Quote.candidateRead = async (api, target) => {
  if (target?.type === "pricing_lab.quote") return (await api.get("/api/business/quotes")).find((row) => row.id === target.id) || null;
  if (target?.type === "pricing_lab.discount_rule") return (await api.get("/api/business/rules")).find((row) => row.id === target.id) || null;
  return null;
};
Quote.candidateReadTypes = ["pricing_lab.quote", "pricing_lab.discount_rule"];

// 只显示领域实际完成、且折扣与冻结候选一致的试算，不在前端重算。
// 修订步骤不写回原运行遥测；持久化的 display 已包含领域说明，无法匹配时
// 这里不伪造或沿用旧试算。
Quote.candidateImpact = (run) => {
  if (run.action?.operation !== "pricing_lab.save_discount"
      || !Number.isInteger(run.action?.payload?.discount) || !Array.isArray(run.steps)) return null;
  const trial = [...run.steps].reverse().find((step) => step.tool === "pricing_lab.check_margin"
    && step.status === "succeeded" && !step.output?.masked
    && step.input?.id === run.action.target?.id
    && step.input?.discount === run.action.payload.discount
    && Array.isArray(step.sources)
    && step.sources.some((source) => source.type === run.action.target?.type && source.id === run.action.target?.id)
    && step.output?.discount === run.action.payload.discount
    && Number.isFinite(step.output?.final_price) && Number.isFinite(step.output?.margin));
  if (!trial || (run.action?.amended_from && !run.previewingAmendment)) return null;
  return <p className="candidate-impact">按候选折扣试算：折后价 {trial.output.final_price} 分，
    折后毛利 {trial.output.margin} 分；本次候选尚未写入正式数据。</p>;
};

Quote.resultView = (run) => {
  const value = run.result?.value;
  if (!value || value.masked) return null;
  if (run.scene_id === "pricing_lab.check_quote") {
    if ([value.discount, value.final_price, value.margin].some((item) => typeof item !== "number")) return null;
    return <div className="result-fields" data-testid="quote-check-result"><strong>当前报价检查</strong>
      <div className="result-summary"><span>折扣 {value.discount}%</span></div>
      <dl><dt>折后价</dt><dd>{value.final_price} 分</dd><dt>折后毛利</dt><dd>{value.margin} 分</dd></dl>
    </div>;
  }
  if (run.scene_id === "pricing_lab.nl_trial_discount") {
    if (!["passed", "failed"].includes(value.trial)
        || (value.trial === "passed" && [value.discount, value.final_price, value.margin].some((item) => typeof item !== "number"))
        || (value.trial === "failed" && typeof value.reason !== "string")) return null;
    return <div className="result-fields" data-testid="discount-trial-result"><strong>折扣草稿试算</strong>
      <div className="result-summary"><span>{value.trial === "passed" ? "毛利试算通过" : "毛利试算未通过"}</span><span>草稿未保存</span></div>
      {value.trial === "passed" ? <dl><dt>折扣</dt><dd>{value.discount}%</dd><dt>折后价</dt><dd>{value.final_price} 分</dd>
        <dt>折后毛利</dt><dd>{value.margin} 分</dd></dl> : <p>原因：{value.reason}</p>}
      <p>正式数据未变化。</p>
    </div>;
  }
  if (run.scene_id === "pricing_lab.nl_explain_quote" && typeof value.answer === "string") {
    const tools = value.tool_results;
    const quote = tools?.["pricing_lab.read_quote"];
    const margin = tools?.["pricing_lab.check_margin"];
    return <div className="result-fields" data-testid="quote-explanation"><strong>报价解释</strong><p>{value.answer}</p>
      {quote && !quote.masked && typeof quote.id === "string" && typeof quote.channel === "string"
        && <details><summary>报价依据</summary><dl><dt>报价</dt><dd>{quote.id}</dd><dt>渠道</dt><dd>{quote.channel}</dd>
          {typeof quote.status_label === "string" && <><dt>状态</dt><dd>{quote.status_label}</dd></>}</dl></details>}
      {margin && !margin.masked && typeof margin.discount === "number"
        && typeof margin.final_price === "number" && typeof margin.margin === "number"
        && <dl><dt>折扣</dt><dd>{margin.discount}%</dd><dt>折后价</dt><dd>{margin.final_price} 分</dd>
          <dt>折后毛利</dt><dd>{margin.margin} 分</dd></dl>}
    </div>;
  }
  return null;
};
