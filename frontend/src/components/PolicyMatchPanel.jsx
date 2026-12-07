import React from "react";
import { Modal, Button, Input, Select, Tag, Spin, Empty } from "antd";

// 企业政策匹配面板：直接查看 51 条政策的属地/行业/门槛/证据判定
export default function PolicyMatchPanel({
  open, onClose, name, setName, data, busy, filter, setFilter, onSearch,
}) {
  const policies = data?.policies || [];
  const filtered = policies.filter((p) => {
    if (filter === "matched") return !p.结论.startsWith("不适用") && !p.结论.startsWith("已失效");
    if (filter === "all") return true;
    if (filter === "strong") return p.结论.startsWith("强关联");
    if (filter === "eligible") return p.结论.startsWith("符合");
    if (filter === "direction") return p.结论.startsWith("方向相关");
    if (filter === "candidate") return p.结论.startsWith("候选");
    if (filter === "unknown") return p.结论.startsWith("无法判定");
    return true;
  });
  const statusText = (s) => ({ pass: "通过", fail: "不通过", unknown: "无法判定" }[s] || s || "—");
  const summaryLabel = {
    total: "总数", strong: "强关联", eligible: "符合", direction_related: "方向相关",
    candidate: "候选", not_applicable: "不适用", unknown: "无法判定", expired: "已失效",
  };
  const conclusionColor = (c) => {
    if (c.startsWith("强关联")) return "red";
    if (c.startsWith("符合")) return "green";
    if (c.startsWith("方向相关")) return "blue";
    if (c.startsWith("候选")) return "orange";
    if (c.startsWith("不适用")) return "default";
    if (c.startsWith("已失效")) return "default";
    return "default";
  };
  return (
    <Modal
      title="企业政策匹配（数据库 51 条）"
      open={open}
      onCancel={onClose}
      footer={[<Button key="close" onClick={onClose}>关闭</Button>]}
      width={1100}
    >
      <div style={{ display: "flex", gap: 8, marginBottom: 12 }}>
        <Input
          value={name}
          onChange={(e) => setName(e.target.value)}
          onPressEnter={() => onSearch()}
          placeholder="输入企业全称或简称，如：晶能光电 / 晶科能源 / 木林森"
        />
        <Button type="primary" loading={busy} onClick={() => onSearch()}>查询</Button>
        <Select
          value={filter}
          onChange={setFilter}
          style={{ width: 160 }}
          options={[
            { label: "匹配/待核实", value: "matched" },
            { label: "全部结论", value: "all" },
            { label: "强关联", value: "strong" },
            { label: "符合（条件）", value: "eligible" },
            { label: "方向相关", value: "direction" },
            { label: "候选/待核实", value: "candidate" },
            { label: "无法判定", value: "unknown" },
          ]}
        />
      </div>

      {busy && <div style={{ padding: 30, textAlign: "center" }}><Spin tip="正在匹配 51 条政策…" /></div>}

      {!busy && data?.company && (
        <>
          <div style={{ background: "#f7fbff", border: "1px solid #e6f0ff", borderRadius: 6, padding: 10, marginBottom: 10, fontSize: 12, lineHeight: 1.8 }}>
            <b>{data.company.名称}</b>
            <span style={{ marginLeft: 12 }}>{data.company.所属省份} / {data.company.所属城市} / {data.company.所属区县}</span>
            <div>注册地址：{data.company.注册地址 || "未提供"}；联系电话：{data.company.有效手机号 || data.company.更多电话 || "未提供"}；邮箱：{data.company.邮箱 || "未提供"}；官网：{data.company.官网网址 || "未提供"}</div>
            <div>行业标签：{(data.company.行业标签 || []).join("、") || "未识别"}；注册资本：{data.company.注册资本_万元 ?? "未提供"} 万元；年营收：{data.company.年营收_万元 ?? "未提供"} 万元；参保人数：{data.company.参保人数 ?? "未提供"}</div>
            <div>专利数：{data.company.专利数 ?? "未提供"}；高新技术企业：{data.company.高新技术企业 === true ? "是" : data.company.高新技术企业 === false ? "否" : "未查到"}；专精特新：{data.company.专精特新 === true ? "是" : data.company.专精特新 === false ? "否" : "未查到"}；科技型中小企业：{data.company.科技型中小企业 === true ? "是" : data.company.科技型中小企业 === false ? "否" : "未查到"}</div>
            <div style={{ marginTop: 4 }}>
              {Object.entries(data.summary || {}).map(([k, v]) => (
                k === "total" ? null : <Tag key={k} style={{ marginBottom: 4 }}>{summaryLabel[k] || k}: {v}</Tag>
              ))}
            </div>
          </div>

          <div style={{ maxHeight: 480, overflow: "auto", border: "1px solid #f0f0f0", borderRadius: 6 }}>
            <table style={{ borderCollapse: "collapse", width: "100%", fontSize: 12 }}>
              <thead>
                <tr style={{ background: "#fafafa", position: "sticky", top: 0 }}>
                  {["结论", "政策名称", "层级", "状态", "属地", "行业", "门槛", "证据"].map((h) => (
                    <th key={h} style={{ border: "1px solid #f0f0f0", padding: "6px 8px", textAlign: "left", whiteSpace: "nowrap" }}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filtered.map((p, i) => (
                  <tr key={i}>
                    <td style={{ border: "1px solid #f5f5f5", padding: "5px 8px" }}>
                      <Tag color={conclusionColor(p.结论)}>{p.结论}</Tag>
                    </td>
                    <td style={{ border: "1px solid #f5f5f5", padding: "5px 8px", minWidth: 220 }}>
                      {p.原文链接 ? <a href={p.原文链接} target="_blank" rel="noreferrer">{p.政策名称}</a> : p.政策名称}
                    </td>
                    <td style={{ border: "1px solid #f5f5f5", padding: "5px 8px" }}>{p.层级}</td>
                    <td style={{ border: "1px solid #f5f5f5", padding: "5px 8px" }}>{p.政策状态}</td>
                    <td style={{ border: "1px solid #f5f5f5", padding: "5px 8px" }}>{statusText(p.属地?.status)}</td>
                    <td style={{ border: "1px solid #f5f5f5", padding: "5px 8px" }}>{statusText(p.行业?.status)}</td>
                    <td style={{ border: "1px solid #f5f5f5", padding: "5px 8px" }}>{statusText(p.门槛?.status)}</td>
                    <td style={{ border: "1px solid #f5f5f5", padding: "5px 8px" }}>{p.证据?.label || "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div style={{ marginTop: 8, fontSize: 12, color: "#999" }}>
            共 {filtered.length} / {policies.length} 条。门槛/官方名单缺失时显示“无法判定/候选”，不会默认通过。
          </div>
          {data.missing?.length > 0 && (
            <div style={{ marginTop: 8, fontSize: 12, color: "#ad6800" }}>
              数据缺口：{data.missing.join("；")}
            </div>
          )}
        </>
      )}

      {!busy && data?.status === "not_found" && <Empty description="未识别到企业，请换全称或简称" />}
      {!busy && !data && <Empty description="输入企业名称后查询" />}
    </Modal>
  );
}
