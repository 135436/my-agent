import React from "react";
import { Modal, Button, Input, Select, Switch, Tag, Empty } from "antd";
import { SafetyCertificateOutlined, PlusOutlined, DeleteOutlined } from "@ant-design/icons";

// 权威来源管理弹窗：增删查改政府官网/官方发布/权威媒体来源，配置检索偏好
export default function SourceManager({
  open, onClose, data, busy, form, setForm, editing, setEditing,
  onSubmit, onEdit, onDelete, onChangeSetting, onReset,
}) {
  const items = data.items || [];
  const settings = data.settings || {};
  const categories = data.categories || {};
  const catLabel = (c) => categories[c] || c;

  return (
    <Modal
      title={
        <span><SafetyCertificateOutlined style={{ color: "#1677ff" }} /> 权威来源管理</span>
      }
      open={open}
      onCancel={onClose}
      footer={[
        <Button key="reset" onClick={onReset} style={{ float: "left" }}>恢复默认</Button>,
        <Button key="close" onClick={onClose}>关闭</Button>,
      ]}
      width={760}
    >
      <div style={{ fontSize: 12, color: "#666", marginBottom: 12 }}>
        配置政府官网、官方发布、权威新闻媒体等来源入口；检索时会优先在这些域名中定向查找并标注来源级别，
        避免依赖未经证实的杂乱报道。修改来源需要管理员令牌（在左侧“管理员令牌”处填写）。
      </div>

      {/* 检索偏好 */}
      <div style={{ background: "#f7fbff", border: "1px solid #e6f0ff", borderRadius: 6, padding: 12, marginBottom: 14 }}>
        <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 8 }}>检索偏好</div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: "8px 24px", fontSize: 13 }}>
          <span>
            <Switch size="small" checked={!!settings.prefer_authoritative}
              onChange={(v) => onChangeSetting("prefer_authoritative", v)} /> 优先检索权威来源
          </span>
          <span>
            <Switch size="small" checked={!!settings.authoritative_first}
              onChange={(v) => onChangeSetting("authoritative_first", v)} /> 权威结果排前并标注
          </span>
          <span>
            <Switch size="small" checked={!!settings.strict_official}
              onChange={(v) => onChangeSetting("strict_official", v)} /> 仅采信权威来源（严格）
          </span>
          <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
            定向查询条数
            <Input
              size="small" type="number" min={1} max={8}
              style={{ width: 56 }}
              value={settings.max_site_queries ?? 3}
              onBlur={(e) => onChangeSetting("max_site_queries", Math.max(1, Math.min(8, Number(e.target.value) || 3)))}
              onPressEnter={(e) => onChangeSetting("max_site_queries", Math.max(1, Math.min(8, Number(e.target.value) || 3)))}
            />
          </span>
        </div>
      </div>

      {/* 新增/编辑表单 */}
      <div style={{ border: "1px dashed #d6e4ff", borderRadius: 6, padding: 12, marginBottom: 14 }}>
        <div style={{ fontWeight: 600, fontSize: 13, marginBottom: 8 }}>
          {editing ? "编辑来源" : "新增来源"}
        </div>
        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
          <Input size="small" placeholder="名称（必填）" value={form.name}
            onChange={(e) => setForm({ ...form, name: e.target.value })} />
          <Input size="small" placeholder="域名（必填，如 gov.cn）" value={form.domain}
            onChange={(e) => setForm({ ...form, domain: e.target.value })} />
          <Select size="small" value={form.category}
            onChange={(v) => setForm({ ...form, category: v })}
            options={Object.entries(categories).map(([k, v]) => ({ label: v, value: k }))} />
          <Input size="small" type="number" placeholder="优先级（越大越优先）" value={form.priority}
            onChange={(e) => setForm({ ...form, priority: e.target.value })} />
          <Input size="small" placeholder="入口网址（可选）" value={form.homepage}
            onChange={(e) => setForm({ ...form, homepage: e.target.value })} />
          <Input size="small" placeholder="备注（可选）" value={form.note}
            onChange={(e) => setForm({ ...form, note: e.target.value })} />
        </div>
        <div style={{ marginTop: 8 }}>
          <Button type="primary" size="small" icon={<PlusOutlined />} loading={busy} onClick={onSubmit}>
            {editing ? "保存修改" : "添加来源"}
          </Button>
          {editing && (
            <Button size="small" style={{ marginLeft: 8 }} onClick={() => setEditing(false)}>取消编辑</Button>
          )}
        </div>
      </div>

      {/* 来源列表 */}
      <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 8 }}>
        来源入口（{items.length}）
      </div>
      <div style={{ maxHeight: 320, overflow: "auto" }}>
        {items.map((s) => (
          <div key={s.id} style={{
            display: "flex", alignItems: "center", gap: 8, padding: "6px 8px",
            borderBottom: "1px solid #f0f0f0", fontSize: 12,
          }}>
            <Tag color={s.category === "government" ? "red" : s.category === "official_release" ? "orange" : "blue"}>
              {catLabel(s.category)}
            </Tag>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontWeight: 600 }}>{s.name} {!s.enabled && <Tag>已停用</Tag>}</div>
              <div style={{ color: "#999", wordBreak: "break-all" }}>
                {s.domain} · 优先级 {s.priority}{s.note ? ` · ${s.note}` : ""}
              </div>
            </div>
            <Button size="small" type="link" onClick={() => onEdit(s)}>编辑</Button>
            <Button size="small" type="link" danger icon={<DeleteOutlined />}
              onClick={() => onDelete(s.id)} />
          </div>
        ))}
        {!items.length && <Empty description="暂无来源" />}
      </div>
    </Modal>
  );
}
