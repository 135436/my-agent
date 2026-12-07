# -*- coding: utf-8 -*-
"""
【所属模块】测试 · 文件解析与智能体上下文链路（test_upload_parse_chain）
【文件作用】20 个用例，验证"上传 Excel/文档 → 后端解析 → 传给智能体"的完整链路。
            每个用例在同一进程内（FastAPI TestClient）完成：
              parse_file 解析 → /api/files/upload 上传登记 → /api/chat 捕获模型实际收到的消息，
            直接断言"智能体收到的用户消息里包含文件正文"。
【运行方式】用当前后端同一 Python 环境：python tests/test_upload_parse_chain.py
            （标准库 unittest + FastAPI 自带 TestClient，无需 pytest、无需外部服务。）
【用例清单】
  表格类（12）：用户提供的政策表 + 10 个补充 Excel（错误 dimension 根因、多 sheet、
                大数据、空值、公式/特殊字符、合并单元格、纯表头、宽表、中文产业）+ 1 个 CSV
  文档类（8）：docx 报告、docx 空文档、UTF-8 txt、GBK txt、markdown、json、
              超长文本、特殊字符 markdown
【判定标准】每个用例 PASS 需同时满足：
  1) parse_file 解析出非空内容（表格行 或 文本）且无解析错误；
  2) 上传接口成功登记数据集，服务端解析出预期内容量；
  3) /api/chat 交给 run_agent 的模型中，用户消息正文包含该文件的关键内容
     （即智能体真正读到了文件）。
"""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient

from app.main import app
from app.services import file_service as fs

FIXTURES = HERE / "fixtures"
USER_XLSX = Path(r"C:\Users\HUAWEI\Desktop\表1_江西光电产业政策汇总(国家省市).xlsx")


