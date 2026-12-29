import React, { useEffect, useState } from "react";
import "./flagship.css";

const labels = { prepared: "已批准，等待发送", submitting: "发送中", accepted: "同步中",
  succeeded: "回执已核验", failed: "远端明确失败", needs_review: "待核对" };

export default function SyncTasks({ api, setPageSnapshot, changeToken, refreshExternal }) {
  const [tasks, setTasks] = useState([]);
  const [notice, setNotice] = useState("");
  useEffect(() => { setPageSnapshot({ object: null, draft: {} }); }, [setPageSnapshot]);
  useEffect(() => {
    let active = true, seq = 0;
    const load = () => {
      const request = ++seq;
      api.get("/api/business/sync-tasks").then((rows) => {
        if (active && request === seq) { setTasks(rows); setNotice(""); }
      }).catch((error) => { if (active && request === seq) setNotice(error.message); });
    };
    load();
    const timer = window.setInterval(load, 2000);
    return () => { active = false; window.clearInterval(timer); };
  }, [api, changeToken]);
  return <section><div className="price-hero"><div><h2>调价任务</h2>
    <p>仅显示本人已批准的合成推送；远端状态以公共调用记录为准。</p></div><span className="fact-tag">回执追踪</span></div>
    {notice && <p role="alert" className="notice error">{notice}</p>}
    <div className="e2-table-wrap price-task-table"><table className="e2-table"><thead><tr>
      <th>报价 / 版本</th><th>调价内容</th><th>任务状态</th><th>远端编号</th><th>回执</th><th>操作</th>
    </tr></thead><tbody>{tasks.map((task) => <tr key={task.id}>
      <td>{task.quote_id} · v{task.quote_version}</td>
      <td>{task.order.channel} · 折扣 {task.order.discount}% · 折后 {task.order.final_price} 分</td>
      <td>{labels[task.status] || task.status}</td><td>{task.task_id || "尚未取得"}</td>
      <td>{task.receipt ? <details><summary>{task.receipt.receipt_id}</summary>
        <div>对象 {task.receipt.object_id} · 版本 {task.receipt.version}</div>
        <div>折扣 {task.receipt.order?.discount}% · 折后 {task.receipt.order?.final_price} 分</div>
      </details> : "尚无已核验回执"}</td>
      <td>{["accepted", "needs_review"].includes(task.status) && task.run_id &&
        <button type="button" onClick={() => refreshExternal(task.run_id)}>刷新状态</button>}</td>
    </tr>)}</tbody></table>{!tasks.length && <p className="e2-empty">暂无已批准的调价任务。</p>}</div>
  </section>;
}
