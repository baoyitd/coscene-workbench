import React, { useEffect, useRef, useState } from "react";

// 资料详情页（布局/字段/规则均由领域决定）：
// - 正式数据从领域服务回读；备注编辑是"未保存草稿"，随请求声明允许传递。
// - 草稿始终携带真实基础版本：首次输入锚定用户看到的正式版本；正式数据
//   变化后旧草稿保留真实旧基准并标记"基于旧版本"。一次普通输入不能自动
//   证明整份旧内容已针对新事实核对——追加输入不会悄悄重绑（R4-05/L02）；
//   用户显式"已核对最新数据"后才重新锚定，涉及正式写入（普通保存/候选场景）
//   在核对前明确拒绝，不覆盖新事实。
// - 读取/保存共用同一序号：较早的回读不能覆盖较新的保存结果（R4-05/L03）；
//   回读在途或保存在途期间用户继续输入的内容仍是未保存草稿：编辑状态用 ref
//   实时读取，只应用最新一次响应。
export default function Document({ api, setPageSnapshot, runs, decide, changeToken, focusObject, onFocusConsumed, settledTarget, rejectedTarget, pageDrafts, accessBlocked,
                                   pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, defaultSceneId, refreshExternal }) {
  const [doc, setDoc] = useState(null);
  const [note, setNote] = useState("");
  const [dirty, setDirty] = useState(false);
  const [draftBase, setDraftBase] = useState(null); // 草稿的真实基础版本（随快照上报）
  const [message, setMessage] = useState("");
  const [documentId, setDocumentId] = useState("001");
  const [highlighted, setHighlighted] = useState(false);
  const localDrafts = useRef({});
  const savedDrafts = pageDrafts || localDrafts;
  const dirtyRef = useRef(false);
  const noteRef = useRef("");
  const opSeq = useRef(0);   // 读取/保存统一序号：只有最新一次响应可应用

  function applyRead(row) {
    const prior = !dirtyRef.current && savedDrafts.current[row.id];
    setDoc(row);
    if (prior) {
      dirtyRef.current = true; noteRef.current = prior.note;
      setDirty(true); setNote(prior.note); setDraftBase(prior.base);
      setMessage(prior.base !== row.version ? `正式数据已更新到 v${row.version}；你的草稿基于 v${prior.base}，未保存，请核对后再保存` : "");
    } else if (!dirtyRef.current) {
      // 回读返回时用户仍未编辑：输入同步到正式值（不把旧输入静默当作草稿）
      setNote(row.note);
      noteRef.current = row.note;
      setDraftBase(row.version);
    } else if (draftBase !== row.version) {
      setMessage(`正式数据已更新到 v${row.version}；你的草稿基于 v${draftBase}，未保存，请核对后再保存`);
    }
  }

  function refresh() {
    const seq = ++opSeq.current;
    api.get(`/api/business/documents/${encodeURIComponent(documentId)}`)
      .then((row) => { if (seq === opSeq.current) applyRead(row); })
      .catch((error) => { if (seq === opSeq.current) setMessage(error.message); });
  }

  useEffect(() => { if (!accessBlocked) refresh(); }, [changeToken, documentId, accessBlocked]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!focusObject?.objectId) return;
    setHighlighted(true);
    window.setTimeout(() => setHighlighted(false), 1800);
    if (focusObject.objectId !== documentId) {
      if (dirtyRef.current) savedDrafts.current[documentId] = { note: noteRef.current, base: draftBase };
      ++opSeq.current;
      setDoc(null);
      setPageSnapshot(null);
      // 避免把前一个对象草稿误关联到目标对象；回读时原子恢复目标草稿及其基准。
      dirtyRef.current = false;
      noteRef.current = "";
      setDirty(false);
      setNote("");
      setDraftBase(null);
      setDocumentId(focusObject.objectId);
    }
    onFocusConsumed?.();
  }, [focusObject]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!doc) return;
    // 快照对象版本始终为当前正式版本；草稿另附真实基础版本（R3-04/R4-05）：
    // 旧草稿发起候选场景时由服务端明确拒绝（422），不会被包装成
    // 基于最新版本的候选；只读/试算场景不强制
    setPageSnapshot({
      object: { type: "review_lab.document", id: doc.id, version: doc.version },
      draft: { note },
      draft_base_version: draftBase ?? doc.version,
    });
  }, [doc, note, draftBase, setPageSnapshot]);
  const stale = dirty && doc && draftBase !== doc.version;

  function acknowledge() {
    // R4-05/L02：可辨认的主动核对——用户确认已看过最新正式数据后，
    // 才把旧草稿重新锚定到当前版本；随后可正常保存/发起候选
    setDraftBase(doc.version);
    if (dirtyRef.current) savedDrafts.current[doc.id] = { note: noteRef.current, base: doc.version };
    setMessage(`已核对：最新正式备注为 v${doc.version}「${doc.note}」；草稿已重新锚定到当前版本`);
  }

  async function save() {
    if (dirtyRef.current && draftBase !== doc.version) {
      // R4-05/L02：旧草稿未经可辨认核对不得直接保存覆盖新事实
      setMessage(`草稿基于 v${draftBase}，当前正式版本 v${doc.version}；`
                 + "请先核对最新正式数据（点击「已核对最新数据」），确认后再保存");
      return;
    }
    const seq = ++opSeq.current;
    const sentNote = note;
    try {
      const saved = await api.post("/api/domain/operations/review_lab.save_note",
                                   { id: doc.id, version: doc.version, note: sentNote });
      if (seq !== opSeq.current) {
        // 更新的读取在途：保存结果由随后的回读统一收敛，不应用旧响应
        refresh();
        return;
      }
      setDoc(saved);
      if (noteRef.current === sentNote) {
        delete savedDrafts.current[documentId];
        setDirty(false); dirtyRef.current = false; setDraftBase(saved.version);
        setMessage("普通页面保存成功（执行领域规则；未产生 Chat 消息）");
      } else {
        // 保存在途期间用户又输入了内容——正式数据已更新，
        // 新输入仍是未保存草稿，不被旧保存响应当作已保存
        setMessage(`先前内容已保存为 v${saved.version}；你之后输入的草稿仍未保存，请核对`);
      }
    } catch (error) { setMessage(error.message); }
  }
  if (accessBlocked) return <div><h2>资料详情</h2><p>当前对象的访问已受限制。</p></div>;
  if (!doc) return <div><h2>资料详情</h2>{message && <p className="notice">{message}</p>}</div>;
  return <div className={highlighted ? "object-highlight" : ""}>
    <h2>资料详情 · {doc.title}</h2>
    {(doc.category || doc.source_context) && <p className="hint">{doc.category}{doc.source_context && ` · ${doc.source_context}`}</p>}
    <p className="hint" data-testid="formal-note">正式备注（领域服务回读）：{doc.note} · v{doc.version}
      {settledTarget?.type === "review_lab.document" && settledTarget.id === doc.id && settledTarget.savedVersion === doc.version
        && <span className="fact-tag">已确认回读 · v{doc.version}</span>}</p>
    {((settledTarget?.id === doc.id && settledTarget?.type === "review_lab.document" && settledTarget.savedVersion === doc.version)
      || (rejectedTarget?.id === doc.id && rejectedTarget?.type === "review_lab.document")) &&
      <div className="task-thread" aria-label="协作进度"><span>① 工作请求</span><span>② 已形成候选</span>
        <span>{settledTarget?.savedVersion === doc.version ? "③ 已确认" : "③ 未采用"}</span>
        <span>{settledTarget?.savedVersion === doc.version ? `④ 回读 v${doc.version}` : "④ 本次未写入"}</span></div>}
    <div className="draft-panel"><label className="field">备注草稿<span className="draft-tag">未保存，不写入正式数据</span>
      <input aria-label="备注草稿" data-testid="note-draft" value={note}
        onChange={(event) => {
          const base = dirtyRef.current ? draftBase : doc.version;
          if (!dirtyRef.current) {
            // 首次输入锚定到用户当前看到的正式版本
            setDraftBase(doc.version);
          } else if (draftBase !== doc.version) {
            // R4-05/L02：旧草稿的一次普通输入不能自动视为已核对，
            // 保留真实旧基准，须经显式核对后才重新锚定
            setMessage(`草稿基于 v${draftBase}，当前正式版本 v${doc.version}；`
                       + "追加输入不会自动视为已核对，请点击「已核对最新数据」后再保存或发起候选");
          }
          dirtyRef.current = true; setDirty(true);
          noteRef.current = event.target.value; setNote(event.target.value);
          savedDrafts.current[doc.id] = { note: event.target.value, base };
        }} /></label></div>
    {stale && <p className="notice" role="status" data-testid="draft-stale-hint">
      草稿基于 v{draftBase}，当前正式版本 v{doc.version}，请核对</p>}
    {stale && <button className="secondary" type="button" data-testid="acknowledge-stale"
      onClick={acknowledge}>已核对最新数据，重新锚定草稿</button>}
    <PageOps scenes={pageScenes} defaultSceneId={defaultSceneId} runScene={runScene}
      directOps={[{ id: "direct-save", label: "保存备注", onClick: save }]} />
    {message && <p className="notice" role="status" data-testid="page-notice">{message}</p>}
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} refreshExternal={refreshExternal} />}
  </div>;
}

