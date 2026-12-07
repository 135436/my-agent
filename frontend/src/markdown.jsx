import React from "react";

// Markdown 渲染容器的排版样式（浅色主题可读）
export const MD_STYLE = { lineHeight: 1.7, wordBreak: "break-word", fontSize: 14 };

export const MD_COMPONENTS = {
  a: ({ href, children }) => (
    <a href={href} target="_blank" rel="noreferrer" style={{ color: "#1677ff" }}>
      {children}
    </a>
  ),
  // 政策匹配表列很多，加横向滚动，避免撑破聊天气泡
  table: ({ children }) => (
    <div style={{ overflowX: "auto", margin: "10px 0" }}>
      <table style={{ borderCollapse: "collapse", width: "100%", fontSize: 12 }}>
        {children}
      </table>
    </div>
  ),
  th: ({ children }) => (
    <th style={{ border: "1px solid #e5e5e5", background: "#f5f7fa", padding: "6px 8px", textAlign: "left", whiteSpace: "nowrap" }}>
      {children}
    </th>
  ),
  td: ({ children }) => (
    <td style={{ border: "1px solid #f0f0f0", padding: "5px 8px", verticalAlign: "top" }}>
      {children}
    </td>
  ),
};
