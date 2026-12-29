import React, { useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { AssistantRuntimeProvider, MessagePrimitive, ThreadPrimitive, useExternalStoreRuntime } from "@assistant-ui/react";
import { Button, ConfigProvider, Tag, theme } from "antd";
import { BUNDLE, PAGES } from "foundation-assembly";
import "./styles.css";

async function request(path, options = {}) {
  const response = await fetch(path, options);
  const value = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(typeof value.detail === "string" ? value.detail
      : value.reason || `请求失败 ${response.status}`);
    error.status = response.status;
    error.nextStep = value.next_step;
    throw error;
  }
  return value;
}
const api = {
  get: (path) => request(path),
  post: (path, data) => request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data ?? {}) }),
};

const statusLabels = {
  accepted: "已受理", running: "处理中", waiting_action: "待确认，尚未保存",
  succeeded: "已完成", completed: "已保存", failed: "失败", rejected: "已不采用",
  stale: "已过期，未保存", interrupted: "已中断",
  committed: "已保存", validation_failed: "校验未通过", pending: "待确认",
  superseded: "已被修订替换",
  continuation_ready: "业务已保存，待继续",
  continuation_running: "业务已保存，后续进行中",
  continuation_failed: "业务已保存，后续未完成",
  continuation_interrupted: "业务已保存，后续中断",
  continuation_unavailable: "业务已保存，后续不可用",
  waiting_external: "远端处理中，未完成",
  needs_review: "待核对",
  external_pending: "已批准，远端处理中",
  external_succeeded: "远端已完成（回执已核验）",
  external_failed: "远端明确失败",
  prepared: "意图已保存，未发送", submitting: "发送中（仅一次）",
};
const callStatusLabels = {
  prepared: "意图已保存，未发送", submitting: "发送中（仅一次）",
  accepted: "远端已受理，等待结果", succeeded: "已完成",
  failed: "远端明确失败", needs_review: "待核对",
};

// 页面导航图标（公共外壳的极简线性图标；不含业务语义，可按页面 id 后缀复用）
const ICONS = {
  list: "M4 6h16M4 12h16M4 18h10",
  document: "M7 3h7l4 4v14H7zM14 3v4h4M10 12h5M10 16h5",
  analysis: "M4 20V10M10 20V4M16 20v-7M21 20H3",
  overview: "M3 12l9-8 9 8M6 10v9h12v-9",
  board: "M4 4h16v12H4zM8 20h8M12 16v4",
  quote: "M7 7h10M7 11h6M5 3h14v18l-3-2-2 2-2-2-2 2-2-2-3 2z",
  rules: "M4 6h16M4 12h16M4 18h16M8 4v4M14 10v4M10 16v4",
  rule: "M12 3l7 4v5c0 5-3 8-7 9-4-1-7-4-7-9V7z",
};
function PageIcon({ page }) {
  const key = page.id.split(".")[1];
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={ICONS[key] || ICONS.document} /></svg>;
}
function BrandMark() {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M4 5h16v11H8l-4 4z" /><path d="M8 9h8M8 12h5" /></svg>;
}
function AssistantMark() {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 3l1.8 4.6L18 9l-4.2 1.4L12 15l-1.8-4.6L6 9l4.2-1.4z" />
    <path d="M18 15l.9 2.1L21 18l-2.1.9L18 21l-.9-2.1L15 18l2.1-.9z" /></svg>;
}

// 显示服务端运行视图已有的结果，不在宿主推导领域规则或补造数据。
function ResultFields({ value }) {
  if (!value || typeof value !== "object" || value.masked) return null;
  const entries = Object.entries(value).filter(([key, item]) =>
    !key.startsWith("_") && item !== null && typeof item !== "object");
  const groups = Object.entries(value).filter(([key, item]) =>
    !key.startsWith("_") && item && typeof item === "object" && !item.masked);
  if (!entries.length && !groups.length) return null;
  const scalar = (item) => typeof item === "boolean" ? (item ? "是" : "否") : String(item);
  return <div className="result-fields">
    {entries.length > 0 && <dl>{entries.map(([key, item]) => <React.Fragment key={key}>
      <dt>{key}</dt><dd>{scalar(item)}</dd></React.Fragment>)}</dl>}
    {groups.map(([key, item]) => <details key={key}><summary>{key}</summary>
      {Array.isArray(item) ? <ul>{item.map((part, index) => <li key={index}>
        {part && typeof part === "object" ? <ResultFields value={part} /> : scalar(part)}</li>)}</ul>
        : <ResultFields value={item} />}</details>)}
  </div>;
}

function RunTimeline({ run }) {
  if (!run) return null;
  const steps = Array.isArray(run.steps) ? run.steps : [];
  return <details className="run-timeline" data-testid="run-timeline">
    <summary>运行记录（{steps.length} 步）</summary>
    {steps.length ? <ol>{steps.map((step, index) => {
      const kind = step.tool ? `工具：${step.tool}` : step.agent ? `角色：${step.agent}`
        : step.route ? "场景选择" : step.assist ? "工作助手" : step.host_tool ? "场景选择"
          : step.external ? `外部服务：${step.external}` : "运行步骤";
      const modelDescription = typeof step.agent_model === "string"
        ? step.agent_model.replace(/\s*@\s*[^，)）]+/g, "") : null;
      return <li key={index}><span>{kind}</span>{step.status && <span>{statusLabels[step.status] || step.status}</span>}
        {step.decision?.kind && <span>决定：{step.decision.kind}</span>}
        {modelDescription && <span>{modelDescription}</span>}</li>;
    })}</ol> : <p className="hint">此运行没有可展示的步骤记录。</p>}
    {run.created_at && <small>受理时间：{new Date(run.created_at).toLocaleString()}</small>}
  </details>;
}

