import React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Collapse } from "antd";
import { MD_STYLE, MD_COMPONENTS } from "../markdown";

// 网络搜索来源：默认折叠收起，点击后才展开显示详细链接列表
export default function ReferenceCollapse({ text }) {
  const lines = (text || "").split("\n").filter((line) => line.trim());
  const count = lines.filter((line) => /^\s*\d+\./.test(line)).length || lines.length;
  return (
    <Collapse
      ghost
      defaultActiveKey={[]}
      style={{
        marginTop: 10,
        background: "rgba(255,255,255,0.6)",
        border: "1px solid #e8e8e8",
        borderRadius: 6,
      }}
      items={[
        {
          key: "refs",
          label: (
            <span style={{ fontSize: 12, color: "#1677ff" }}>
              📚 参考资料（{count} 条）· 点击展开查看来源
            </span>
          ),
          children: (
            <div style={MD_STYLE}>
              <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                components={MD_COMPONENTS}
              >
                {text}
              </ReactMarkdown>
            </div>
          ),
        },
      ]}
    />
  );
}