class ChainMixin:
    """公共断言：解析 + 上传登记 + 捕获 /api/chat 传给模型的真实消息。"""

    def _upload(self, client, path, sid):
        with path.open("rb") as fh:
            resp = client.post(
                "/api/files/upload",
                data={"session_id": sid},
                files={"files": (path.name, fh, "application/octet-stream")},
            )
        self.assertEqual(resp.status_code, 200, f"上传 HTTP 失败：{resp.status_code}")
        return resp.json()

    def _capture_chat(self, client, sid, question="请总结这个文件", file_ids=None):
        """patch 模型与 run_agent，返回 '/api/chat' 实际交给模型的用户消息正文。"""
        captured = {}

        def fake_get_model(model_id):
            return SimpleNamespace(
                id=model_id, name="test", provider="openai",
                base_url="http://localhost", api_key="test-key",
                model="test-model", enabled=True,
            )

        async def fake_run_agent(messages, cfg, enable_web=True, mode=None, search_api_key=None):
            # 必须做快照：chat 路由的 finally 会在流结束后把 user content 恢复成原文，
            # 只存引用会得到恢复后的内容，无法反映模型实际读到的拼接版。
            captured["messages"] = [dict(m) for m in messages]
            yield "event: done\ndata: {}\n\n"

        with patch("app.routers.chat.get_model", fake_get_model), \
             patch("app.routers.chat.run_agent", fake_run_agent):
            resp = client.post(
                "/api/chat",
                json={
                    "session_id": sid,
                    "model_id": "test-model",
                    "message": question,
                    "enable_web": False,
                    "mode": "chat",
                    # 新契约：只注入本次消息显式引用的文件，避免旧附件污染后续对话
                    **({"file_ids": file_ids} if file_ids else {}),
                },
            )
        self.assertEqual(resp.status_code, 200, f"chat HTTP 失败：{resp.status_code}")
        self.assertIn("messages", captured, "run_agent 未被调用")
        user_msgs = [m for m in captured["messages"] if m.get("role") == "user"]
        self.assertTrue(user_msgs, "模型未收到任何用户消息")
        return user_msgs[-1].get("content", "")

    def run_case(self, path, *, expect_kind=None, min_rows=0, min_text=0,
                 model_must_contain=None, parsed_must_contain=None,
                 expect_tables=None):
        self.assertTrue(path.exists(), f"文件不存在：{path}")
        raw = path.read_bytes()
        sid = f"tc_{self._testMethodName}"

        # 1) 直接解析
        parsed = fs.parse_file(raw, path.name)
        n_rows = sum(t.get("row_count", 0) for t in parsed.get("tables", []))
        text = parsed.get("text", "")
        self.assertFalse(parsed.get("parse_error"), f"解析报错：{parsed.get('parse_error')}")
        self.assertTrue(
            n_rows >= min_rows or len(text) >= min_text,
            f"解析内容不足：rows={n_rows}, text_len={len(text)}",
        )
        if expect_kind:
            self.assertEqual(parsed["kind"], expect_kind,
                             f"kind 不符：{parsed['kind']} != {expect_kind}")
        if expect_tables is not None:
            self.assertEqual(len(parsed.get("tables", [])), expect_tables)
        if parsed_must_contain:
            haystack = text or json.dumps(parsed.get("tables", []), ensure_ascii=False)
            self.assertIn(parsed_must_contain, haystack,
                          f"解析正文缺少关键字：{parsed_must_contain}")

        # 2) 上传登记
        client = TestClient(app)
        result = self._upload(client, path, sid)
        self.assertEqual(result.get("dataset_count"), 1, f"上传未登记数据集：{result}")
        up = result["files"][0]
        self.assertTrue(up.get("ok"), f"上传失败：{up}")
        self.assertFalse(up.get("parse_error"), f"服务端解析报错：{up.get('parse_error')}")
        self.assertGreaterEqual(
            up.get("row_count", 0), min_rows,
            f"服务端解析行数不足：{up.get('row_count')} < {min_rows}",
        )

        # 3) 智能体实际收到（核心）
        model_message = self._capture_chat(client, sid, file_ids=[up["file_id"]])
        self.assertIn("用户随消息发送的附件内容", model_message, "模型消息缺少附件区块")
        self.assertIn(path.name, model_message, "模型消息缺少文件名")
        keywords = model_must_contain or parsed_must_contain
        if keywords:
            self.assertIn(keywords, model_message,
                          f"智能体未收到文件关键内容：{keywords}")

        fs.drop_dataset(sid)
        return parsed


