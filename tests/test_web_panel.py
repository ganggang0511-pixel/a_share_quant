# -*- coding: utf-8 -*-
"""网页操作面板 (/panel) 测试：鉴权、任务执行与日志、数据表、文件访问白名单。"""
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Header
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src import web_panel  # noqa: E402

KEY = "test-key-123"


def _make(tmp_path, key=KEY):
    (tmp_path / "src/data/pool").mkdir(parents=True)
    (tmp_path / "src/data/trade").mkdir(parents=True)
    (tmp_path / "src/data/report").mkdir(parents=True)
    (tmp_path / "logs").mkdir()
    (tmp_path / "src/data/pool/watch_pool_20261012.csv").write_text(
        "代码,名称,评分\n000001,平安银行,80.5\n300308,中际旭创,70\n", encoding="utf-8")
    (tmp_path / "src/data/trade/paper_trading_ledger.csv").write_text(
        "代码,净收益%\n000001,1.5\n300308,-2.25\n", encoding="utf-8")
    (tmp_path / "src/data/report/dashboard.html").write_text("<h1>看板</h1>", encoding="utf-8")
    (tmp_path / "logs/sniper_cron.log").write_text("line1\nline2\n竞价快照：有效 25/25\n", encoding="utf-8")
    (tmp_path / ".env").write_text("API_SECRET_KEY=secret\n", encoding="utf-8")
    # 假的 run_all.py：打印参数，支持 sleep 用于测试停止
    (tmp_path / "run_all.py").write_text(
        "import sys,time\nprint('开始', sys.argv[1:], flush=True)\n"
        "if len(sys.argv)>2 and sys.argv[2]=='20990101':\n    time.sleep(30)\n"
        "if len(sys.argv)>2 and sys.argv[2]=='20000101':\n    sys.exit(3)\nprint('完成')\n",
        encoding="utf-8")

    def auth(x_api_key: str = Header(None)):
        if key and x_api_key != key:
            raise HTTPException(401, "bad key")
        return True

    app = FastAPI()
    app.include_router(web_panel.build_panel_router(tmp_path, auth, lambda: bool(key)))
    return TestClient(app)


H = {"X-API-Key": KEY}


def _wait(c, jid, timeout=15):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = c.get(f"/api/panel/jobs/{jid}/log", headers=H).json()
        if r["status"] != "running":
            return r
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def test_page_served_without_key(tmp_path):
    c = _make(tmp_path)
    r = c.get("/panel")
    assert r.status_code == 200 and "操作面板" in r.text


def test_api_requires_key(tmp_path):
    c = _make(tmp_path)
    assert c.get("/api/panel/overview").status_code == 401
    assert c.get("/api/panel/overview", headers={"X-API-Key": "wrong"}).status_code == 401
    assert c.get("/api/panel/overview", headers=H).status_code == 200


def test_api_disabled_when_no_key_configured(tmp_path):
    c = _make(tmp_path, key="")
    r = c.post("/api/panel/run", json={"cmd": "report"})
    assert r.status_code == 503


def test_run_job_and_log(tmp_path):
    c = _make(tmp_path)
    r = c.post("/api/panel/run", json={"cmd": "tracker", "arg": "20261012"}, headers=H)
    assert r.status_code == 200, r.text
    jid = r.json()["id"]
    _wait(c, jid)
    full = c.get(f"/api/panel/jobs/{jid}/log?offset=0", headers=H).json()
    assert full["status"] == "success" and full["exit_code"] == 0
    assert "tracker" in full["text"] and "20261012" in full["text"] and "完成" in full["text"]
    # 增量读取：从末尾 offset 开始应为空
    again = c.get(f"/api/panel/jobs/{jid}/log?offset={full['offset']}", headers=H).json()
    assert again["text"] == ""
    jobs = c.get("/api/panel/jobs", headers=H).json()["jobs"]
    assert jobs[0]["id"] == jid and jobs[0]["status"] == "success"


def test_failed_job_status(tmp_path):
    c = _make(tmp_path)
    jid = c.post("/api/panel/run", json={"cmd": "tracker", "arg": "20000101"}, headers=H).json()["id"]
    r = _wait(c, jid)
    assert r["status"] == "failed" and r["exit_code"] == 3


def test_single_job_lock_and_stop(tmp_path):
    c = _make(tmp_path)
    jid = c.post("/api/panel/run", json={"cmd": "tracker", "arg": "20990101"}, headers=H).json()["id"]
    r2 = c.post("/api/panel/run", json={"cmd": "report"}, headers=H)
    assert r2.status_code == 409
    assert c.get("/api/panel/overview", headers=H).json()["running"] == jid
    assert c.post(f"/api/panel/jobs/{jid}/stop", headers=H).json()["status"] == "stopping"
    assert _wait(c, jid)["status"] == "stopped"


def test_arg_validation(tmp_path):
    c = _make(tmp_path)
    assert c.post("/api/panel/run", json={"cmd": "rm"}, headers=H).status_code == 400
    assert c.post("/api/panel/run", json={"cmd": "tracker", "arg": "2026-10-12"}, headers=H).status_code == 400
    assert c.post("/api/panel/run", json={"cmd": "tracker", "arg": "20261012; rm -rf /"}, headers=H).status_code == 400
    assert c.post("/api/panel/run", json={"cmd": "report", "arg": "x"}, headers=H).status_code == 400
    assert c.get("/api/panel/jobs/../../etc/log", headers=H).status_code in (400, 404)


def test_table_keeps_code_leading_zeros(tmp_path):
    c = _make(tmp_path)
    t = c.get("/api/panel/table?path=src/data/pool/watch_pool_20261012.csv", headers=H).json()
    assert t["columns"] == ["代码", "名称", "评分"]
    assert t["rows"][0][0] == "000001" and t["total"] == 2


def test_file_whitelist(tmp_path):
    c = _make(tmp_path)
    for bad in [".env", "../etc/passwd", "/etc/passwd", "run_all.py", "src/data/pool/../../../.env"]:
        assert c.get("/api/panel/table", params={"path": bad}, headers=H).status_code == 404
        assert c.get("/api/panel/download", params={"path": bad}, headers=H).status_code == 404
    assert c.get("/api/panel/logs/tail", params={"name": "../.env"}, headers=H).status_code == 404
    kinds = {k["key"]: k for k in c.get("/api/panel/files", headers=H).json()["kinds"]}
    assert [f["name"] for f in kinds["pool"]["files"]] == ["watch_pool_20261012.csv"]


def test_logs_and_dashboard(tmp_path):
    c = _make(tmp_path)
    names = [l["name"] for l in c.get("/api/panel/logs", headers=H).json()["logs"]]
    assert "logs/sniper_cron.log" in names
    tail = c.get("/api/panel/logs/tail", params={"name": "logs/sniper_cron.log", "lines": 1}, headers=H).json()
    assert tail["text"] == "竞价快照：有效 25/25"
    assert "看板" in c.get("/api/panel/dashboard", headers=H).text


def test_safe_decode_keeps_partial_utf8():
    data = "竞价".encode("utf-8")
    text, used = web_panel._safe_decode(data[:-1])
    assert text == "竞" and used == 3