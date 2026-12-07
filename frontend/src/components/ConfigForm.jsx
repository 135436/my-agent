import React, { useEffect } from "react";
import { Form, Input, Select, Switch, Button } from "antd";

export default function ConfigForm({ initial, onSubmit }) {
  const [form] = Form.useForm();
  useEffect(() => {
    if (initial) form.setFieldsValue(initial);
    else form.resetFields();
  }, [initial, form]);

  return (
    <Form
      form={form}
      layout="vertical"
      onFinish={onSubmit}
      initialValues={{
        provider: "openai",
        enabled: true,
        ...(initial || {}),
      }}
    >
      <Form.Item name="id" label="模型ID（新增可留空自动生成）">
        <Input placeholder="如 openai-gpt4o" />
      </Form.Item>
      <Form.Item name="name" label="显示名称" rules={[{ required: true }]}>
        <Input placeholder="如 OpenAI GPT-4o" />
      </Form.Item>
      <Form.Item name="provider" label="提供方" rules={[{ required: true }]}>
        <Select
          options={[
            { label: "OpenAI 兼容", value: "openai" },
            { label: "Anthropic", value: "anthropic" },
          ]}
        />
      </Form.Item>
      <Form.Item name="base_url" label="API Base URL" rules={[{ required: true }]}>
        <Input placeholder="https://api.openai.com/v1" />
      </Form.Item>
      <Form.Item label="模型密钥">
        <div style={{ fontSize: 12, color: "#888", lineHeight: 1.7 }}>
          密钥不保存在服务端。请在左侧「我的 API Key」中填写，仅存于本机浏览器；
          公网部署下服务端即便配置了密钥，也不会被访客请求使用。
        </div>
      </Form.Item>
      <Form.Item name="model" label="模型名称" rules={[{ required: true }]}>
        <Input placeholder="gpt-4o" />
      </Form.Item>
      <Form.Item name="enabled" label="启用" valuePropName="checked">
        <Switch />
      </Form.Item>
      <Button type="primary" htmlType="submit" block>
        保存
      </Button>
    </Form>
  );
}
