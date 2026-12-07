"""真实 HTTP 端到端验证：来源管理 CRUD、报告生成(docx/excel/markdown/指定路径)、下载。"""
import json
import shutil
import sys
from pathlib import Path

import httpx

BASE = "http://127.0.0.1:8000"
passed = failed = 0


def check(name, cond, detail=""):
    global passed, failed
    if cond:
        passed += 1; print(f"[PASS] {name}")
    else:
        failed += 1; print(f"[FAIL] {name} {detail}")


c = httpx.Client(base_url=BASE, timeout=30)

# 1. 来源列表
r = c.get("/api/sources")
check("GET /api/sources 200", r.status_code == 200, r.text[:200])
data = r.json()
check("默认来源 >=15", len(data["items"]) >= 15)

# 2. 新增来源
r = c.post("/api/sources", json={
    "id": "e2e_custom", "name": "E2E测试官方源", "domain": "e2e.gov.cn",
    "category": "government", "priority": 77,
})
check("POST /api/sources 新增", r.status_code == 200, r.text[:200])

# 3. URL 命中检查
r = c.get("/api/sources/check", params={"url": "https://www.e2e.gov.cn/policy"})
check("来源识别接口", r.status_code == 200 and r.json()["authority"]["name"] == "E2E测试官方源", r.text[:200])

# 4. 更新偏好
r = c.put("/api/sources/settings", json={"max_site_queries": 4})
check("PUT /api/sources/settings", r.status_code == 200 and r.json()["settings"]["max_site_queries"] == 4, r.text[:200])

# 5. 删除来源
r = c.delete("/api/sources/e2e_custom")
check("DELETE /api/sources", r.status_code == 200, r.text[:200])

# 6. 上传 Excel 建立会话数据集（用夹具）
fixture = Path("tests/fixtures/excel_01_standard.xlsx")
sid = "e2e_report_sid"
with fixture.open("rb") as fh:
    r = c.post("/api/files/upload", data={"session_id": sid},
               files={"files": (fixture.name, fh, "application/octet-stream")})
check("上传 Excel 建数据集", r.status_code == 200 and r.json()["dataset_count"] >= 1, r.text[:200])

sources = [{
    "name": "政策表.xlsx", "kind": "table",
    "text": "层级\t政策名称\n国家级\t测试政策",
    "tables": [{"sheet": "政策", "headers": ["层级", "政策名称"],
                "rows": [["国家级", "测试政策"]], "row_count": 1, "col_count": 2}],
}]
content = "# 测试报告\n\n## 摘要\n官方数据摘要。\n\n- 见 [工信部](https://www.miit.gov.cn/x)\n"
sources_list = [{"title": "工信部政策", "url": "https://www.miit.gov.cn/x", "authority_label": "政府官网", "authoritative": True}]

created = []

# 7. 生成 docx
r = c.post("/api/files/report", json={
    "session_id": sid, "title": "E2E文档报告", "mode": "docx",
    "sources": sources, "content": content, "sources_list": sources_list,
})
check("生成 docx 200", r.status_code == 200, r.text[:300])
if r.status_code == 200:
    j = r.json()
    created.append(Path(j["report"]["file_path"]))
    check("docx 返回 file_name", j.get("file_name", "").endswith(".docx"), j.get("file_name"))
    check("docx 返回 file_path 绝对", Path(j["file_path"]).is_absolute())
    check("docx 有下载链接", bool(j.get("download_url")))

# 8. 生成 excel
r = c.post("/api/files/report", json={
    "session_id": sid, "title": "E2E表格", "mode": "excel", "sources": sources,
})
check("生成 excel 200", r.status_code == 200, r.text[:200])
if r.status_code == 200:
    created.append(Path(r.json()["report"]["file_path"]))
    check("excel 返回文件名", r.json()["file_name"].endswith(".xlsx"))

# 9. 指定保存路径
custom = Path("data/e2e_custom_dir").resolve()
if custom.exists(): shutil.rmtree(custom)
r = c.post("/api/files/report", json={
    "session_id": sid, "title": "E2E指定路径", "mode": "docx",
    "sources": sources, "content": content, "output_dir": str(custom),
})
check("指定路径生成 200", r.status_code == 200, r.text[:200])
if r.status_code == 200:
    j = r.json()
    check("保存到指定目录", Path(j["file_path"]).parent == custom, j["file_path"])
    check("外部路径无下载链接", j.get("download_url") == "", j.get("download_url"))

# 10. 下载 docx（默认 reports 目录那份）
r = c.post("/api/files/report", json={
    "session_id": sid, "title": "E2E下载测试", "mode": "docx",
    "sources": sources, "content": content,
})
if r.status_code == 200:
    dl = r.json().get("download_url")
    created.append(Path(r.json()["report"]["file_path"]))
    if dl:
        rd = c.get(dl)
        check("下载 docx 200", rd.status_code == 200 and len(rd.content) > 1000, f"status={rd.status_code} len={len(rd.content)}")
        check("下载 Content-Type 为 docx", "wordprocessingml" in rd.headers.get("content-type", ""), rd.headers.get("content-type"))

# 11. markdown 兼容
r = c.post("/api/files/report", json={
    "session_id": sid, "title": "E2E-MD", "mode": "markdown", "content": content,
})
check("生成 markdown 200", r.status_code == 200, r.text[:200])
if r.status_code == 200:
    created.append(Path(r.json()["report"]["file_path"]))

# 12. 报告列表含 docx
r = c.get("/api/files/reports")
names = [x["name"] for x in r.json()["items"]]
check("报告列表接口", r.status_code == 200 and any(n.endswith(".docx") for n in names), names[:5])

# 清理生成的报告与自定义目录
for p in created:
    try: p.unlink()
    except Exception: pass
if custom.exists(): shutil.rmtree(custom)

print(f"\nRESULT: passed={passed} failed={failed}")
sys.exit(0 if failed == 0 else 1)
