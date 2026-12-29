import React, { useEffect, useState } from "react";

// 只列本人可见规则；供可选页行级权限与来源撤权的合成验证。
export default function MixedRules({ api, setPageSnapshot, changeToken, accessBlocked,
  pageScenes = [], runScene, pageRuns = [], PageActivity, PageOps, decide, refreshExternal }) {
  const [rules, setRules] = useState([]);
  const [selected, setSelected] = useState(null);
  useEffect(() => {
    let active = true;
    if (accessBlocked) { setRules([]); return () => { active = false; }; }
    api.get("/api/business/rules").then((items) => { if (active) setRules(items); })
      .catch(() => { if (active) setRules([]); });
    return () => { active = false; };
  }, [changeToken, accessBlocked]);
  useEffect(() => { setPageSnapshot(selected ? { object: { type: "pricing_lab.discount_rule", id: selected.id,
    version: selected.version }, draft: {} } : { object: null, draft: {} }); }, [selected, setPageSnapshot]);
  if (accessBlocked) return <div><h2>规则协同列表</h2><p>当前规则的访问已受限制。</p>
    <button type="button" onClick={() => { setRules([]); setSelected(null); }}>返回规则整表</button></div>;
  return <div><h2>规则协同列表</h2><button type="button" onClick={() => setSelected(null)}>查看规则整表</button>
    <PageOps scenes={pageScenes.filter((scene) => selected || scene.requires_object === false)}
      defaultSceneId="pricing_lab.rules_overview" runScene={runScene} />
    <table className="domain-table"><thead><tr><th>渠道</th><th>上限</th><th>操作</th></tr></thead>
      <tbody>{rules.map((rule) => <tr key={rule.id}><td>{rule.channel}</td><td>{rule.ceiling}%</td>
        <td><button type="button" onClick={() => setSelected(rule)}>在本页选中 {rule.channel}</button></td></tr>)}</tbody></table>
    {PageActivity && <PageActivity runs={pageRuns} decide={decide} refreshExternal={refreshExternal} />}
  </div>;
}
