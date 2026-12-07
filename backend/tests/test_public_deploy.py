"""
公网发布相关测试：访问口令、密钥脱敏、管理员令牌、限流、访客自填 Key 解析、静态托管。

运行：python tests/test_public_deploy.py
说明：通过环境变量控制被测行为，不需要真实模型或联网。
"""
import os
import sys
from pathlib import Path

# 关键：在导入 app 之前设置环境，确保中间件与配置读取到测试值
os.environ["ACCESS_CODE"] = "test-code-123"
os.environ["ADMIN_TOKEN"] = "admin-token-456"
os.environ["ALLOW_SERVER_KEY"] = "false"
os.environ["RATE_LIMIT_PER_MIN"] = "0"

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))

from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.main import app  # noqa: E402
from app.config import get_model  # noqa: E402
from app.routers.chat import _allow_server_key  # noqa: E402
from app.routers.config import _masked  # noqa: E402

PASS = 0
FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {msg}")
    else:
        FAIL += 1
        print(f"  FAIL  {msg}")


def test_token_roundtrip():
    print("[1] 令牌签发与校验")
    tok = auth.issue_token()
    check(auth.verify_token(tok), "合法令牌通过")
    check(not auth.verify_token(tok + "x"), "篡改签名被拒")
    check(not auth.verify_token(""), "空令牌被拒")
    check(not auth.verify_token("abc"), "格式错误被拒")
    # 伪造过期时间戳
    check(not auth.verify_token("1.deadbeef"), "伪造令牌被拒")


def test_gate_requires_login():
    print("[2] 未登录访问 API 被拦截")
    with TestClient(app) as c:
        r = c.get("/api/models")
        check(r.status_code == 401, f"未登录访问 /api/models -> 401（实际 {r.status_code}）")
        r2 = c.get("/api/health")
        check(r2.status_code == 200, "健康检查免鉴权")
        r3 = c.get("/api/auth/status")
        check(r3.status_code == 200 and r3.json().get("required") is True, "状态接口返回 required=true")
        check(r3.json().get("ok") is False, "未登录时 ok=false")


def test_login_flow():
    print("[3] 口令登录流程")
    with TestClient(app) as c:
        bad = c.post("/api/auth/login", json={"code": "wrong"})
        check(bad.status_code == 401, f"错误口令 -> 401（实际 {bad.status_code}）")
        ok = c.post("/api/auth/login", json={"code": "test-code-123"})
        check(ok.status_code == 200, "正确口令 -> 200")
        check(auth.COOKIE_NAME in c.cookies, "登录后写入 Cookie")
        r = c.get("/api/models")
        check(r.status_code == 200, "登录后可访问 /api/models")
        # 头部方式（供脚本/接口调用）
        with TestClient(app) as c2:
            r2 = c2.get("/api/models", headers={"X-Access-Code": "test-code-123"})
            check(r2.status_code == 200, "X-Access-Code 头同样放行")


def test_key_masking():
    print("[4] 模型列表密钥脱敏")
    with TestClient(app) as c:
        c.post("/api/auth/login", json={"code": "test-code-123"})
        r = c.get("/api/models")
        items = r.json()
        check(isinstance(items, list) and len(items) > 0, "返回模型列表")
        check(all(i.get("api_key", "") == "" for i in items), "响应中 api_key 全部为空")
        check(all("has_key" in i for i in items), "每条都带 has_key 标记")

    # 单元级：有密钥的配置也只输出 has_key
    m = get_model("deepseek-chat")
    if m is not None:
        d = _masked(m.model_copy(update={"api_key": "sk-secret-value"}))
        check(d["api_key"] == "" and d["has_key"] is True, "含密钥配置被脱敏为 has_key=True")


def test_admin_token_required():
    print("[5] 模型写接口需管理员令牌")
    body = {
        "id": "tmp-test",
        "name": "临时测试",
        "provider": "openai",
        "base_url": "https://api.example.com/v1",
        "api_key": "",
        "model": "x",
        "enabled": True,
    }
    with TestClient(app) as c:
        c.post("/api/auth/login", json={"code": "test-code-123"})
        r = c.post("/api/models", json=body)
        check(r.status_code == 403, f"无管理员令牌 -> 403（实际 {r.status_code}）")
        r2 = c.post("/api/models", json=body, headers={"X-Admin-Token": "admin-token-456"})
        check(r2.status_code == 200, "带管理员令牌 -> 200")
        # 清理
        c.delete("/api/models/tmp-test", headers={"X-Admin-Token": "admin-token-456"})
        left = [i["id"] for i in c.get("/api/models").json()]
        check("tmp-test" not in left, "临时模型已清理")


def test_visitor_key_resolution():
    print("[6] 访客 Key 解析策略")
    check(_allow_server_key() is False, "配置口令后默认禁止回落服务端密钥")
    old = os.environ.pop("ACCESS_CODE", None)
    old_allow = os.environ.pop("ALLOW_SERVER_KEY", None)
    check(_allow_server_key() is True, "未配置口令且未显式设置时，本地默认允许服务端密钥")
    os.environ["ACCESS_CODE"] = old or "test-code-123"
    if old_allow is not None:
        os.environ["ALLOW_SERVER_KEY"] = old_allow
    os.environ["ALLOW_SERVER_KEY"] = "true"
    check(_allow_server_key() is True, "ALLOW_SERVER_KEY=true 可显式放开")
    os.environ["ALLOW_SERVER_KEY"] = "false"

    # 无 Key 时对话接口明确报错（而不是静默使用服务端密钥）
    with TestClient(app) as c:
        c.post("/api/auth/login", json={"code": "test-code-123"})
        r = c.post("/api/chat", json={"session_id": "t", "model_id": "deepseek-chat", "message": "hi"})
        check(r.status_code == 400, f"未填 Key -> 400（实际 {r.status_code}）")
        detail = r.json().get("detail", "")
        check("API Key" in detail, "错误信息提示填写自己的 Key")


def test_rate_limit():
    print("[7] 高频接口限流")
    root = auth._hits
    root.clear()
    os.environ["RATE_LIMIT_PER_MIN"] = "2"
    with TestClient(app) as c:
        c.post("/api/auth/login", json={"code": "test-code-123"})
        codes = []
        for _ in range(3):
            r = c.post("/api/chat", json={"session_id": "t", "model_id": "nope", "message": "hi"})
            codes.append(r.status_code)
        check(codes[-1] == 429, f"第 3 次请求触发 429（实际 {codes}）")
    os.environ["RATE_LIMIT_PER_MIN"] = "0"
    root.clear()


def test_static_mount():
    print("[8] 单端口静态托管")
    build = BACKEND.parent / "frontend" / "build" / "index.html"
    with TestClient(app) as c:
        r = c.get("/")
        if build.exists():
            check(r.status_code == 200 and "text/html" in r.headers.get("content-type", ""),
                  "根路径返回前端页面而非 JSON")
        else:
            check(r.status_code == 200, "未构建时根路径返回 JSON 兜底")


def main():
    print("=" * 60)
    print("公网发布改造测试")
    print("=" * 60)
    test_token_roundtrip()
    test_gate_requires_login()
    test_login_flow()
    test_key_masking()
    test_admin_token_required()
    test_visitor_key_resolution()
    test_rate_limit()
    test_static_mount()
    print("-" * 60)
    print(f"通过 {PASS} / 失败 {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