// 领域页面提供业务名称，公共候选卡只负责按返回值展示。
Document.candidateField = (key) => key === "note" ? { label: "备注" } : null;

// 只通过领域自身已授权的读取接口提供当前正式值；失败时不推断等值。
Document.candidateRead = async (api, target) => {
  if (target?.type === "review_lab.document") return api.get(`/api/business/documents/${encodeURIComponent(target.id)}`);
  if (target?.type === "review_lab.report") return api.get(`/api/business/reports/${encodeURIComponent(target.id)}`);
  return null;
};
Document.candidateReadTypes = ["review_lab.document", "review_lab.report"];

// 首次修订从原始草稿取值；后续按该领域的形成格式只移除本轮添加的前缀，
// 保留用户输入自身的空白和同名前缀。只用于编辑初值，不改冻结候选。
Document.candidateAmendInput = (run, action, field) => {
  if (field !== "note") return undefined;
  if (!action.amended_from) return run.snapshot?.draft?.note;
  const note = action.payload?.note;
  const prefix = "[审阅建议] ";
  return typeof note === "string" && note.startsWith(prefix) ? note.slice(prefix.length) : undefined;
};

Document.resultView = (run) => {
  const value = run.result?.value;
  if (!value || value.masked) return null;
  if (run.scene_id === "review_lab.remote_verify") {
    const result = value.remote_verify;
    if (!result || result.masked || !["accepted", "rejected"].includes(result.verdict)
        || typeof result.length !== "number" || !Array.isArray(result.issues)
        || result.issues.some((issue) => typeof issue !== "string")) return null;
    return <div className="result-fields" data-testid="remote-verify-result">
      <strong>外部术语校验</strong><div className="result-summary">
        <span>{result.verdict === "accepted" ? "通过" : "未通过"}</span><span>{result.length} 字符</span></div>
      {result.issues.length > 0 && <p>问题：{result.issues.join("、")}</p>}
    </div>;
  }
  if (run.scene_id === "review_lab.nl_trial_note") {
    if (!["passed", "failed"].includes(value.trial)
        || (value.trial === "passed" && typeof value.length !== "number")
        || (value.trial === "failed" && typeof value.reason !== "string")) return null;
    return <div className="result-fields" data-testid="note-trial-result">
      <strong>备注草稿试算</strong><div className="result-summary">
        <span>{value.trial === "passed" ? "合规检查通过" : "合规检查未通过"}</span>
        {value.trial === "passed" && <span>{value.length} 字符</span>}<span>草稿未保存</span></div>
      {value.trial === "failed" && <p>原因：{value.reason}</p>}
      <p>正式数据未变化。</p>
    </div>;
  }
  if (run.scene_id === "review_lab.nl_explain" && typeof value.answer === "string") {
    const tools = value.tool_results;
    const document = tools?.["review_lab.read_document"];
    const compliance = tools?.["review_lab.check_compliance"];
    return <div className="result-fields" data-testid="document-explanation"><strong>资料解释</strong><p>{value.answer}</p>
      {document && !document.masked && typeof document.title === "string" && typeof document.note === "string"
        && <details><summary>资料依据</summary><dl><dt>标题</dt><dd>{document.title}</dd>
          <dt>正式备注</dt><dd>{document.note}</dd></dl></details>}
      {compliance && !compliance.masked && typeof compliance.passed === "boolean" && typeof compliance.length === "number"
        && <p>合规检查：{compliance.passed ? "通过" : "未通过"} · {compliance.length} 字符</p>}
    </div>;
  }
  return null;
};
