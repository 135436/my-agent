import React, { useState } from "react";

// 信息收集步骤面板：展示智能体在回答前进行的规划 / 搜索 / 抓取，可折叠
export default function InfoCollect({ steps }) {
  const [open, setOpen] = useState(false);
  if (!steps || !steps.length) return null;
  return (
    <div style={{ marginTop: 10, borderTop: "1px dashed #e8e8e8", paddingTop: 8 }}>
      <div
        onClick={() => setOpen((v) => !v)}
        style={{ cursor: "pointer", fontSize: 12, color: "#1677ff", userSelect: "none" }}
      >
        🔍 信息收集（{steps.length} 步） {open ? "▲" : "▼"}
      </div>
      {open && (
        <ul style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: 12, color: "#666", lineHeight: 1.8 }}>
          {steps.map((s, i) => (
            <li key={i}>
              {s.name === "plan" ? (
                <>🧭 规划主题：<b>{s.arguments?.topic}</b></>
              ) : (s.name === "web_search" || s.name === "web_search_retry") ? (
                <>🔎 {s.name === "web_search_retry" ? "换角度补搜" : "搜索"}：<b>{s.arguments?.query}</b></>
              ) : s.name === "local_kb" ? (
                <>📚 命中本地企业/政策知识库</>
              ) : (
                <>📄 抓取：<a href={s.arguments?.url} target="_blank" rel="noreferrer">{s.arguments?.url}</a></>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
