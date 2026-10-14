# -*- coding: utf-8 -*-
"""
网页操作面板：GET /panel 页面 + /api/panel/* 接口。

- 一键执行 run_all.py 的各个子命令。任务以子进程运行，同一时间只允许一个。检测到 cron 正在跑 run_all.py 时会拒绝，避免账本重复写入。
- 实时查看执行日志。日志写在 logs/panel_jobs/<id>.log，服务重启后仍可回看。
- 查看观察池、竞价结果、纸面账本、每日统计、看板，以及定时任务日志。

安全：所有 /api/panel/* 接口都要求服务端已配置 API_SECRET_KEY，并且请求带上正确的 X-API-Key。
"""
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

COMMANDS: List[Dict] = [
    dict(cmd="screener", label="盘后选股", schedule="定时 15:40",
         desc="全市场扫描，生成下一交易日的观察池。耗时较长（几分钟到十几分钟）。",
         arg=r"^\d{8}$", arg_hint="日期 YYYYMMDD，可留空",
         warn="选股会大量请求行情接口，耗时较长。"),
    dict(cmd="sniper", label="09:25 竞价打分", schedule="定时 09:24",
         desc="抓取观察池的 09:25 竞价快照并打分。只有在 09:25–09:30 之间跑才有意义。",
         arg=None, arg_hint="",
         warn="不在 09:25–09:30 之间时，抓到的不是当天竞价数据，结果只能用来测试。"),
    dict(cmd="tracker", label="T+1 结算", schedule="定时 16:00",
         desc="按 T 日 VWAP 买入、T+1 收盘卖出结算纸面账本，结束后自动刷新看板。",
         arg=r"^\d{8}$", arg_hint="T 日 YYYYMMDD，可留空", warn=""),
    dict(cmd="archive", label="原始数据存档", schedule="定时 16:20",
         desc="存档当天分钟线。填 backfill 可补存最近 7 个交易日（新浪只保留约 8 天）。",
         arg=r"^(\d{8}|backfill)$", arg_hint="YYYYMMDD 或 backfill，可留空", warn=""),
    dict(cmd="report", label="刷新看板", schedule="结算后自动",
         desc="用现有账本重新生成跟踪看板。", arg=None, arg_hint="", warn=""),
]
_CMD = {c["cmd"]: c for c in COMMANDS}

DATA_KINDS = [
    ("pool", "观察池", ["src/data/pool/watch_pool_*.csv", "src/watch_pool_latest.csv", "src/watch_pool_*_exec_*.csv"]),
    ("sniper", "竞价打分结果", ["src/data/trade/sniper_result_*.csv", "src/sniper_result_*.csv", "src/data/sniper/sniper_result_*.csv"]),
    ("ledger", "纸面账本", ["src/data/trade/paper_trading_ledger.csv"]),
    ("stats", "看板每日统计", ["src/data/report/daily_stats.csv"]),
]

_JOB_ID_RE = re.compile(r"^\d{8}_\d{6}_\d{3}_[a-z]+$")
_LOG_CHUNK = 256 * 1024
_TAIL_BYTES = 2 * 1024 * 1024
_MAX_TABLE_ROWS = 3000
_CODE_COLS = ("代码", "code", "股票代码", "symbol")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _mtime(p: Path) -> str:
    return datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")


def _fmt_dur(sec: float) -> str:
    sec = int(max(sec, 0))
    return f"{sec}s" if sec < 60 else f"{sec // 60}m{sec % 60:02d}s"


def _count_rows(p: Optional[Path]) -> Optional[int]:
    if not p or not p.exists():
        return None
    try:
        with open(p, "rb") as f:
            return max(sum(1 for _ in f) - 1, 0)
    except Exception:
        return None


def _safe_decode(data: bytes):
    """解码 UTF-8，末尾被截断的多字节字符留到下一次再读。"""
    for cut in range(4):
        end = len(data) - cut
        if end < 0:
            break
        try:
            return data[:end].decode("utf-8"), end
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace"), len(data)


def _glob(root: Path, patterns: List[str]) -> List[Path]:
    seen = {}
    for pat in patterns:
        for p in root.glob(pat):
            if p.is_file():
                seen[p.resolve()] = p
    return sorted(seen.values(), key=lambda p: p.stat().st_mtime, reverse=True)