function Messages({ messages, runs, onReference, referencedIds }) {
  const actionByRun = new Map(runs.filter((run) => run.action).map((run) => [run.id, run.action]));
  const metaByRun = new Map(runs.filter((run) => run.snapshot?.history_meta)
    .map((run) => [run.id, run.snapshot.history_meta]));
  const runById = new Map(runs.map((run) => [run.id, run]));
  const messageById = new Map(messages.map((message) => [message.id, message]));
  // 同页面/对象的交错回答需要可见的请求关联——按服务端 run_id 归属给出会话内
  // 可见序号（纯界面关联，不改变已保存消息顺序、服务端归属或 ctx.history）
  const requestByRun = new Map();
  const requestNoByRun = new Map();
  for (const message of messages) {
    if (message.role === "user" && message.run_id && !requestNoByRun.has(message.run_id)) {
      requestNoByRun.set(message.run_id, requestNoByRun.size + 1);
      requestByRun.set(message.run_id, message.content);
    }
  }
  const preview = (text) => {
    const trimmed = (text || "").replace(/\s+/g, " ").trim();
    return trimmed.length > 24 ? `${trimmed.slice(0, 24)}…` : trimmed;
  };
  const visible = messages.map((message) => {
    const action = actionByRun.get(message.run_id);
    if (message.role !== "assistant" || !action) return message;
    if (action.amended_from) return { ...message, content: message.content.replace(
      /（未保存，待确认）/, "（原候选已被修订替换，现行候选见下方）") };
    if (action.status === "pending") return { ...message, content: message.content.replace(/（未保存，待确认）/, `（${statusLabels.pending}，尚未保存）`) };
    return { ...message, content: message.content.replace(/（未保存，待确认）/, `（${statusLabels[action.status] || action.status}）`) };
  });
  const runtime = useExternalStoreRuntime({
    messages: visible,
    convertMessage: (message) => ({ id: message.id, role: message.role, content: message.content, createdAt: new Date(message.seq * 1000) }),
    isRunning: false,
    onNew: async () => {},
  });
  return <AssistantRuntimeProvider runtime={runtime}>
    <ThreadPrimitive.Root>
      <ThreadPrimitive.Viewport>
        <ThreadPrimitive.Messages>{({ message }) => {
          const raw = messages.find((item) => item.id === message.id) || message;
          // 用户与助手消息都逐条标明来源（页面；有对象时含类型/ID）
          const pageLabel = (PAGES.find((item) => item.id === raw.page_id) || {}).label || raw.page_id || "";
          const originText = raw.object_id
            ? `${pageLabel} · 对象 ${raw.object_id}`
            : `${pageLabel} · 无对象`;
          const meta = raw.run_id ? metaByRun.get(raw.run_id) : null;
          const run = raw.role === "assistant" ? runById.get(raw.run_id) : null;
          const requestRun = raw.role === "user" && raw.run_id ? runById.get(raw.run_id) : null;
          // 只按本次服务端实际选入的有权消息显示跨页来源，不预测下一次请求。
          const crossPages = requestRun && !requestRun.derived_masked && !requestRun.action?.masked
            && Array.isArray(requestRun.snapshot?.history_ids)
            && requestRun.snapshot.history_ids.every((id) => messageById.has(id))
            && Number(requestRun.snapshot.history_meta?.selected_messages) === requestRun.snapshot.history_ids.length
            ? [...new Set(requestRun.snapshot.history_ids.map((id) => messageById.get(id))
              .filter((item) => item?.page_id && item.page_id !== raw.page_id
                && !String(item.content || "").includes("【该回答可能包含已按源对象现行授权遮蔽的内容】")
                && (!item.run_id || (runById.has(item.run_id) && !runById.get(item.run_id).derived_masked
                  && !runById.get(item.run_id).action?.masked)))
              .map((item) => PAGES.find((page) => page.id === item.page_id)?.label).filter(Boolean))]
            : [];
          const messageMasked = String(raw.content || "").includes("【该回答可能包含已按源对象现行授权遮蔽的内容】");
          // 领域负责自身结果的业务语言；无法识别的结果只显示已有消息文本。
          // 同一运行可能产生多条助手消息，只在对应结果消息上替换呈现。
          const resultView = run?.status === "succeeded" && !run.derived_masked && !messageMasked && !run.action?.masked
            && run.result?.display && raw.content === `${pageLabel} · ${run.result.display}`
            ? PAGES.find((page) => page.id === run.page_id)?.Component?.resultView?.(run)
            : null;
          const requestText = raw.role === "assistant" && raw.run_id
            ? requestByRun.get(raw.run_id) : null;
          const requestNo = raw.run_id ? requestNoByRun.get(raw.run_id) : null;
          return <MessagePrimitive.Root className={`message ${message.role}`}>
            <small>{message.role === "user" ? "我" : "工作助手"}</small>
            {raw.role === "user" && requestNo != null && <small className="request-no"
              data-testid="msg-request-no">请求 #{requestNo}</small>}
            {requestText != null && <small className="reply-to" data-testid="msg-reply-to">
              回应请求 #{requestNo}：{preview(requestText)}</small>}
            {run?.status === "failed" ? <div className="failure-card" role="status">
              <strong>处理失败</strong>
              <p>原因：{run.snapshot?.error_safe && !run.derived_masked
                ? (run.error || "本次处理失败，请核对输入或联系维护人员。")
                : "处理未完成；请核对输入或联系维护人员。"}</p>
              {!run.action && !run.external_calls?.length && <p>影响：未形成候选，本次未修改正式数据。</p>}
              {run.external_calls?.length > 0 && <p>影响：请查看运行状态，远端效果以调用记录为准。</p>}
              <p>下一步：请根据提示核对后重新发起。</p>
            </div> : resultView || <MessagePrimitive.Parts />}
            {run && !run.derived_masked && !messageMasked && run.snapshot?.tool_sources?.length > 0 && <small>
              数据来源：{run.snapshot.tool_sources.map((source) => `${source.type} ${source.id}`).join("、")}</small>}
            {run && !run.derived_masked && !messageMasked && <RunTimeline run={run} />}
            <small className="origin" data-testid="msg-origin">{originText}</small>
            {crossPages.length > 0 && <small className="history-note" data-testid="cross-page-history">
              本次请求受理时选入了来自{crossPages.join("、")}的会话历史；执行时仍按现行授权复核。
            </small>}
            {onReference && <small><button type="button" className="linklike"
              data-testid="msg-ref" data-message-id={raw.id}
              data-referenced={referencedIds?.has(raw.id) ? "true" : "false"}
              onClick={() => onReference(raw.id)}>{referencedIds?.has(raw.id) ? "已引用" : "引用"}</button></small>}
            {raw.role === "user" && meta && meta.truncated && <small className="history-note" data-testid="history-truncated">
              {meta.budget?.unit === "approx_token"
                ? `本次请求历史：选入最近 ${meta.selected_messages} 条有权消息（约 ${meta.selected_tokens} token，模型容量预算 ${meta.budget.capacity} 减输出预留 ${meta.budget.output_reserve} 减固定内容约 ${meta.budget.fixed_tokens}，近似计数非供应商精确值）；已截断更早的有权消息 ${meta.omitted_allowed} 条${meta.denied_by_domain ? `；另有 ${meta.denied_by_domain} 条被领域规则遮蔽` : ""}`
                : `本次请求历史：选入最近 ${meta.selected_messages} 条有权消息（简化预算 ≤${meta.budget.max_messages} 条且 ≤${meta.budget.max_chars} 字符，非模型 token 容量）；已截断更早的有权消息 ${meta.omitted_allowed} 条${meta.denied_by_domain ? `；另有 ${meta.denied_by_domain} 条被领域规则遮蔽` : ""}`}
            </small>}
          </MessagePrimitive.Root>;
        }}</ThreadPrimitive.Messages>
      </ThreadPrimitive.Viewport>
    </ThreadPrimitive.Root>
  </AssistantRuntimeProvider>;
}

// 领域页面可选提供正式值读取器；没有声明或读取失败时不推断等值。
const CandidateReadContext = React.createContext(0);
function useCurrentCandidate(run, concealed) {
  const refresh = useContext(CandidateReadContext);
  const [current, setCurrent] = useState(null);
  const action = run.action;
  const target = action?.target;
  const reader = PAGES.map((page) => page.Component).find((component) =>
    component?.candidateRead && component.candidateReadTypes?.includes(target?.type));
  const readKey = `${action?.id || ""}|${target?.type || ""}|${target?.id || ""}|${target?.version || ""}|${refresh}`;
  useEffect(() => {
    let active = true, timer, sequence = 0;
    setCurrent(null);
    if (!concealed && action?.status === "pending" && target?.id && reader) {
      const read = () => {
        const requestId = ++sequence;
        Promise.resolve(reader.candidateRead(api, target)).then((value) => {
          if (active && sequence === requestId) setCurrent(value?.id === target.id ? { key: readKey, value } : null);
        }).catch(() => { if (active && sequence === requestId) setCurrent(null); });
      };
      read();
      timer = window.setInterval(read, 1500);
    }
    return () => { active = false; window.clearInterval(timer); };
  }, [reader, target?.type, target?.id, target?.version, action?.id, action?.status, concealed, refresh]);
  const payload = action?.payload;
  const entries = !concealed && payload && !payload.masked && typeof payload === "object" && !Array.isArray(payload)
    ? Object.entries(payload) : [];
  const value = current?.key === readKey && !concealed ? current.value : null;
  const same = value && entries.length > 0 && entries.every(([key, candidate]) =>
    Object.hasOwn(value, key) && candidate !== null && typeof candidate !== "object" &&
    typeof candidate === typeof value[key] && candidate === value[key]);
  const formalVersion = value?.version ?? value?.revision;
  return { current: value, same: Boolean(same && formalVersion != null
    && String(formalVersion) === String(target?.version)) };
}

function PendingCard({ run, decide, visibleMessage, amendSpec, amend, pageDirect = false }) {
  const action = run.action;
  const [detail, setDetail] = useState(null);
  const [detailError, setDetailError] = useState("");
  const detailSeq = useRef(0);
  const [editing, setEditing] = useState(false);
  const [rejectionOpen, setRejectionOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [revisionValue, setRevisionValue] = useState("");
  const [revisionPreview, setRevisionPreview] = useState(null);
  const [revisionError, setRevisionError] = useState("");
  const [revisionBusy, setRevisionBusy] = useState(false);
  const [chain, setChain] = useState(null);
  const previewSeq = useRef(0);
  const chainSeq = useRef(0);
  const label = statusLabels[action.status] || action.status;
  const concealed = action.masked || run.derived_masked || (visibleMessage && visibleMessage.content.includes("【该回答可能包含已按源对象现行授权遮蔽的内容】"));
  const domainPage = PAGES.find((page) => page.id === run.page_id)?.Component;
  const presentField = domainPage?.candidateField;
  const comparison = useCurrentCandidate(run, concealed);
  useEffect(() => {
    detailSeq.current += 1; chainSeq.current += 1; previewSeq.current += 1; setDetail(null); setDetailError("");
    setEditing(false); setRejectionOpen(false); setReason(""); setChain(null);
    return () => { detailSeq.current += 1; chainSeq.current += 1; previewSeq.current += 1; };
  }, [action.id, action.status, action.masked, run.derived_masked, concealed]);
  const requestPreview = async (value) => {
    const seq = ++previewSeq.current;
    setRevisionValue(value); setRevisionPreview(null); setRevisionError("");
    if (!amendSpec) return;
    if (amendSpec.kind === "integer" && value.trim() === "") {
      setRevisionError("请输入修订值"); return;
    }
    const parsed = amendSpec.kind === "integer" ? Number(value) : value;
    try {
      const response = await api.post(`/api/actions/${action.id}/amend/preview`,
        { parameters: { [amendSpec.field]: parsed } });
      if (seq === previewSeq.current) setRevisionPreview(response);
    } catch (error) {
      if (seq === previewSeq.current) setRevisionError([error.message, error.nextStep].filter(Boolean).join("；"));
    }
  };
  return <div className="pending-card candidate-v2" data-testid="pending-card" data-status={action.status}>
    <strong>{action.status === "pending" ? "待确认候选" : `候选 · ${label}`}</strong>
    <div>{concealed ? "【该候选内容已按来源对象现行授权遮蔽】" : action.display}</div>
    {!concealed && <div className="candidate-section" data-testid="candidate-diff-section"><b>差异预览</b>
    {run.facts && action.payload && <div className="candidate-diff"><small>受理时正式值 → 候选值</small>
      {Object.entries(action.payload).filter(([key, value]) =>
        Object.hasOwn(run.facts, key) && value !== null && typeof value !== "object"
        && run.facts[key] !== null && typeof run.facts[key] !== "object").map(([key, value]) =>
        <div key={key}><span>{presentField?.(key)?.label || key}</span>{" "}
          <del>{presentField?.(key)?.format?.(run.facts[key]) ?? String(run.facts[key])}</del> →{" "}
          <strong>{presentField?.(key)?.format?.(value) ?? String(value)}</strong></div>)}
    </div>}{!run.facts && <p>未提供可比较的受理事实，请查看候选说明。</p>}</div>}
    {!concealed && <div className="candidate-section" data-testid="candidate-impact-section"><b>影响说明</b>
      {action.status === "pending" && domainPage?.candidateImpact?.(run) || <p>实际效果以领域规则和确认结果为准。</p>}</div>}
    {!concealed && <div className="candidate-section" data-testid="candidate-basis-section"><b>依据</b>
      <p>受理时对象 v{action.target?.version}；{(run.steps || []).filter((step) => step.tool && step.status === "succeeded")
        .map((step) => step.tool).join("、") || "领域场景执行结果"}。</p></div>}
    {!concealed && action.status === "pending" && comparison.same && <div className="candidate-equal" role="status" data-testid="candidate-equal">
      候选值与当前正式值就这些字段相等（展示时回读比较）；确认仍会执行该操作的完整语义，可能包括版本递增、审计留痕及已配置的外部同步；如无需变更可直接不采用。
      <button type="button" data-testid="candidate-equal-reject" disabled={revisionBusy} onClick={() => {
        previewSeq.current += 1; setEditing(false); setRejectionOpen(true);
      }}>不采用此候选</button>
    </div>}
    <div className="status">目标 {action.target?.id} · 版本 {action.target?.version} · 状态：{label}</div>
    {action.status === "pending" && <div className="ops" data-testid="candidate-actions-section">
      <button className="confirm" type="button" data-testid={pageDirect ? "activity-confirm" : undefined} disabled={editing || rejectionOpen || revisionBusy}
        onClick={() => decide(action, "confirm")}>确认保存</button>
      {!concealed && amendSpec && <button type="button" disabled={revisionBusy} onClick={() => {
        const input = domainPage?.candidateAmendInput?.(run, action, amendSpec.field)
          ?? action.payload?.[amendSpec.field] ?? "";
        setRejectionOpen(false); setEditing(true); requestPreview(String(input));
      }}>修改建议</button>}
      <button type="button" data-testid={pageDirect ? "activity-reject" : undefined} disabled={revisionBusy} onClick={() => {
        if (concealed) { decide(action, "reject"); return; }
        previewSeq.current += 1; setEditing(false); setRejectionOpen((open) => !open);
      }}>不采用</button>
    </div>}
    {action.status === "pending" && rejectionOpen && !concealed && <div className="decision-form">
      <label>不采用原因（可跳过）<textarea aria-label="不采用原因" maxLength={500}
        value={reason} onChange={(event) => setReason(event.target.value)} /></label>
      <button type="button" onClick={() => decide(action, "reject", reason || undefined)}>确认不采用</button>
      <button type="button" onClick={() => { setReason(""); setRejectionOpen(false); }}>取消</button>
    </div>}
    {action.status === "pending" && editing && !concealed && amendSpec && <div className="amend-editor">
      <strong>就地修订 · 领域规则重新校验</strong>
      <label>{amendSpec.label}
        {amendSpec.kind === "integer" ? <span className="amend-stepper">
          <button type="button" aria-label="减少修订值" disabled={revisionBusy || Number(revisionValue) <= amendSpec.minimum}
            onClick={() => requestPreview(String(Number(revisionValue) - amendSpec.step))}>−</button>
          <input aria-label="修订值" type="number" disabled={revisionBusy} min={amendSpec.minimum} max={amendSpec.maximum} step={amendSpec.step}
            value={revisionValue} onChange={(event) => requestPreview(event.target.value)} />
          <button type="button" aria-label="增加修订值" disabled={revisionBusy || Number(revisionValue) >= amendSpec.maximum}
            onClick={() => requestPreview(String(Number(revisionValue) + amendSpec.step))}>＋</button>
        </span> : <textarea aria-label="修订值" disabled={revisionBusy} maxLength={amendSpec.max_length} value={revisionValue}
          onChange={(event) => requestPreview(event.target.value)} />}
      </label>
      {revisionError && <p role="alert">{revisionError}</p>}
      {revisionPreview && <div data-testid="amend-preview">
        <p>{revisionPreview.candidate.display}</p>
        {domainPage?.candidateImpact?.({ ...run, previewingAmendment: true, action: { ...action, ...revisionPreview.candidate },
          steps: revisionPreview.steps })}
      </div>}
      <div className="amend-actions"><button className="primary" type="button" disabled={!revisionPreview || revisionBusy} onClick={async () => {
        setRevisionBusy(true);
        try { await amend(action, { [amendSpec.field]: amendSpec.kind === "integer" ? Number(revisionValue) : revisionValue }); }
        catch (error) { setRevisionError([error.message, error.nextStep].filter(Boolean).join("；")); }
        finally { setRevisionBusy(false); }
      }}>应用修订</button>
      <button type="button" disabled={revisionBusy} onClick={() => { previewSeq.current += 1; setEditing(false); }}>取消</button></div>
    </div>}
    {!concealed && action.amended_from && <details onToggle={async (event) => {
      const seq = ++chainSeq.current;
      if (!event.currentTarget.open) { setChain(null); return; }
      try { const value = await request(`/api/actions/${action.id}/history`); if (seq === chainSeq.current) setChain(value.actions); }
      catch { if (seq === chainSeq.current) setDetailError("修订链当前不可用"); }
    }}><summary>修订链</summary>
      {detailError && <p>{detailError}</p>}
      {chain?.map((item, index) => <div key={item.id} className={item.status === "superseded" ? "superseded-card" : ""}>
        第 {index + 1} 版 · {statusLabels[item.status] || item.status} · {item.display}
        {item.decided_by && <> · 决定人 {item.decided_by}</>}
        {item.decided_at && <> · 决定时间 {new Date(item.decided_at).toLocaleString()}</>}
      </div>)}
    </details>}
    {!concealed && action.receipt?.result && <div className="status">领域回执：{JSON.stringify(action.receipt.result)}</div>}
    {action.status === "rejected" && <div className="status">本候选未被采用；本次决定未写入业务数据（其他操作可能已更新对象）。</div>}
    {action.status === "rejected" && !concealed && <>
      {action.receipt?.reason != null && <p>不采用原因：{action.receipt.reason}</p>}
      {action.decided_by && <p>决定人：{action.decided_by}</p>}
      {action.decided_at && <p>决定时间：{new Date(action.decided_at).toLocaleString()}</p>}
      <details onToggle={async (event) => {
      const seq = ++detailSeq.current;
      if (!event.currentTarget.open) { setDetail(null); setDetailError(""); return; }
      try { const result = await request(`/api/actions/${action.id}`); if (seq === detailSeq.current) setDetail(result); }
      catch { if (seq === detailSeq.current) setDetailError("动作详情当前不可用，请稍后重试。"); }
    }}><summary>动作详情</summary>
      {detailError && <p>{detailError}</p>}
      {detail && <><p>决定：{detail.decision === "reject" ? "不采用" : "已处理"}</p>
        {detail.decided_by && <p>决定人：{detail.decided_by}</p>}
        {detail.decided_at && <p>决定时间：{new Date(detail.decided_at).toLocaleString()}</p>}
        {detail.receipt?.reason != null && <p>不采用原因：{detail.receipt.reason}</p>}
        <p>{detail.display}</p>{!detail.masked && <ResultFields value={detail.payload} />}</>}
    </details></>}
    {action.status === "committed" && <div className="status">已写入正式数据；结果以领域回执为准。
      {!concealed && action.decided_by && <> 决定人：{action.decided_by}</>}
      {!concealed && action.decided_at && <> · 决定时间：{new Date(action.decided_at).toLocaleString()}</>}
    </div>}
    {action.status === "external_pending" && <div className="status">已批准，远端效果待核对。</div>}
    {["external_succeeded", "external_failed", "needs_review"].includes(action.status)
      && <div className="status">{label}；不等同本地业务已保存。</div>}
    {action.status !== "pending" && !concealed && <RunTimeline run={run} />}
  </div>;
}

// 跨页迟到的待确认候选：显示来源页面/对象，提供找回入口与直接处理按钮
function RecoveryCard({ run, decide, onLocate, visibleMessage }) {
  const action = run.action;
  const originPage = PAGES.find((page) => page.id === run.page_id);
  const concealed = action.masked || run.derived_masked || (visibleMessage && visibleMessage.content.includes("【该回答可能包含已按源对象现行授权遮蔽的内容】"));
  const comparison = useCurrentCandidate(run, concealed);
  return <div className="pending-card crosspage" data-testid="crosspage-card">
    <strong>其他页面/对象的待确认候选</strong>
    <div>{concealed ? "【该候选内容已按来源对象现行授权遮蔽】" : action.display}</div>
    {!concealed && <><div className="candidate-section" data-testid="candidate-diff-section"><b>差异预览</b>
      <p>受理时正式值 → 候选值：{Object.entries(action.payload || {}).filter(([key, value]) => run.facts && Object.hasOwn(run.facts, key)
        && value !== null && typeof value !== "object").map(([key, value]) => `${key}: ${run.facts[key]} → ${value}`).join("；") || "请查看来源页面中的候选详情。"}</p></div>
      <div className="candidate-section" data-testid="candidate-impact-section"><b>影响说明</b><p>实际效果以领域规则和确认结果为准。</p></div>
      <div className="candidate-section" data-testid="candidate-basis-section"><b>依据</b><p>受理时对象 v{action.target?.version}，来源页面运行记录。</p></div>
      {comparison.same && <div className="candidate-equal" role="status">候选值与当前正式值就这些字段相等（展示时回读比较）；确认仍会执行该操作的完整语义，可能包括版本递增、审计留痕及已配置的外部同步；如无需变更可直接不采用。
        <button type="button" onClick={() => decide(action, "reject")}>不采用此候选</button></div>}</>}
    <div className="status">来源：{originPage?.label || run.page_id} · 对象 {action.target?.id} · 版本 {action.target?.version}</div>
    <div className="ops">
      <button className="confirm" type="button" data-testid="crosspage-confirm" onClick={() => decide(action, "confirm")}>确认保存</button>
      <button type="button" data-testid="crosspage-reject" onClick={() => decide(action, "reject")}>不采用</button>
      {onLocate && !concealed && <button type="button" className="secondary" data-testid="crosspage-locate" onClick={() => onLocate(run)}>回到原页面/对象</button>}
    </div>
  </div>;
}

// 页面直接运行与找回的公共面板（领域页面经 props 复用，不各自实现）。
// CF-WO-011 R1（F03）：会话运行的候选在共享工作助手中处理，本面板只保留
// 只读状态（不形成互相竞争的确认操作）；页面直接运行（无会话）保留完整
// 操作。运行记录折叠，减少历史卡片堆叠。
const ATTENTION_STATUSES = new Set([
  "accepted", "running", "waiting_action", "continuation_ready",
  "continuation_running", "waiting_external", "needs_review", "interrupted",
  "continuation_failed", "continuation_interrupted", "continuation_unavailable",
]);
function PageActivity({ runs, decide, amend, amendSpecFor, refreshExternal, sceneLabel, chatActionIds, maskedRunIds }) {
  if (!runs || !runs.length) return null;
  const label = (id) => (sceneLabel ? sceneLabel(id) : id);
  const card = (run) => {
    // CF-WO-011 R1（F03）：候选已在当前对话视图（候选卡/跨页找回卡）提供时，
    // 本面板不再重复确认按钮（指向工作助手）；其他会话的候选仍可在原页面处理
    const readonly = Boolean(run.conversation_id)
      && run.action && chatActionIds?.has(run.action.id);
    const concealed = run.derived_masked || run.action?.masked || maskedRunIds?.has(run.id);
    return <div key={run.id} className={`pending-card${readonly ? " readonly" : ""}`}
      data-testid="page-run-card" data-status={run.status} data-run-id={run.id}>
      <strong>{label(run.scene_id)}</strong>{" "}
      <span className={`run-status-badge e2-status-${concealed ? "masked" : run.status}`} data-testid="run-status-badge">{statusLabels[run.status] || run.status}{concealed && " · 已遮蔽"}</span>
      {(run.conversation_id || !run.action) && <div>{concealed ? "【该内容已按来源对象现行授权遮蔽】" : run.status === "failed" && !run.snapshot?.error_safe
        ? "本次处理未完成，请核对输入或联系维护人员。"
        : (run.error || run.result?.display || run.action?.display || "")}</div>}
      {run.conversation_id && run.action && <div className="status">
        候选状态：{statusLabels[run.action.status] || run.action.status}
        · 目标 {run.action.target?.id} · 版本 {run.action.target?.version}
      </div>}
      {readonly && run.action?.status === "pending"
        && <div className="status">对话候选——请在工作助手（对应会话）中确认或不采用。</div>}
      {run.conversation_id && !readonly && run.action?.status === "pending"
        && <div className="status">对话候选（其他会话）——可直接在此处理，或回到对应会话。</div>}
      {!run.conversation_id && run.action && <PendingCard run={concealed ? { ...run, derived_masked: true } : run}
        decide={decide} amend={amend} amendSpec={amendSpecFor?.(run.scene_id)} pageDirect />}
      {(run.external_calls || []).map((call) => <div key={call.id} className="status"
        data-testid="external-call" data-call-status={call.status}>
        外部调用 {call.service_id}（{call.mode === "async" ? "异步任务" : "同步"}）：
        {callStatusLabels[call.status] || call.status}
        {call.task_id ? ` · 任务编号 ${call.task_id}` : ""}
        {call.status === "needs_review" && call.task_id ? `（编号已保存，可安全重查）` : ""}
      </div>)}
      {refreshExternal && run.external_calls?.length > 0
        && ["accepted", "needs_review"].some((status) =>
          run.external_calls.some((call) => call.status === status)) && <div className="ops">
        <button className="secondary" type="button" data-testid="external-refresh"
          onClick={() => refreshExternal(run.id)}>刷新状态（只查询原任务/原请求，不重发）</button>
      </div>}
      {run.status === "needs_review" && <div className="status" data-testid="needs-review-note">
        待核对：提交是否生效或结果不明；可安全刷新重查或按 runbook 人工核对，
        不会自动重发；确知未发生后须重新发起（仍须人工确认）。
      </div>}
      {!concealed && run.conversation_id && run.action?.status === "rejected" && <div className="status">
        {run.action.receipt?.reason != null && <div>不采用原因：{run.action.receipt.reason}</div>}
        {run.action.decided_by && <div>决定人：{run.action.decided_by}</div>}
        {run.action.decided_at && <div>决定时间：{new Date(run.action.decided_at).toLocaleString()}</div>}
      </div>}
      {!readonly && run.conversation_id && run.action?.status === "pending" && <div className="ops">
        <button className="confirm" type="button" data-testid="activity-confirm"
          onClick={() => decide(run.action, "confirm")}>确认保存</button>
        <button type="button" data-testid="activity-reject"
          onClick={() => decide(run.action, "reject")}>不采用</button>
      </div>}
      {!concealed && (run.action?.receipt?.result || run.action?.receipt?.external)
        && <details className="tech" data-testid="receipt-details">
        <summary>回执详情</summary>
        {run.action?.receipt?.result && <div className="status">领域回执：{JSON.stringify(run.action.receipt.result)}</div>}
        {run.action?.receipt?.external && <div className="status"
          data-testid="remote-receipt">远端回执：{JSON.stringify(run.action.receipt.external)}</div>}
      </details>}
    </div>;
  };
  const attention = runs.filter((run) => ATTENTION_STATUSES.has(run.status));
  const finished = runs.filter((run) => !ATTENTION_STATUSES.has(run.status));
  return <div className="page-activity" data-testid="page-activity">
    {attention.map(card)}
    {finished.length > 0 && <details className="activity-history" data-testid="activity-history">
      <summary>运行记录（{finished.length}）</summary>
      {finished.map(card)}
    </details>}
  </div>;
}

// 稳定组件类型：会话与页面活动轮询只更新上下文，不因父组件重渲染而卸载
// 已展开的活动/回执。实际内容仍只使用每次最新授权视图，受限时由领域页隐藏。
const PageActivityContext = React.createContext(null);
function PageActivityBridge(props) {
  const context = useContext(PageActivityContext);
  return <PageActivity {...props} {...context} />;
}

// CF-WO-011 R1（F03）：页面操作的主次组织——默认场景为主要操作，其余收入
// "更多页面操作"（Agent、异步、外部等不作为默认业务主操作堆叠；能力保留）。
function PageOps({ scenes = [], defaultSceneId, runScene, directOps = [] }) {
  if (!scenes.length && !directOps.length) return null;
  const ordered = [...scenes].sort((a, b) => (a.id === defaultSceneId ? -1 : b.id === defaultSceneId ? 1 : 0));
  const opButton = (scene) => <Button key={scene.id} size="small"
    data-testid={`page-run-${scene.id.split(".").pop()}`}
    onClick={() => runScene(scene.id)}>{scene.name.replace(/（工作请求）/g, "")}</Button>;
  return <div className="page-runs e2-page-ops">
    {directOps.length > 0 && <div className="e2-op-group"><strong>页面直接操作</strong><div>
      {directOps.map((op) => <Button key={op.id} type="primary" data-testid={op.id} title={op.hint}
        onClick={op.onClick}>{op.label}</Button>)}</div></div>}
    {ordered.length > 0 && <div className="e2-op-group"><strong>AI 场景</strong>
    {ordered[0]?.id === defaultSceneId && <Button type={directOps.length ? "default" : "primary"}
      data-testid={`page-run-${ordered[0].id.split(".").pop()}`} onClick={() => runScene(ordered[0].id)}>
      {ordered[0].name.replace(/（工作请求）/g, "")}</Button>}
    <details className="more-ops" data-testid="more-page-ops">
      <summary>✦ 选择场景</summary>
      <div className="more-ops-body">{ordered.filter((scene) => scene.id !== defaultSceneId).map(opButton)}</div>
    </details>
    </div>}
  </div>;
}

// 模板只组织页面层级；领域拥有数据、选择和业务控件。
const PageTemplates = {
  List: function ListTemplate({ title, description, context, children }) {
    return <section className="e2-template" data-testid="template-list"><header><h2>{title}</h2><p className="hint">{description}</p></header>
      {context && <div className="e2-context">{context}</div>}{children}</section>;
  },
  Board: function BoardTemplate({ title, description, context, children }) {
    return <section className="e2-template" data-testid="template-board"><header><h2>{title}</h2><p className="hint">{description}</p></header>
      {context && <div className="e2-context">{context}</div>}{children}</section>;
  },
  Detail: function DetailTemplate({ title, description, context, children }) {
    return <section className="e2-template" data-testid="template-detail"><header><h2>{title}</h2><p className="hint">{description}</p></header>
      {context && <div className="e2-context">{context}</div>}{children}</section>;
  },
};

// 主题色阶：从领域 accent 直接派生导航深浅色（不依赖构建期 CSS 特性，确定性可复算）
function mixHex(fg, bg, ratio) {
  const parse = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const [fr, fgG, fb] = parse(fg);
  const [br, bgG, bb] = parse(bg);
  const mix = (a, b) => Math.round(a * ratio + b * (1 - ratio));
  return `#${[mix(fr, br), mix(fgG, bgG), mix(fb, bb)]
    .map((v) => v.toString(16).padStart(2, "0")).join("")}`;
}

// 预设只决定公共外观，领域清单的主题仍可独立应用；不包含业务语义。
const THEMES = {
  blue: { label: "商务蓝", accent: "#1677ff", surface: "#f0f7ff" },
  graphite: { label: "石墨蓝", accent: "#3b6ea5", surface: "#eef3f8" },
  moss: { label: "苔绿", accent: "#17695e", surface: "#edf5f2" },
  indigo: { label: "靛青", accent: "#5a54c8", surface: "#f0effa" },
};

// 把 AntD 的派生令牌映射到既有共享页面/assistant-ui 样式；领域主题仍为输入。
function ThemeShell({ accent, surface, children }) {
  const { token } = theme.useToken();
  return <div className="app-shell" style={{
    "--accent": token.colorPrimary, "--surface": surface,
    "--brand-hover": token.colorPrimaryHover, "--brand-active": token.colorPrimaryActive,
    "--ink": token.colorText, "--muted": token.colorTextSecondary,
    "--line": token.colorBorderSecondary, "--card": token.colorBgContainer,
    "--nav-bg": "#f8fafc", "--nav-active": mixHex(accent, "#ffffff", 0.08),
    "--assistant-bg": token.colorBgContainer, "--page-bg": "#f2f5f9",
    "--radius": `${token.borderRadius}px`,
  }}>{children}</div>;
}

function App() {
  const [catalog, setCatalog] = useState(null);
  const [user, setUser] = useState(null);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [pageId, setPageId] = useState(() => (PAGES.find((page) => page.route === location.pathname) || PAGES[0]).id);
  const [pageContext, setPageContext] = useState(null);
  const [sessions, setSessions] = useState([]);
  const [sessionId, setSessionId] = useState("");
  const [conversation, setConversation] = useState(null);
  const [prompt, setPrompt] = useState("");
  const [sceneId, setSceneId] = useState("");
  // CF-WO-011：默认工作方式是自然对话（工作助手）；明确选择场景与旧版路由
  // 保留为高级入口
  const [chatMode, setChatMode] = useState("assist");
  const [refIds, setRefIds] = useState(new Set());
  const [notice, setNotice] = useState("");
  const [changeToken, setChangeToken] = useState(0);
  const [busy, setBusy] = useState(false);
  const [focusObject, setFocusObject] = useState(null);
  const [navigationOrigin, setNavigationOrigin] = useState(null);
  const [decisionNotice, setDecisionNotice] = useState(null);
  const [settledTarget, setSettledTarget] = useState(null);
  const [rejectedTarget, setRejectedTarget] = useState(null);
  const pageDrafts = useRef({});
  const [pageRuns, setPageRuns] = useState([]);
  const [activityNotice, setActivityNotice] = useState("");
  const [renaming, setRenaming] = useState(false);
  const [renameValue, setRenameValue] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [sessionsOpen, setSessionsOpen] = useState(false);
  const [sessionDetails, setSessionDetails] = useState({});
  const [themeChoice, setThemeChoice] = useState(() =>
    sessionStorage.getItem(`cf:${BUNDLE.id}:theme`) || (BUNDLE.theme?.accent ? "domain" : "blue"));
  const [layoutPrefs, setLayoutPrefs] = useState({});
  const [narrow, setNarrow] = useState(() => window.matchMedia("(max-width: 1099px)").matches);
  const [chatCollapsed, setChatCollapsed] = useState(() =>
    sessionStorage.getItem(`cf:${BUNDLE.id}:chat-collapsed`) === "true");
  const [chatWidth, setChatWidth] = useState(() => {
    const stored = Number(sessionStorage.getItem(`cf:${BUNDLE.id}:chat-width`));
    return stored >= 320 && stored <= 720 ? stored : 430;
  });
  const [chatHeight, setChatHeight] = useState(() => {
    const stored = Number(sessionStorage.getItem(`cf:${BUNDLE.id}:chat-height`));
    return stored >= 320 && stored <= 720 ? stored : 530;
  });
  const selected = useRef("");
  const decisionsInFlight = useRef(new Set());
  const sequence = useRef(0);
  // 授权变化后不得复用 Assistant UI 内部的旧消息快照。
  const conversationEpoch = useRef(0);
  const activitySeq = useRef(0);
  const sessionDetailsSeq = useRef(0);
  const refreshActivityRef = useRef(async () => {});
  const currentPage = PAGES.find((page) => page.id === pageId) || PAGES[0];
  const catalogPage = (catalog?.pages || []).find((page) => page.id === currentPage.id);
  const layoutKey = user ? `cf:${BUNDLE.id}:layout:${user.id}:${currentPage.id}` : "";
  const layoutChoice = layoutPrefs[layoutKey] || (layoutKey && localStorage.getItem(layoutKey))
    || (catalogPage?.chat_slot === "bottom" ? "below" : "side");
  const effectiveLayout = narrow ? "below" : layoutChoice;
  const previousLayout = useRef(null);
  const setLayout = (value) => {
    if (!layoutKey) return;
    localStorage.setItem(layoutKey, value);
    setLayoutPrefs((previous) => ({ ...previous, [layoutKey]: value }));
  };
  const nlRoute = Boolean(catalogPage?.nl_route);
  // 工作助手可用性：领域声明了模型资源且实例已配置可信端点（服务端权威）
  const assistAvailable = Boolean(catalog?.assistant && catalogPage?.assistant);
  const assistReady = assistAvailable && Boolean(catalog?.assistant_model_configured);
  const PageComponent = currentPage.Component;

  useEffect(() => {
    const query = window.matchMedia("(max-width: 1099px)");
    const update = () => setNarrow(query.matches);
    query.addEventListener("change", update);
    return () => query.removeEventListener("change", update);
  }, []);

  // 切入上下模式先收为底栏；用户可展开浮层，不挤压业务页。
  useEffect(() => {
    if (effectiveLayout === "below" && previousLayout.current !== "below") {
      setChatCollapsed(true);
      setSessionsOpen(false);
    }
    previousLayout.current = effectiveLayout;
  }, [effectiveLayout]);

  const sessionsRef = useRef([]);
  const applySessions = useCallback((next) => {
    const value = typeof next === "function" ? next(sessionsRef.current) : next;
    sessionsRef.current = value;
    setSessions(value);
  }, []);

  // 领域页面在挂载时上报当前页面/对象/草稿快照；发送时由公共层复制并固化
  const setPageSnapshot = useCallback((value) => {
    setPageContext(value ? { page_id: currentPage.id, ...structuredClone(value) } : null);
  }, [currentPage.id]);

  // 可选对象页面从选中行切回整表时，显式场景不能保留已隐藏的对象场景。
  useEffect(() => {
    if (!catalogPage?.object_optional || pageContext?.page_id !== currentPage.id || pageContext.object) return;
    const allowed = (catalog?.scenes || []).filter((scene) =>
      scene.pages.includes(currentPage.id) && scene.requires_object === false);
    if (!allowed.some((scene) => scene.id === sceneId)) setSceneId(allowed[0]?.id || "");
  }, [catalog, catalogPage, currentPage.id, pageContext, sceneId]);

  const selectSession = useCallback((id) => {
    selected.current = id;
    sequence.current += 1;
    setSessionId(id);
    setConversation(null);
    setSessionDetails({});
    setDecisionNotice(null);
    setSettledTarget(null);
    setRejectedTarget(null);
    setRenaming(false);
    setConfirmDelete(false);
    setRefIds(new Set());
    sessionStorage.setItem(`cf:${BUNDLE.id}:session`, id);
  }, []);

  useEffect(() => {
    sessionStorage.setItem(`cf:${BUNDLE.id}:theme`, themeChoice);
    sessionStorage.setItem(`cf:${BUNDLE.id}:chat-collapsed`, String(chatCollapsed));
    sessionStorage.setItem(`cf:${BUNDLE.id}:chat-width`, String(chatWidth));
    sessionStorage.setItem(`cf:${BUNDLE.id}:chat-height`, String(chatHeight));
  }, [themeChoice, chatCollapsed, chatWidth, chatHeight]);

  // 仅使用本人会话读取接口返回的、经过领域授权遮蔽的内容；关闭面板即清除。
  useEffect(() => {
    if (!user || !sessionsOpen) { sessionDetailsSeq.current += 1; setSessionDetails({}); return undefined; }
    let cancelled = false, timer;
    const load = async () => {
      const generation = ++sessionDetailsSeq.current;
      const results = await Promise.all(sessions.map(async ({ id }) => {
        try { return [id, await request(`/api/sessions/${id}`)]; }
        catch { return [id, null]; }
      }));
      if (!cancelled) {
        if (generation === sessionDetailsSeq.current) setSessionDetails(Object.fromEntries(results));
        timer = window.setTimeout(load, 500);
      }
    };
    load();
    return () => { cancelled = true; sessionDetailsSeq.current += 1; window.clearTimeout(timer); };
  }, [user, sessionsOpen, sessions, sessionId]);

  const startResize = useCallback((event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    const vertical = effectiveLayout === "below";
    const rect = event.currentTarget.parentElement.getBoundingClientRect();
    const move = (next) => {
      const size = Math.min(720, Math.max(320,
        Math.round(vertical ? rect.height + event.clientY - next.clientY : rect.right - next.clientX)));
      if (vertical) setChatHeight(size); else setChatWidth(size);
    };
    const up = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      window.removeEventListener("pointercancel", up);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
    window.addEventListener("pointercancel", up);
  }, [effectiveLayout]);

  const refreshSession = useCallback(async (id) => {
    const current = ++sequence.current;
    const result = await request(`/api/sessions/${id}`);
    // 防覆盖：只有当前选中的会话才写入界面（切会话后迟到响应不写入新会话）
    if (selected.current === id && current === sequence.current) setConversation(result);
    return result;
  }, []);

  const enter = useCallback(async (me) => {
    const existing = await request("/api/sessions");
    if (existing.length) {
      const remembered = sessionStorage.getItem(`cf:${BUNDLE.id}:session`);
      applySessions(existing);
      selectSession(existing.some((item) => item.id === remembered) ? remembered : existing[0].id);
    } else {
      const first = await request("/api/sessions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title: "会话 1" }) });
      applySessions([first]); selectSession(first.id);
    }
    setUser(me); setNotice("");
  }, [selectSession, applySessions]);

  useEffect(() => {
    let active = true;
    (async () => {
      const info = await request("/api/catalog");
      if (info.package_id !== BUNDLE.id || info.package_version !== BUNDLE.version || info.contract !== BUNDLE.contract) {
        throw new Error("前端装配版本与实例后端不匹配");
      }
      if (active) {
        setCatalog(info);
        const defaults = info.pages.find((page) => page.route === location.pathname) || info.pages[0];
        const pageScenes = info.scenes.filter((scene) => defaults && scene.pages.includes(defaults.id));
        setSceneId(defaults.default_scene || (pageScenes[0]?.id ?? ""));
        // 工作助手不可用时回到明确选择场景（不假装自然对话可用）
        if (!(info.assistant && info.assistant_model_configured)) setChatMode("explicit");
      }
      const result = await fetch("/api/me");
      if (result.ok && active) await enter(await result.json());
    })().catch((error) => { if (active) setNotice(error.message); });
    return () => { active = false; };
  }, [enter]);

  // 轮询当前会话（服务端权威状态；通知丢失也能找回）
  useEffect(() => {
    if (!user || !sessionId) return undefined;
    let stopped = false, timer;
    const poll = async () => {
      try { await refreshSession(sessionId); } catch (error) { if (!stopped) setNotice(error.message); }
      if (!stopped) timer = window.setTimeout(poll, 400);
    };
    poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [user, sessionId, refreshSession]);

  // 页面找回——轮询当前页面/对象的运行与待确认事项（服务端权威，不依赖浏览器
  // 内存或当前 Chat 会话；刷新/重登/重启后同一页面/对象仍可找回）。
  const activityKey = user && pageContext && pageContext.page_id === currentPage.id
    ? `${currentPage.id}|${pageContext.object?.type ?? ""}|${pageContext.object?.id ?? ""}` : "";
  useEffect(() => {
    if (!activityKey) { setPageRuns([]); setActivityNotice(""); return undefined; }
    setPageRuns([]);
    setActivityNotice("");
    const [pageId, objectType, objectId] = activityKey.split("|");
    const params = new URLSearchParams();
    if (objectId) { params.set("object_type", objectType); params.set("object_id", objectId); }
    let stopped = false, timer = null, restricted = false;
    const fetchOnce = async () => {
      const current = ++activitySeq.current;
      try {
        const result = await request(`/api/pages/${pageId}/runs?${params}`);
        if (!stopped && current === activitySeq.current) {
          restricted = false;
          setPageRuns(result.runs);
          setActivityNotice("");
        }
      } catch (error) {
        if (stopped || current !== activitySeq.current) return;
        if (error.status === 403) {
          if (!restricted) {
            restricted = true;
            // 页面找回与会话轮询独立：已知当前对象受限后，不能继续展示旧会话
            // （包括可能引用该对象的跨页派生内容）。丢弃更早的在途响应，再由
            // 后续会话轮询按服务端现行授权恢复其余可见消息。
            sequence.current += 1;
            sessionDetailsSeq.current += 1;
            conversationEpoch.current += 1;
            setConversation(null);
            setDecisionNotice(null);
            setSettledTarget(null);
            setRejectedTarget(null);
            setRefIds(new Set());
            setNotice("");
            setSessionDetails({});
          }
          setPageRuns([]);
          setActivityNotice("该对象的访问已被领域规则限制：此前的运行与候选记录已隐藏，"
                            + "恢复访问后将自动重新找回。你的未保存草稿未受影响。");
        }
      }
    };
    refreshActivityRef.current = fetchOnce;
    const poll = async () => {
      await fetchOnce();
      if (!stopped) timer = window.setTimeout(poll, 500);
    };
    poll();
    return () => {
      stopped = true;
      clearTimeout(timer);
      refreshActivityRef.current = async () => {};
      activitySeq.current += 1;
    };
  }, [activityKey]);

  // 页面直接运行公共入口（有文档的公共机制；领域页面只调用，不自行拼请求）。
  const runScene = useCallback(async (sceneId, prompt = "") => {
    if (!pageContext || pageContext.page_id !== currentPage.id) return;
    setNotice("");
    try {
      await request("/api/runs", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ request_id: crypto.randomUUID(), scene_id: sceneId,
                               prompt, page: structuredClone(pageContext) }),
      });
    } catch (error) { setNotice(error.message); }
    await refreshActivityRef.current();
  }, [pageContext, currentPage.id]);

  function navigate(page) {
    if (page.id === pageId) return; // 重复点击已激活的导航不是切页
    setPageSnapshot(null);
    setFocusObject(null);
    setNavigationOrigin(null);
    setSessionDetails({});
    setPageId(page.id);
    setNotice("");
    history.pushState({}, "", page.route);
    const pageScenes = (catalog?.scenes || []).filter((scene) => scene.pages.includes(page.id));
    setSceneId(page.default_scene || (pageScenes[0]?.id ?? ""));
    // 目标页面不支持当前模式时回落到可用入口
    const targetCatalog = (catalog?.pages || []).find((item) => item.id === page.id);
    if (chatMode === "route" && !targetCatalog?.nl_route) setChatMode("explicit");
    if (chatMode === "assist" && !(catalog?.assistant && targetCatalog?.assistant)) {
      setChatMode("explicit");
    }
  }

  useEffect(() => {
    const onHistory = () => {
      setPageSnapshot(null);
      setPageId((PAGES.find((page) => page.route === location.pathname) || PAGES[0]).id);
    };
    window.addEventListener("popstate", onHistory);
    return () => window.removeEventListener("popstate", onHistory);
  }, []);

  async function login(event) {
    event.preventDefault();
    try {
      const result = await fetch("/api/auth/login", { method: "POST", body: new URLSearchParams({ username, password }) });
      if (!result.ok) throw new Error("账号或密码不正确");
      await enter(await request("/api/me"));
    } catch (error) { setNotice(error.message); }
  }

  async function logout() {
    await request("/api/auth/logout", { method: "POST" });
    pageDrafts.current = {};
    setSessionsOpen(false); setSessionDetails({});
    setUser(null); setConversation(null); applySessions([]); selectSession("");
  }

  async function newSession() {
    try {
      const next = await request("/api/sessions", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title: `会话 ${sessionsRef.current.length + 1}` }) });
      applySessions((previous) => [...previous, next]); selectSession(next.id);
    } catch (error) { setNotice(error.message); }
  }

  async function renameSession() {
    const title = renameValue.trim();
    if (!title) { setNotice("会话名称不能为空"); return; }
    try {
      const updated = await request(`/api/sessions/${selected.current}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title }),
      });
      applySessions((previous) => previous.map((item) => (
        item.id === updated.id ? { ...item, title: updated.title } : item)));
      setRenaming(false); setNotice("");
    } catch (error) { setNotice(error.message); }
  }

  // 删除当前选中会话：服务端在在途请求/待确认/未结束外部事项时拒绝（409）；
  // 删除只隐藏对话容器，已确认的业务数据不受影响
  async function deleteSession() {
    const target = selected.current;
    setConfirmDelete(false);
    if (!target) return;
    try {
      await request(`/api/sessions/${target}`, { method: "DELETE" });
    } catch (error) { setNotice(error.message); return; }
    const remaining = sessionsRef.current.filter((item) => item.id !== target);
    applySessions(remaining);
    if (selected.current !== target) {
      setNotice("会话已删除，其余会话与当前工作不受影响");
      return;
    }
    setConversation(null);
    if (remaining.length) {
      selectSession(remaining[0].id);
      setNotice("会话已删除（已确认保存的业务数据不受影响）");
      return;
    }
    try {
      const next = await request("/api/sessions", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: "会话 1" }),
      });
      applySessions([...remaining, next]);
      selectSession(next.id);
      setNotice("会话已删除（已确认保存的业务数据不受影响）");
    } catch (error) { setNotice(error.message); }
  }

  async function send(event) {
    event.preventDefault();
    const owner = selected.current;
    if (!owner || !pageContext || pageContext.page_id !== currentPage.id || !prompt.trim()) return;
    if (chatMode === "explicit" && !sceneId) return;
    const advanced = event.currentTarget.querySelector(".chat-advanced");
    setBusy(true); setNotice("");
    try {
      await request(`/api/sessions/${owner}/turns`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        // 发起时复制当前快照；对象/草稿随后变化不影响本次运行。
        // assist：工作助手（自然对话，模型在声明的只读/计算能力内工作）；
        // route：旧版由工作请求选择场景；explicit：明确选择场景。
        // 显式引用只提交同会话消息 ID，由服务端逐项校验
        body: JSON.stringify({ request_id: crypto.randomUUID(),
                               scene_id: chatMode === "assist" ? "foundation.assist"
                                        : chatMode === "route" ? "foundation.route" : sceneId,
                               prompt: prompt.trim(), page: structuredClone(pageContext),
                               ...(chatMode !== "explicit" && refIds.size
                                 ? { references: { message_ids: [...refIds] } } : {}) }),
      });
      if (selected.current === owner && advanced) advanced.open = false;
      setPrompt(""); setRefIds(new Set());
      await refreshSession(owner);
    } catch (error) { setNotice(error.message); }
    finally { setBusy(false); }
  }

  const toggleReference = useCallback((messageId) => {
    setRefIds((previous) => {
      const next = new Set(previous);
      if (next.has(messageId)) next.delete(messageId);
      else if (next.size < 8) next.add(messageId);
      return next;
    });
  }, []);

  const decide = useCallback(async (action, decision, reason) => {
    if (decisionsInFlight.current.has(action.id)) return;
    decisionsInFlight.current.add(action.id);
    const originSession = selected.current;
    try {
      const outcome = await request(`/api/actions/${action.id}/decision`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ decision, ...(reason !== undefined ? { reason } : {}) }) });
      const notice = outcome.status === "committed" ? "已确认保存；页面将从领域服务回读"
        : outcome.status === "rejected" ? "已不采用该候选"
          : outcome.status === "external_pending" ? "已批准，远端效果待核对"
            : `处理状态：${statusLabels[outcome.status] || outcome.status}`;
      if (selected.current === originSession) setNotice(notice);
      if (selected.current === originSession && outcome.status === "committed" && !outcome.replayed) {
        setDecisionNotice({ runId: action.run_id, target: action.target, text: notice });
        const version = outcome.receipt?.result?.version;
        setSettledTarget(version == null ? null : { ...action.target, savedVersion: String(version), runId: action.run_id });
        setRejectedTarget(null);
      }
      if (selected.current === originSession && outcome.status === "rejected" && !outcome.replayed) { setRejectedTarget({ ...action.target, runId: action.run_id }); setSettledTarget(null); }
    } catch (error) { if (selected.current === originSession) setNotice(error.message); }
    finally { decisionsInFlight.current.delete(action.id); }
    setChangeToken((value) => value + 1);
    try { await refreshSession(selected.current); } catch { /* 保留原会话 */ }
    await refreshActivityRef.current();
  }, [refreshSession]);

  const amend = useCallback(async (action, parameters) => {
    const originSession = selected.current;
    await api.post(`/api/actions/${action.id}/amend`, { parameters });
    setChangeToken((value) => value + 1);
    if (selected.current && selected.current === originSession) await refreshSession(originSession);
    await refreshActivityRef.current();
  }, [refreshSession]);

  // 显式"刷新状态"：只按服务端保存的任务编号/原请求身份查询远端，不重新提交
  const refreshExternal = useCallback(async (runId) => {
    try {
      const result = await request(`/api/runs/${runId}/external-refresh`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      setNotice((result.refresh || []).join("；") || "已刷新");
    } catch (error) { setNotice(error.message); }
    setChangeToken((value) => value + 1);
    try { await refreshSession(selected.current); } catch { /* 保留原会话 */ }
    await refreshActivityRef.current();
  }, [refreshSession]);

  // 只向与当前页面/对象匹配的运行显示候选；结果保留原页面/对象来源
  const currentRuns = useMemo(() => (conversation?.runs || []).filter((run) =>
    run.page_id === currentPage.id && pageContext &&
    (run.snapshot.object?.id ?? null) === (pageContext.object?.id ?? null)
  ), [conversation, currentPage.id, pageContext]);

  const recoveryRuns = useMemo(() => (conversation?.runs || []).filter((run) =>
    run.action && run.action.status === "pending" &&
    !(run.page_id === currentPage.id && pageContext &&
      (run.snapshot.object?.id ?? null) === (pageContext.object?.id ?? null))
  ), [conversation, currentPage.id, pageContext]);
  const historyRef = useRef(null);
  const pendingSignature = [...currentRuns, ...recoveryRuns]
    .filter((run) => run.action?.status === "pending").map((run) => run.action.id).join("|");
  useEffect(() => {
    if (!pendingSignature || chatCollapsed) return;
    const history = historyRef.current;
    if (!history) return;
    // 回答可能在动作出现之后异步渲染并撑高消息区。短暂跟随内容变化，
    // 一旦用户开始操作即停止，避免后续刷新把用户拉回底部。
    let active = true;
    const scrollToEnd = () => { if (active) history.scrollTop = history.scrollHeight; };
    const resizeObserver = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(scrollToEnd);
    const observeChildren = () => {
      resizeObserver?.disconnect();
      resizeObserver?.observe(history);
      for (const child of history.children) resizeObserver?.observe(child);
    };
    const mutations = new MutationObserver(() => { observeChildren(); scrollToEnd(); });
    const stop = () => {
      active = false;
      mutations.disconnect();
      resizeObserver?.disconnect();
    };
    observeChildren();
    mutations.observe(history, { childList: true, subtree: true, characterData: true });
    history.addEventListener("wheel", stop, { passive: true });
    history.addEventListener("touchstart", stop, { passive: true });
    history.addEventListener("pointerdown", stop, { passive: true });
    history.addEventListener("keydown", stop);
    scrollToEnd();
    const timer = window.setTimeout(stop, 2000);
    return () => {
      window.clearTimeout(timer);
      stop();
      history.removeEventListener("wheel", stop);
      history.removeEventListener("touchstart", stop);
      history.removeEventListener("pointerdown", stop);
      history.removeEventListener("keydown", stop);
    };
  }, [pendingSignature, chatCollapsed]);

  // CF-WO-011 R1（F03）：当前对话视图已提供确认入口的候选集合（页面活动面板
  // 对这部分候选只读，避免同一视图重复确认卡片）
  const chatActionIds = useMemo(() => new Set(
    [...currentRuns, ...recoveryRuns]
      .map((run) => run.action?.id).filter(Boolean)
  ), [currentRuns, recoveryRuns]);
  const maskedRunIds = useMemo(() => new Set((conversation?.messages || [])
    .filter((message) => message.role === "assistant" && message.content.includes("【该回答可能包含已按源对象现行授权遮蔽的内容】"))
    .map((message) => message.run_id)), [conversation]);
  const visibleSettled = settledTarget && conversation?.runs?.some((run) => run.id === settledTarget.runId
    && !run.derived_masked && !run.action?.masked && !maskedRunIds.has(run.id)) ? settledTarget : null;
  const visibleRejected = rejectedTarget && conversation?.runs?.some((run) => run.id === rejectedTarget.runId
    && !run.derived_masked && !run.action?.masked && !maskedRunIds.has(run.id)) ? rejectedTarget : null;

  const locateRun = useCallback((run) => {
    if (run.derived_masked || run.action?.masked || maskedRunIds.has(run.id)) return;
    const targetPage = PAGES.find((page) => page.id === run.page_id);
    if (!targetPage) return;
    const objectId = run.snapshot?.object?.id ?? null;
    if (targetPage.id !== currentPage.id) navigate(targetPage);
    if (objectId) setFocusObject({ pageId: targetPage.id, objectId, nonce: Date.now() });
  }, [currentPage.id, maskedRunIds]); // eslint-disable-line react-hooks/exhaustive-deps
  const consumeFocus = useCallback(() => setFocusObject(null), []);
  const locateObject = useCallback((pageId, objectId) => {
    const target = PAGES.find((page) => page.id === pageId);
    if (!target) return;
    const source = currentPage.label;
    navigate(target);
    setFocusObject({ pageId, objectId, nonce: Date.now() });
    setNavigationOrigin({ pageId, objectId, source });
  }, [currentPage, pageId, catalog, chatMode]); // eslint-disable-line react-hooks/exhaustive-deps

  // CF-WO-011 R1（F03）：窄屏下易发现、可到达的工作助手入口——浮动按钮
  // 把助手面板滚动到视口并聚焦输入；面板已可见时自动隐藏，不遮挡页面操作
  const chatRef = useRef(null);
  const [fabVisible, setFabVisible] = useState(false);
  useEffect(() => {
    const node = chatRef.current;
    if (!node || typeof IntersectionObserver === "undefined") return undefined;
    const observer = new IntersectionObserver(
      (entries) => setFabVisible(entries[0].intersectionRatio < 0.4),
      { threshold: [0, 0.4, 1] });
    observer.observe(node);
    return () => observer.disconnect();
  }, [user, pageId, chatCollapsed]);
  const openAssistant = useCallback(() => {
    setChatCollapsed(false);
    chatRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    window.setTimeout(() => {
      chatRef.current?.querySelector("textarea")?.focus({ preventScroll: true });
    }, 350);
  }, []);

  if (!user) return <div className="login-wrap"><main className="login-card">
    <p className="eyebrow">本机环境</p>
    <h1>{catalog?.name || "领域智能工作台"}</h1>
    <p className="hint">服务端账号登录；页面场景与模型来源以服务端装配配置为准。</p>
    <form onSubmit={login}>
      <label>账号<input aria-label="账号" autoComplete="username" value={username} onChange={(event) => setUsername(event.target.value)} /></label>
      <label>密码<input aria-label="密码" type="password" autoComplete="current-password" value={password} onChange={(event) => setPassword(event.target.value)} /></label>
      <button type="submit" disabled={!catalog}>登录</button>
    </form>
    {notice && <p role="alert" className="notice error">{notice}</p>}
  </main></div>;

  const contextObject = pageContext && pageContext.page_id === currentPage.id
    ? pageContext.object : null;
  const chat = <aside className={`chat-card${chatCollapsed ? " collapsed" : ""}`} aria-label="共享工作助手" data-testid="chat-panel"
    data-session-id={sessionId} ref={chatRef} style={{ "--chat-width": `${chatWidth}px`, "--chat-height": `${chatHeight}px` }}>
    {chatCollapsed ? <button type="button" className="chat-rail" aria-label="展开工作助手"
      onClick={() => setChatCollapsed(false)}><AssistantMark /><span>工作助手</span><b aria-hidden="true">‹</b></button> : <>
    <div className="chat-drag" role="separator" aria-label={effectiveLayout === "below" ? "调整工作助手高度" : "调整工作助手宽度"}
      aria-orientation={effectiveLayout === "below" ? "horizontal" : "vertical"}
      tabIndex={0} onPointerDown={startResize} onKeyDown={(event) => {
        const setSize = effectiveLayout === "below" ? setChatHeight : setChatWidth;
        if (event.key === "ArrowLeft" || event.key === "ArrowUp") setSize((size) => Math.min(720, size + 20));
        if (event.key === "ArrowRight" || event.key === "ArrowDown") setSize((size) => Math.max(320, size - 20));
      }} />
    <div className="chat-heading">
      <div className="title"><span className="mark"><AssistantMark /></span>
        <div><h2>{sessions.find((item) => item.id === sessionId)?.title || "工作助手"}</h2><p className="sub">围绕当前页面与对象工作</p></div>
      </div>
      <Button type="text" className="chat-icon" aria-label="会话列表" aria-expanded={sessionsOpen}
        onClick={() => setSessionsOpen((open) => !open)}>☰</Button>
      <Button type="text" className="chat-icon" aria-label="收起工作助手"
        onClick={() => { setSessionsOpen(false); setChatCollapsed(true); }}>»</Button>
    </div>
    {assistAvailable && !catalog?.assistant_model_configured && <p className="model-note"
      data-testid="model-unconfigured">
      模型助手当前不可用：实例未配置模型资源。页面操作与「明确选择场景」中的
      不依赖模型功能不受影响；配置后自然对话自动恢复。
    </p>}
    {sessionsOpen && <div className="session-bar">
      <span className="hint">我的会话（仅本人可见）</span>
      <details className="session-privacy"><summary>会话与候选如何保护</summary>
        <p>会话仅本人可见；候选仅发起人可确认或不采用。正式业务数据的共享范围由领域规则决定。</p>
      </details>
      <div className="session-list">{sessions.map((item) => {
        const detail = item.id === sessionId ? conversation : sessionDetails[item.id];
        const latest = detail?.runs?.at(-1);
        const page = latest && PAGES.find((entry) => entry.id === latest.page_id);
        const hasPending = detail?.runs?.some((run) => run.action?.status === "pending");
        return <button type="button" key={item.id} className={`session-item${item.id === sessionId ? " active" : ""}`}
          aria-current={item.id === sessionId ? "true" : undefined} onClick={() => { selectSession(item.id); setSessionsOpen(false); }}>
          <strong>{item.title}</strong><small>{latest ? `${page?.label || latest.page_id} · ${latest.created_at ? new Date(latest.created_at).toLocaleString() : "时间未记录"}` : detail ? "暂无运行" : "运行信息不可用"}
            {hasPending ? " · 有待确认候选" : ""}</small></button>;
      })}</div>
      <button type="button" className="session-new" aria-label="新建会话" onClick={newSession}>＋ 新建会话</button>
      <div className="row">
        <select aria-label="当前会话" data-testid="session-select" value={sessionId}
          onChange={(event) => selectSession(event.target.value)}>
          {sessions.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
        </select>
      </div>
      <div className="session-ops">
        {renaming ? (
          <span className="session-rename" data-testid="rename-form">
            <input aria-label="会话名称" data-testid="rename-input" value={renameValue} maxLength={80}
              onChange={(event) => setRenameValue(event.target.value)} />
            <button type="button" data-testid="rename-save" onClick={renameSession}>保存</button>
            <button type="button" className="secondary" data-testid="rename-cancel"
              onClick={() => { setRenaming(false); setNotice(""); }}>取消</button>
          </span>
        ) : confirmDelete ? (
          <span className="session-delete-confirm" data-testid="delete-confirm">
            <span className="hint" data-testid="delete-confirm-text">删除当前会话「{(sessions.find((item) => item.id === sessionId) || {}).title || ""}」？</span>
            <button type="button" className="danger" data-testid="delete-confirm-yes" onClick={deleteSession}>删除</button>
            <button type="button" className="secondary" data-testid="delete-confirm-cancel"
              onClick={() => { setConfirmDelete(false); setNotice(""); }}>取消</button>
          </span>
        ) : (
          <span className="session-buttons">
            <button type="button" className="secondary" data-testid="session-rename" disabled={!sessionId}
              onClick={() => { setRenameValue((sessions.find((item) => item.id === sessionId) || {}).title || ""); setRenaming(true); setNotice(""); }}>改名</button>
            <button type="button" className="secondary danger-text" data-testid="session-delete" disabled={!sessionId}
              onClick={() => { setConfirmDelete(true); setNotice(""); }}>删除</button>
          </span>
        )}
      </div>
    </div>}
    <div className="history" data-testid="chat-history" ref={historyRef}>
      {!(conversation?.messages || []).length && <div className="chat-welcome">
        <strong>可以直接用自然语言开始工作</strong>
        例如：解释当前对象的关键数据、对未保存草稿做试算，或让我形成一项待你确认的修改。
        正式业务数据只在你确认后才会保存。
      </div>}
      {conversation && <Messages key={`${sessionId}:${conversationEpoch.current}`}
        messages={conversation.messages || []} runs={conversation.runs || []}
        onReference={chatMode !== "explicit" ? toggleReference : null} referencedIds={refIds} />}
    {currentRuns.filter((run) => run.action).map((run) => <PendingCard key={run.id} run={run} decide={decide}
      amend={amend} amendSpec={catalog?.scenes?.find((scene) => scene.id === run.scene_id)?.amend}
      visibleMessage={(conversation?.messages || []).find((message) => message.run_id === run.id && message.role === "assistant")} />)}
    {recoveryRuns.map((run) => <RecoveryCard key={run.id} run={run} decide={decide} onLocate={locateRun}
      visibleMessage={(conversation?.messages || []).find((message) => message.run_id === run.id && message.role === "assistant")} />)}
    </div>
    {decisionNotice && visibleSettled && <div className="decision-toast" role="status">{decisionNotice.text}
      {conversation?.runs?.find((run) => run.id === decisionNotice.runId && !run.derived_masked && !run.action?.masked && !maskedRunIds.has(run.id)) && <button type="button" onClick={() => {
        const run = conversation.runs.find((item) => item.id === decisionNotice.runId);
        if (run) locateRun(run);
      }}>在页面查看</button>}
      <button type="button" aria-label="关闭提示" onClick={() => setDecisionNotice(null)}>×</button>
    </div>}
    <form onSubmit={send}>
      <div className="context-line" data-testid="context-line">
        当前：{currentPage.label}
        {contextObject ? <> · 对象 <strong>{contextObject.id}</strong>（v{contextObject.version}）</> : " · 无对象"}
        {contextObject && navigationOrigin?.pageId === currentPage.id && navigationOrigin.objectId === contextObject.id
          && <span>（来自{navigationOrigin.source}）</span>}
        {pageContext && Object.keys(pageContext.draft || {}).length > 0 && <span>（含未保存草稿）</span>}
      </div>
      <textarea aria-label="工作请求" value={prompt} placeholder="输入工作请求，例如：解释当前对象、试算草稿、形成修改候选"
        onChange={(event) => setPrompt(event.target.value)} />
      <div className="composer-actions">
        <Button htmlType="submit" type="primary" className="send" data-testid="send-run"
          disabled={busy || !sessionId || !pageContext || pageContext.page_id !== currentPage.id
                     || (chatMode === "assist" && !assistReady)}>发送</Button>
      </div>
      <details className="chat-advanced" data-testid="chat-advanced">
        <summary data-testid="chat-advanced-summary">高级选项（工作方式与引用）</summary>
        <div className="advanced-body">
          <div className="chat-mode" data-testid="chat-mode">
            <label className="mode-option"><input type="radio" name="chat-mode" data-testid="mode-assist"
              checked={chatMode === "assist"} onChange={() => setChatMode("assist")}
              disabled={!assistReady} />
              <span>工作助手（默认）<span className="mode-note">
                直接描述工作；助手在已声明的只读/计算能力内查询与解释，修改会形成待确认候选。</span></span></label>
            <label className="mode-option"><input type="radio" name="chat-mode" data-testid="mode-explicit"
              checked={chatMode === "explicit"} onChange={() => setChatMode("explicit")} />
              <span>明确选择场景<span className="mode-note">从本页已登记场景中选择一项运行。</span></span></label>
            <label className="mode-option"><input type="radio" name="chat-mode" data-testid="mode-route"
              checked={chatMode === "route"} onChange={() => setChatMode("route")}
              disabled={!nlRoute} />
              <span>由工作请求选择场景（旧版）<span className="mode-note">
                由模型在本页已登记、已授权的场景菜单内选择；歧义时补问。</span></span></label>
          </div>
          {chatMode === "explicit" && <label className="field-label">场景
            <select aria-label="选择场景" data-testid="scene-select" value={sceneId}
              onChange={(event) => setSceneId(event.target.value)}>
              {(catalog?.scenes || []).filter((scene) => scene.pages.includes(currentPage.id)
                && (!catalogPage?.object_optional || contextObject || scene.requires_object === false))
                .map((scene) => <option key={scene.id} value={scene.id}>
                  {scene.name.replace(/（工作请求）/g, "")}（{scene.effect === "read" ? "只读" : "候选"}）</option>)}
          </select></label>}
          {chatMode === "route" && <small className="hint" data-testid="route-hint">
            由模型在本页已登记、已授权的场景菜单内选择；歧义时补问，不猜测对象；
            候选仍需人工确认。可在上方消息点「引用」明确指向同会话内容。
            {refIds.size > 0 && <span data-testid="ref-count"> 已引用 {refIds.size} 条消息。</span>}
          </small>}
          {chatMode === "assist" && refIds.size > 0 && <small className="hint"
            data-testid="ref-count">已引用 {refIds.size} 条消息。</small>}
        </div>
      </details>
    </form>
    {notice && <p className="notice" role="alert">{notice}</p>}
    </>}
  </aside>;

  const chosenTheme = themeChoice === "domain" && BUNDLE.theme?.accent
    ? BUNDLE.theme : THEMES[themeChoice] || THEMES.blue;
  const accent = chosenTheme.accent;
  return <ConfigProvider button={{ autoInsertSpace: false }} theme={{ token: { colorPrimary: accent, colorInfo: "#4096ff",
    colorBgLayout: "#f2f5f9", borderRadius: 10,
    fontFamily: '-apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif' } }}>
  <CandidateReadContext.Provider value={changeToken}><ThemeShell accent={accent} surface={chosenTheme.surface || THEMES.blue.surface}>
    <aside className="app-nav">
      <div className="brand"><span className="brand-mark"><BrandMark /></span>
        <div><strong>{catalog?.name || "领域智能工作台"}</strong><small>领域智能工作台</small></div>
      </div>
      <p className="nav-caption">业务页面</p>
      <nav aria-label="领域页面">{PAGES.map((page) => <Button key={page.id} type="text"
        data-page={page.id} aria-label={page.label}
        className={page.id === pageId ? "active" : ""} onClick={() => navigate(page)}>
        <PageIcon page={page} /><span>{page.label}</span></Button>)}</nav>
      <div className="nav-foot">
        <div className="who"><strong>{user.username}</strong><small>本机合成环境</small></div>
        <Button size="small" aria-label="退出" onClick={logout}>退出</Button>
      </div>
      <label className="theme-picker">界面配色
        <select aria-label="界面配色" value={themeChoice} onChange={(event) => setThemeChoice(event.target.value)}>
          {BUNDLE.theme?.accent && <option value="domain">领域主题</option>}
          {Object.entries(THEMES).map(([key, value]) => <option key={key} value={key}>{value.label}</option>)}
        </select>
      </label>
    </aside>
    <main className="app-main">
      <header className="workspace-header">
        <div className="workspace-title"><span className="workspace-eyebrow">业务页面</span>
          <h1>{currentPage.label}</h1>
          {contextObject && <Tag className="object-chip">对象 {contextObject.id} · v{contextObject.version}</Tag>}
          {pageContext && Object.keys(pageContext.draft || {}).length > 0 && <Tag color="gold">草稿未保存</Tag>}
        </div>
        <div className="layout-actions" aria-label="工作助手布局">
          {narrow && <span className="layout-note">窄屏自动上下</span>}
          <Button size="small" type={layoutChoice === "side" ? "primary" : "default"}
            aria-pressed={layoutChoice === "side"} onClick={() => setLayout("side")}>左右</Button>
          <Button size="small" type={layoutChoice === "below" ? "primary" : "default"}
            aria-pressed={layoutChoice === "below"} onClick={() => setLayout("below")}>上下</Button>
        </div>
      </header>
      <div className={`workspace ${effectiveLayout}`} data-chat-slot={effectiveLayout === "below" ? "bottom" : "side"}
        data-layout-choice={layoutChoice} data-layout-responsive={String(narrow)}>
        <section className="domain-page" data-testid="domain-page" data-mount-id={currentPage.id}>
          {activityNotice && <p className="notice" role="alert" data-testid="activity-notice">{activityNotice}</p>}
          <PageActivityContext.Provider value={{
            chatActionIds, maskedRunIds,
            amend, amendSpecFor: (id) => catalog?.scenes?.find((scene) => scene.id === id)?.amend,
            sceneLabel: (id) => id.startsWith("foundation.") ? "工作助手"
              : (((catalog?.scenes || []).find((scene) => scene.id === id)?.name || id).replace(/（工作请求）/g, "")),
          }}>
            <PageComponent key={currentPage.id} api={api} setPageSnapshot={setPageSnapshot}
              accessBlocked={Boolean(activityNotice)}
              runs={currentRuns} decide={decide} changeToken={changeToken}
              focusObject={focusObject} onFocusConsumed={consumeFocus}
              locateObject={locateObject}
              settledTarget={visibleSettled}
              rejectedTarget={visibleRejected}
              pageDrafts={pageDrafts}
              runScene={runScene} pageRuns={pageRuns} refreshExternal={refreshExternal}
              pageScenes={(catalog?.scenes || []).filter((scene) => scene.ui_listed !== false
              && scene.pages.includes(currentPage.id))}
              defaultSceneId={currentPage.default_scene}
              PageOps={PageOps} PageActivity={PageActivityBridge} PageTemplates={PageTemplates} />
          </PageActivityContext.Provider>
        </section>
        {chat}
      </div>
    </main>
    <button type="button" className={`assistant-fab${(fabVisible || chatCollapsed) ? " show" : ""}`}
      data-testid="assistant-fab" aria-label="打开工作助手" onClick={openAssistant}>
      <AssistantMark />助手</button>
  </ThemeShell></CandidateReadContext.Provider></ConfigProvider>;
}

createRoot(document.getElementById("root")).render(<App />);