class TestExcelChain(ChainMixin, unittest.TestCase):
    """表格类 12 个用例。"""

    def test_01_user_policy_table_bad_dimension(self):
        """用例1（用户基准）：dimension 错误的多行政策表，必须解析出全部行并进入模型。"""
        parsed = self.run_case(
            USER_XLSX, expect_kind="table", min_rows=15,
            parsed_must_contain="政策文件名称",
            model_must_contain="中华人民共和国国民经济和社会发展第十四个五年规划",
        )
        self.assertEqual(
            parsed["tables"][0]["headers"],
            ["层级", "政策文件名称", "发布时间/单位", "与光电产业相关要点"],
        )

    def test_02_standard_excel(self):
        self.run_case(FIXTURES / "excel_01_standard.xlsx", expect_kind="table", min_rows=50,
                      model_must_contain="订单号")

    def test_03_multisheet_excel(self):
        self.run_case(FIXTURES / "excel_02_multisheet.xlsx", expect_kind="table", min_rows=4,
                      expect_tables=2, model_must_contain="华东")

    def test_04_large_excel(self):
        self.run_case(FIXTURES / "excel_03_large.xlsx", expect_kind="table", min_rows=1000,
                      model_must_contain="序号")

    def test_05_nulls_excel(self):
        self.run_case(FIXTURES / "excel_04_nulls.xlsx", expect_kind="table", min_rows=3,
                      model_must_contain="张三")

    def test_06_special_excel(self):
        """公式单元格在 data_only=True 下读为空是 openpyxl 正常行为；
           验证其他特殊文本（含引号、换行）能完整进入模型。"""
        self.run_case(FIXTURES / "excel_05_special.xlsx", expect_kind="table", min_rows=2,
                      model_must_contain="小计")

    def test_07_merged_excel(self):
        self.run_case(FIXTURES / "excel_06_merged.xlsx", expect_kind="table", min_rows=2,
                      model_must_contain="研发中心")

    def test_08_header_only_excel(self):
        """纯表头：无数据行，但表头必须进入模型。"""
        self.run_case(FIXTURES / "excel_07_header_only.xlsx", min_text=10,
                      model_must_contain="字段A")

    def test_09_wide_excel(self):
        parsed = self.run_case(FIXTURES / "excel_08_wide.xlsx", expect_kind="table", min_rows=1,
                               model_must_contain="列30")
        self.assertEqual(parsed["tables"][0]["col_count"], 30)

    def test_10_cn_industry_excel(self):
        self.run_case(FIXTURES / "excel_09_cn_industry.xlsx", expect_kind="table", min_rows=3,
                      model_must_contain="三安光电")

    def test_11_bad_dimension_excel(self):
        """根因回归：人工篡改 dimension=A1 的表格，必须解析出全部 30 行并进入模型。"""
        self.run_case(FIXTURES / "excel_10_bad_dimension.xlsx", expect_kind="table", min_rows=30,
                      model_must_contain="项目30")

    def test_12_csv(self):
        self.run_case(FIXTURES / "doc_11_utf8.csv", expect_kind="table", min_rows=2,
                      model_must_contain="UTF-8")


class TestDocumentChain(ChainMixin, unittest.TestCase):
    """文档类 8 个用例。"""

    def test_13_docx_with_table(self):
        parsed = self.run_case(FIXTURES / "doc_12_report.docx", min_text=20,
                               model_must_contain="季度分析报告")
        self.assertGreaterEqual(len(parsed.get("tables", [])), 1, "docx 表格应被解析")

    def test_14_docx_empty(self):
        """空 docx：无正文属预期，但上传/注入流程不得报错，文件名应进入模型。"""
        sid = "tc_test_14_docx_empty"
        client = TestClient(app)
        result = self._upload(client, FIXTURES / "doc_13_empty.docx", sid)
        self.assertTrue(result["files"][0].get("ok"), "空 docx 上传不应失败")
        # 空文档无正文，注入文本只有文件头；断言附件区块与文件名即可
        injected = fs.format_dataset_for_chat(sid)
        self.assertIn("doc_13_empty.docx", injected)
        msg = self._capture_chat(client, sid, file_ids=[result["files"][0]["file_id"]])
        self.assertIn("doc_13_empty.docx", msg)
        fs.drop_dataset(sid)

    def test_15_utf8_txt(self):
        self.run_case(FIXTURES / "doc_14_utf8.txt", expect_kind="text", min_text=10,
                      model_must_contain="UTF-8 编码")

    def test_16_gbk_txt(self):
        self.run_case(FIXTURES / "doc_15_gbk.txt", expect_kind="text", min_text=10,
                      model_must_contain="GBK 编码")

    def test_17_markdown(self):
        self.run_case(FIXTURES / "doc_16_notes.md", expect_kind="text", min_text=10,
                      model_must_contain="会议纪要")

    def test_18_json(self):
        self.run_case(FIXTURES / "doc_17_data.json", expect_kind="text", min_text=10,
                      model_must_contain="中文说明")

    def test_19_long_text(self):
        self.run_case(FIXTURES / "doc_18_long.txt", expect_kind="text", min_text=1000,
                      model_must_contain="长文本")

    def test_20_special_markdown(self):
        self.run_case(FIXTURES / "doc_19_special.md", expect_kind="text", min_text=10,
                      model_must_contain="¥100")


if __name__ == "__main__":
    unittest.main(verbosity=2)