def find_run_all_processes(exclude=()) -> List[Dict]:
    """找出本机正在运行的 run_all.py 进程（例如 cron 触发的），仅 Linux 有效。"""
    out = []
    proc = Path("/proc")
    if not proc.is_dir():
        return out
    me = os.getpid()
    for d in proc.iterdir():
        if not d.name.isdigit():
            continue
        pid = int(d.name)
        if pid == me or pid in exclude:
            continue
        try:
            raw = (d / "cmdline").read_bytes()
        except Exception:
            continue
        parts = [x.decode("utf-8", "replace") for x in raw.split(b"\0") if x]
        idx = next((i for i, x in enumerate(parts) if x.endswith("run_all.py")), None)
        if idx is None:
            continue
        out.append({"pid": pid, "cmd": "run_all.py " + " ".join(parts[idx + 1:idx + 3])})
    return out


class JobManager:
    def __init__(self, root: Path):
        self.root = root
        self.log_dir = root / "logs" / "panel_jobs"
        self.lock = threading.Lock()
        self.jobs: Dict[str, Dict] = {}

    # ---------- 内部 ----------
    @staticmethod
    def _public(job: Dict) -> Dict:
        d = {k: job.get(k) for k in ("id", "cmd", "label", "arg", "started", "ended", "status", "exit_code")}
        if job.get("ended_ts") and job.get("started_ts"):
            d["duration"] = _fmt_dur(job["ended_ts"] - job["started_ts"])
        elif job.get("status") == "running" and job.get("started_ts"):
            d["duration"] = _fmt_dur(time.time() - job["started_ts"]) + "…"
        return d

    def _save_meta(self, job: Dict):
        meta = self._public(job)
        meta.update(started_ts=job.get("started_ts"), ended_ts=job.get("ended_ts"))
        try:
            (self.log_dir / f"{job['id']}.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    def _wait(self, job: Dict, proc: subprocess.Popen, fh):
        code = proc.wait()
        try:
            fh.close()
        except Exception:
            pass
        with self.lock:
            job["exit_code"] = code
            job["ended"] = _now()
            job["ended_ts"] = time.time()
            if job.get("stop_requested"):
                job["status"] = "stopped"
            else:
                job["status"] = "success" if code == 0 else "failed"
            self._save_meta(job)

    # ---------- 对外 ----------
    def running(self) -> Optional[Dict]:
        with self.lock:
            for job in self.jobs.values():
                if job["status"] == "running":
                    return self._public(job)
        return None

    def own_pids(self):
        with self.lock:
            return {j["_proc"].pid for j in self.jobs.values() if j.get("_proc") is not None}

    def start(self, cmd: str, arg: Optional[str]) -> Dict:
        spec = _CMD.get(cmd)
        if not spec:
            raise HTTPException(400, f"未知任务：{cmd}")
        arg = (arg or "").strip() or None
        if arg and not (spec["arg"] and re.match(spec["arg"], arg)):
            raise HTTPException(400, f"参数格式不对：{arg}（{spec['arg_hint'] or '该任务不接受参数'}）")
        with self.lock:
            busy = next((j for j in self.jobs.values() if j["status"] == "running"), None)
            if busy:
                raise HTTPException(409, f"已有任务在运行：{busy['label']}，请等它结束或先停止")
            others = find_run_all_processes(exclude={j["_proc"].pid for j in self.jobs.values() if j.get("_proc")})
            if others:
                raise HTTPException(409, "检测到定时任务正在运行（" + "；".join(o["cmd"] for o in others) + "），请等它结束再执行")
            self.log_dir.mkdir(parents=True, exist_ok=True)
            now = datetime.now()
            jid = now.strftime("%Y%m%d_%H%M%S_") + f"{now.microsecond // 1000:03d}_{cmd}"
            log_path = self.log_dir / f"{jid}.log"
            argv = [sys.executable, "-u", str(self.root / "run_all.py"), cmd] + ([arg] if arg else [])
            fh = open(log_path, "wb")
            fh.write(f"$ python run_all.py {cmd}{' ' + arg if arg else ''}    [{_now()} 网页面板手动执行]\n".encode("utf-8"))
            fh.flush()
            env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            try:
                proc = subprocess.Popen(argv, cwd=str(self.root), stdout=fh, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, env=env, start_new_session=True)
            except Exception as e:
                fh.close()
                raise HTTPException(500, f"启动失败：{e}")
            job = dict(id=jid, cmd=cmd, label=spec["label"], arg=arg, started=_now(), started_ts=time.time(),
                       ended=None, ended_ts=None, status="running", exit_code=None, _proc=proc)
            self.jobs[jid] = job
            self._save_meta(job)
        threading.Thread(target=self._wait, args=(job, proc, fh), daemon=True).start()
        return self._public(job)

    def stop(self, jid: str) -> Dict:
        with self.lock:
            job = self.jobs.get(jid)
            if not job or job["status"] != "running":
                return {"status": "not_running"}
            job["stop_requested"] = True
            proc = job["_proc"]
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            proc.terminate()
        return {"status": "stopping"}

    def status_of(self, jid: str) -> Dict:
        with self.lock:
            job = self.jobs.get(jid)
            if job:
                return self._public(job)
        meta_path = self.log_dir / f"{jid}.json"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            meta = {"id": jid, "status": "unknown"}
        if meta.get("status") == "running":
            meta["status"] = "unknown"  # 服务重启前在跑，结果未知
        return meta

    def list(self, limit: int = 30) -> List[Dict]:
        if not self.log_dir.exists():
            return []
        out = []
        for p in sorted(self.log_dir.glob("*.json"), reverse=True)[:limit]:
            if _JOB_ID_RE.match(p.stem):
                out.append(self.status_of(p.stem))
        return out

    def read_log(self, jid: str, offset: int) -> Dict:
        path = self.log_dir / f"{jid}.log"
        if not path.exists():
            raise HTTPException(404, "日志不存在")
        st = self.status_of(jid)
        size = path.stat().st_size
        if offset < 0 or offset > size:
            offset = 0
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read(_LOG_CHUNK)
        at_eof = offset + len(data) >= size
        if at_eof and st.get("status") != "running":
            text, used = data.decode("utf-8", "replace"), len(data)
        else:
            text, used = _safe_decode(data)
        new_off = offset + used
        return {"text": text, "offset": new_off, "more": new_off < size,
                "status": st.get("status"), "exit_code": st.get("exit_code")}


class RunRequest(BaseModel):
    cmd: str
    arg: Optional[str] = None


def build_panel_router(project_root: Path, auth_dep: Callable, key_configured: Callable[[], bool]) -> APIRouter:
    root = Path(project_root)
    jobs = JobManager(root)
    html_path = Path(__file__).with_name("web_panel.html")

    def _require_key_configured():
        if not key_configured():
            raise HTTPException(503, "面板需要先在服务器 .env 里设置 API_SECRET_KEY 并重启服务（能执行任务的接口不允许无鉴权开放）。")
        return True

    router = APIRouter()

    @router.get("/panel", include_in_schema=False)
    def panel_page():
        return HTMLResponse(html_path.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})

    api = APIRouter(prefix="/api/panel", tags=["网页操作面板"],
                    dependencies=[Depends(_require_key_configured), Depends(auth_dep)])

    def _kind_files(key: str) -> List[Path]:
        for k, _label, pats in DATA_KINDS:
            if k == key:
                return _glob(root, pats)
        return []

    def _data_file(rel: str) -> Path:
        for _k, _label, pats in DATA_KINDS:
            for p in _glob(root, pats):
                if p.relative_to(root).as_posix() == rel:
                    return p
        raise HTTPException(404, "文件不存在或不允许访问")

    def _log_files() -> Dict[str, Path]:
        found = {}
        for d in (root / "logs", root):
            if d.is_dir():
                for p in d.glob("*.log"):
                    found[p.relative_to(root).as_posix()] = p
        return dict(sorted(found.items(), key=lambda kv: kv[1].stat().st_mtime, reverse=True))

    @api.get("/overview")
    def overview():
        run = jobs.running()
        cards = [{"k": "执行状态", "v": f"运行中：{run['label']}" if run else "空闲",
                  "s": f"开始于 {run['started']}" if run else "可以执行任务"}]
        pool = next(iter(_kind_files("pool")), None)
        cards.append({"k": "最新观察池", "v": pool.name if pool else "暂无",
                      "s": f"{_count_rows(pool)} 只 · {_mtime(pool)}" if pool else "执行「盘后选股」生成"})
        sn = next(iter(_kind_files("sniper")), None)
        cards.append({"k": "最新竞价打分", "v": sn.name if sn else "暂无",
                      "s": f"{_count_rows(sn)} 只 · {_mtime(sn)}" if sn else "每个交易日 09:25 生成"})
        ledger = root / "src/data/trade/paper_trading_ledger.csv"
        cards.append({"k": "纸面账本", "v": f"{_count_rows(ledger)} 笔" if ledger.exists() else "暂无",
                      "s": f"更新 {_mtime(ledger)}" if ledger.exists() else "执行「T+1 结算」生成"})
        dash = root / "src/data/report/dashboard.html"
        stats = root / "src/data/report/daily_stats.csv"
        cards.append({"k": "跟踪看板", "v": f"更新 {_mtime(dash)}" if dash.exists() else "未生成",
                      "s": f"已跟踪 {_count_rows(stats)} 个交易日（满 30 天再评估）" if stats.exists() else "执行「刷新看板」生成"})
        raw = root / "src/data/raw"
        nm = len(list((raw / "minute").glob("*.csv.gz")))
        na = len(list((raw / "auction").glob("*.json.gz")))
        cards.append({"k": "原始数据存档", "v": f"分钟线 {nm} 天 · 竞价 {na} 天", "s": "每个交易日 16:20 自动存"})
        cards.append({"k": "服务器时间", "v": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"), "s": ""})
        return {"cards": cards, "commands": COMMANDS, "running": run["id"] if run else None,
                "other_runs": find_run_all_processes(exclude=jobs.own_pids()), "jobs": jobs.list()}

    @api.post("/run")
    def run(req: RunRequest):
        return jobs.start(req.cmd, req.arg)

    @api.get("/jobs")
    def list_jobs():
        return {"jobs": jobs.list()}

    @api.get("/jobs/{jid}/log")
    def job_log(jid: str, offset: int = Query(0, ge=0)):
        if not _JOB_ID_RE.match(jid):
            raise HTTPException(400, "任务 ID 格式无效")
        return jobs.read_log(jid, offset)

    @api.post("/jobs/{jid}/stop")
    def job_stop(jid: str):
        if not _JOB_ID_RE.match(jid):
            raise HTTPException(400, "任务 ID 格式无效")
        return jobs.stop(jid)

    @api.get("/files")
    def files():
        kinds = []
        for k, label, pats in DATA_KINDS:
            kinds.append({"key": k, "label": label, "files": [
                {"path": p.relative_to(root).as_posix(), "name": p.name, "mtime": _mtime(p)} for p in _glob(root, pats)]})
        return {"kinds": kinds}

    @api.get("/table")
    def table(path: str):
        p = _data_file(path)
        try:
            header = pd.read_csv(p, nrows=0).columns
            df = pd.read_csv(p, dtype={c: str for c in _CODE_COLS if c in header})
        except pd.errors.EmptyDataError:
            return {"path": path, "columns": [], "rows": [], "total": 0, "truncated": False}
        except Exception as e:
            raise HTTPException(500, f"读取失败：{e}")
        total = len(df)
        truncated = total > _MAX_TABLE_ROWS
        if truncated:
            df = df.tail(_MAX_TABLE_ROWS)
        df = df.replace([np.inf, -np.inf], np.nan).astype(object)
        df = df.where(pd.notna(df), None)
        return {"path": path, "columns": [str(c) for c in df.columns], "rows": df.values.tolist(),
                "total": total, "truncated": truncated, "mtime": _mtime(p)}

    @api.get("/download")
    def download(path: str):
        p = _data_file(path)
        return FileResponse(p, media_type="text/csv", filename=p.name)

    @api.get("/dashboard")
    def dashboard():
        p = root / "src/data/report/dashboard.html"
        if not p.exists():
            raise HTTPException(404, "看板还没生成，先在「执行」里点「刷新看板」")
        return HTMLResponse(p.read_text(encoding="utf-8"), headers={"X-Updated-At": _mtime(p), "Cache-Control": "no-store"})

    @api.get("/logs")
    def logs():
        return {"logs": [{"name": n, "mtime": _mtime(p), "size": p.stat().st_size} for n, p in _log_files().items()]}

    @api.get("/logs/tail")
    def log_tail(name: str, lines: int = Query(500, ge=1, le=5000)):
        p = _log_files().get(name)
        if not p:
            raise HTTPException(404, "日志不存在")
        size = p.stat().st_size
        with open(p, "rb") as f:
            f.seek(max(0, size - _TAIL_BYTES))
            data = f.read()
        text = "\n".join(data.decode("utf-8", "replace").splitlines()[-lines:])
        return {"name": name, "text": text, "mtime": _mtime(p), "size": size}

    router.include_router(api)
    return router