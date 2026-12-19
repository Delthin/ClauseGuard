"""Public, single-process ClauseGuard. Deliberately separate from the local API."""

import asyncio
import gzip
import hmac
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .config import PACKAGE_ROOT
from .inputs import SOURCE_BYTES, SOURCE_FILE_BYTES, SOURCE_FILES, load_bundle
from .preparation import prepare_input, save_review
from .projects import DENIED_NAMES, IGNORED
from .reporting import redact_paths, render_report_html

WEB = PACKAGE_ROOT / "online"
FIXTURES = PACKAGE_ROOT / "fixtures"
PROVIDERS = {
    "智谱 · 按量 API": ("https://open.bigmodel.cn/api/paas/v4", "glm-5.3-flash"),
    "智谱 · Coding Plan": (
        "https://open.bigmodel.cn/api/coding/paas/v4",
        "glm-5.3-flash",
    ),
    "通义千问 · 百炼": (
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "qwen-plus",
    ),
    "DeepSeek": ("https://api.deepseek.com/v1", "deepseek-chat"),
}
EXAMPLES = (
    "cn-ledger",
    "eu261",
    "internal-billing",
    "be-invoice",
    "de-withdrawal",
    "de-price",
    "jsonpointer",
    "jsonpatch",
    "robotparser",
)
EXPORTS = {"report.json", "report.html", "changes.patch"}
DAILY = 3
MIB = 1024**2
COOKIE = "cg_visit"


def prepare(payload, root):
    if set(payload) != {"files", "name", "document"}:
        raise ValueError("仅支持静态源码和规范")
    files = payload["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= SOURCE_FILES:
        raise ValueError("请缩小源码范围，最多 12000 个文件")
    protected, dirs = [], set()
    for item in files:
        name = item["path"]
        path = Path(name)
        if (
            not path.parts
            or path.as_posix() != name
            or path.is_absolute()
            or name.strip() != name
            or any(p.startswith(".") or p.lower() in IGNORED for p in path.parts)
            or path.name.lower() in DENIED_NAMES
            or name == "standard.json"
            or re.search(
                r"secret|credential|private[-_]key|[.](pem|key|p12|pfx)$",
                path.name,
                re.IGNORECASE,
            )
        ):
            raise ValueError("请排除隐藏目录、依赖、密钥文件或保留路径：" + name[:160])
        dirs.update(path.parents)
        if len(dirs) + len(files) > 31000:
            raise ValueError("目录过多，请选择项目子目录")
        if re.search(
            r"(^|/)(tests?[^/]*[.]py|tests?/)|[._-](test|spec)[.]|_test[.]go$",
            name,
            re.IGNORECASE,
        ):
            protected.append(name)
    doc = {k: payload["document"][k] for k in ("title", "version", "text")}
    bundle, review = prepare_input(
        {
            "profile": "source-review",
            "files": files,
            "name": payload["name"],
            "requirements_document": doc,
        },
        root,
        protected_tests=protected,
    )
    requirements = bundle["standard"]["review_requirements"]
    return {
        "case": bundle["case"]["id"],
        "digest": review["digest"],
        "count": len(files),
        "clauses": [
            {k: r[k] for k in ("id", "title", "line_start", "line_end")}
            for r in requirements
        ],
    }


async def child(root, module, data, timeout, *, capture=False):
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-m",
        "clauseguard." + module,
        cwd=root,
        env={
            "PATH": os.defpath,
            "HOME": str(root),
            "TMPDIR": str(root),
            "LANG": "C.UTF-8",
        },
        stdin=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE if capture else asyncio.subprocess.DEVNULL,
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(data), timeout)
        return proc.returncode, stdout
    finally:
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


@dataclass
class Ticket:
    folder: tempfile.TemporaryDirectory
    digest: str
    case: str
    state: str = "prepared"
    expires: float = field(default_factory=lambda: time.monotonic() + 900)
    request: dict = field(default_factory=dict, repr=False)
    error: str = ""
    task: asyncio.Task | None = None

    @property
    def root(self):
        return Path(self.folder.name)


async def run(ticket):
    root = ticket.root
    request = ticket.request
    ticket.request = {}
    try:
        code, _ = await child(root, "public_worker", json.dumps(request).encode(), 1950)
        if code == 0 or code == 43:
            for name in EXPORTS:
                (root / "result" / name).replace(root / name)
        if code:
            ticket.error = {
                41: "模型鉴权失败，请核对 Key、服务类型及可用模型。",
                42: "模型服务限流或额度不足。",
                43: "审查未完成，已保留本次的部分证据，请查看报告。",
            }.get(code, "运行进程未能完成，请检查输入范围及模型配置。")
    except TimeoutError:
        ticket.error = "审查超时，请聚焦相关模块或章节。"
    except (OSError, ValueError):
        ticket.error = "运行中断，未生成可交付的报告。"
    finally:
        request.clear()
        for path in root.iterdir():
            if path.name in EXPORTS or path.name == "progress.json":
                continue
            if path.is_dir() and not path.is_symlink():
                await asyncio.to_thread(shutil.rmtree, path)
            else:
                path.unlink()
    ticket.state = "failed" if ticket.error else "done"
    ticket.expires = time.monotonic() + 3600


class Queue:
    def __init__(self, root):
        self.root = root
        self.tickets = {}
        self.line = deque()
        self.ready = asyncio.Event()
        self.busy = set()
        self.upload = asyncio.Semaphore(1)
        self.db = sqlite3.connect(root / "quota.sqlite3")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS visits (day INTEGER, tag TEXT, runs INTEGER, PRIMARY KEY(day,tag))"
        )
        self.db.execute("CREATE TABLE IF NOT EXISTS salt (value BLOB)")
        if not self.db.execute("SELECT 1 FROM salt").fetchone():
            self.db.execute("INSERT INTO salt VALUES (?)", (secrets.token_bytes(),))
        self.salt = self.db.execute("SELECT value FROM salt").fetchone()[0]
        self.db.commit()

    def quota(self, visitor, address, key=None):
        day = int((time.time() + 8 * 3600) // 86400)
        remaining = DAILY
        with self.db:
            self.db.execute("DELETE FROM visits WHERE day < ?", (day,))
            limits = [("visitor:" + visitor, DAILY), ("net:" + address, DAILY * 10)]
            if key:
                limits.append(("model:" + key, DAILY))
            for value, limit in limits:
                tag = hmac.digest(self.salt, f"{day}:{value}".encode(), "sha256").hex()
                row = self.db.execute(
                    "SELECT runs FROM visits WHERE day=? AND tag=?", (day, tag)
                ).fetchone()
                remaining = min(remaining, limit - (row[0] if row else 0))
                if key:
                    if remaining <= 0:
                        raise HTTPException(
                            429, "此浏览器、测试 Key 或当前网络的今日运行次数已用完。"
                        )
                    self.db.execute(
                        "INSERT INTO visits VALUES (?,?,1) ON CONFLICT(day,tag) DO UPDATE SET runs=runs+1",
                        (day, tag),
                    )
        return remaining

    async def drop(self, owner):
        ticket = self.tickets.pop(owner, None)
        if not ticket:
            return
        if owner in self.line:
            self.line.remove(owner)
        ticket.request.clear()
        if ticket.task and not ticket.task.done():
            ticket.task.cancel()
            await asyncio.gather(ticket.task, return_exceptions=True)
        await asyncio.to_thread(ticket.folder.cleanup)

    async def consume(self):
        while True:
            await self.ready.wait()
            if not self.line:
                self.ready.clear()
                continue
            owner = self.line.popleft()
            ticket = self.tickets[owner]
            ticket.state = "running"
            ticket.task = asyncio.create_task(run(ticket))
            await asyncio.gather(ticket.task, return_exceptions=True)
            if ticket.state == "running":
                ticket.state, ticket.error = "failed", "审查中断，请重新准备。"
                ticket.expires = time.monotonic() + 3600

    async def expire(self):
        while True:
            await asyncio.sleep(30)
            for owner, item in list(self.tickets.items()):
                if (
                    owner not in self.busy
                    and self.tickets.get(owner) is item
                    and item.state not in ("running", "queued")
                    and time.monotonic() > item.expires
                ):
                    await self.drop(owner)


async def body(request, maximum, *, raw=False):
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > maximum:
            raise HTTPException(413, "内容过大，请选择需要审查的源码或规范章节。")
        data.extend(chunk)
    if raw:
        return bytes(data)
    try:
        parsed = json.loads(data)
        if isinstance(parsed, dict):
            return parsed
    except (ValueError, RecursionError):
        pass
    raise HTTPException(400, "提交内容格式不正确")


def create_app():
    origin = os.environ.get("CG_ORIGIN", "http://127.0.0.1:41780")
    prefix = os.environ.get("CG_PATH", "/")
    ingress = os.environ.get("CG_INGRESS")
    data = Path(os.environ.get("CG_DATA", "outputs/online")).resolve()
    samples = {
        slug: load_bundle(FIXTURES / "showcases" / slug / "bundle.json")
        for slug in EXAMPLES
    }
    paired = {
        item["case_id"]: item["paired"]
        for item in json.loads((WEB / "paired-runs.json").read_bytes())["examples"]
    }

    @asynccontextmanager
    async def lifespan(app):
        data.mkdir(mode=0o700, parents=True, exist_ok=True)
        for stale in data.glob("ticket-*"):
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale)
        app.state.queue = queue = Queue(data)
        workers = [
            asyncio.create_task(queue.consume()),
            asyncio.create_task(queue.expire()),
        ]
        try:
            yield
        finally:
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            for owner in list(queue.tickets):
                await queue.drop(owner)
            queue.db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=[origin.split("://")[1].split(":")[0]]
    )

    @app.middleware("http")
    async def boundary(request, call_next):
        if ingress and request.client.host != ingress:
            return Response(status_code=403)

        if request.method != "GET" and (
            request.headers.get("origin") != origin
            or request.headers.get("x-clauseguard") != "1"
        ):
            return Response(status_code=403)
        visitor = request.cookies.get(COOKIE, "")
        signed = visitor.split(".")[0]
        mac = hmac.digest(app.state.queue.salt, signed.encode(), "sha256").hex()
        fresh = not re.fullmatch(
            "[a-f0-9]{32}[.][a-f0-9]{64}", visitor
        ) or not hmac.compare_digest(visitor, signed + "." + mac)
        if fresh and request.method == "POST":
            return JSONResponse(
                {"detail": "请启用本站 Cookie 后刷新页面。"}, status_code=403
            )
        if fresh:
            signed = secrets.token_hex(16)
            mac = hmac.digest(app.state.queue.salt, signed.encode(), "sha256").hex()
        request.state.owner = signed
        request.state.ip = (
            request.headers.get("x-cg-visitor") if ingress else None
        ) or request.client.host
        response = await call_next(request)
        if fresh and request.url.path == "/api/state":
            response.set_cookie(
                COOKIE,
                signed + "." + mac,
                secure=origin.startswith("https://"),
                httponly=True,
                samesite="strict",
                path=prefix,
                max_age=86400,
            )
        response.headers.update(
            {
                "Cache-Control": "private, no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'; worker-src 'self'; img-src 'self' data:",
            }
        )
        return response

    @app.get("/")
    async def home():
        return FileResponse(WEB / "index.html")

    @app.get("/assets/{name}")
    async def assets(name: str):
        if name in ("app.js", "site.css", "archive.js", "fflate.js", "fflate.LICENSE"):
            return FileResponse(WEB / name)
        if name == "demo.mp4" and os.environ.get("CG_VIDEO"):
            return FileResponse(os.environ["CG_VIDEO"], media_type="video/mp4")
        raise HTTPException(404)

    @app.get("/api/state")
    async def state(request: Request):
        q, owner = app.state.queue, request.state.owner
        ticket = q.tickets.get(owner)
        result = {
            "remaining": q.quota(owner, request.state.ip),
            "daily": DAILY,
            "state": ticket.state if ticket else "idle",
            "video": bool(os.environ.get("CG_VIDEO")),
            "examples": {slug: b["case"]["name"] for slug, b in samples.items()},
            "providers": PROVIDERS,
            "fileLimit": SOURCE_FILE_BYTES,
            "totalLimit": SOURCE_BYTES,
            "countLimit": SOURCE_FILES,
        }
        if ticket:
            result.update(
                digest=ticket.digest,
                error=ticket.error,
                position=q.line.index(owner) + 1 if owner in q.line else 0,
                available=ticket.state in ("done", "failed")
                and (ticket.root / "report.json").exists(),
            )
            with suppress(FileNotFoundError):
                result["events"] = json.loads(
                    (ticket.root / "progress.json").read_bytes()
                )
        return result

    @app.get("/api/examples/{slug}/{name}")
    def example(request: Request, slug: str, name: str):
        if slug not in samples:
            raise HTTPException(404)
        bundle = samples[slug]
        identity = bundle["case"]["id"]
        source = FIXTURES / "recordings" / identity / "report.json"
        if name == "input":
            return {
                "name": bundle["case"]["name"],
                "document": bundle["standard"]["document"],
                "files": [
                    {"path": p, "content": (bundle["root"] / p).read_bytes().decode()}
                    for p in bundle["files"]
                ],
                "paired": paired.get(identity),
            }
        if name not in EXPORTS:
            raise HTTPException(404)
        text = redact_paths(source.read_text(encoding="utf-8"))
        if name == "report.json":
            if "gzip" in request.headers.get("accept-encoding", ""):
                return Response(
                    gzip.compress(text.encode(), compresslevel=3),
                    media_type="application/json",
                    headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
                )
            return Response(text, media_type="application/json")
        report = json.loads(text)
        content = (
            render_report_html(report)
            if name == "report.html"
            else "".join(x["patch"] for x in report["changes"])
        )
        return Response(
            content,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{slug}-{name}"'},
        )

    @app.get("/api/result/{name}")
    async def result(request: Request, name: str):
        ticket = app.state.queue.tickets.get(request.state.owner)
        if (
            name not in EXPORTS
            or not ticket
            or ticket.state not in ("done", "failed")
            or not (ticket.root / name).is_file()
        ):
            raise HTTPException(404)
        return FileResponse(ticket.root / name, filename=name)

    @app.post("/api/clear")
    @app.post("/api/prepare")
    @app.post("/api/start")
    @app.post("/api/pdf")
    async def submit(request: Request):
        action = request.url.path.rsplit("/", 1)[-1]
        q, owner = app.state.queue, request.state.owner
        if owner in q.busy:
            raise HTTPException(409, "正在处理上一次操作")
        q.busy.add(owner)
        try:
            if action == "clear":
                await q.drop(owner)
                return {"ok": True}
            ticket = q.tickets.get(owner)
            if ticket and ticket.state in ("queued", "running"):
                raise HTTPException(409, "请等待当前任务完成")
            if action == "start":
                payload = await body(request, 4096)
                if (
                    not ticket
                    or ticket.state != "prepared"
                    or payload.get("digest") != ticket.digest
                    or payload.get("consent") is not True
                ):
                    raise HTTPException(409, "请重新预览并确认范围。")
                key, provider, model = (
                    payload.get(k) for k in ("key", "provider", "model")
                )
                if (
                    not all(isinstance(v, str) for v in (key, provider, model))
                    or provider not in PROVIDERS
                    or not re.fullmatch("[!-~]{8,1024}", key)
                    or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}", model)
                ):
                    raise HTTPException(400, "请检查服务、模型名称和测试 Key。")
                if len(q.line) >= 12:
                    raise HTTPException(429, "全站队列已满，请稍后再试。")
                save_review(
                    ticket.root / ticket.case,
                    {"digest": ticket.digest, "confirmed": True},
                )
                q.quota(owner, request.state.ip, key=key)
                ticket.request = {
                    "key": key,
                    "model": model,
                    "base": PROVIDERS[provider][0],
                    "digest": ticket.digest,
                    "case": ticket.case,
                }
                ticket.state = "queued"
                q.line.append(owner)
                q.ready.set()
                return {"ok": True}
            if action not in ("prepare", "pdf"):
                raise HTTPException(404)
            if q.upload.locked():
                raise HTTPException(429, "有访客正在上传，请稍后重试。")
            async with q.upload:
                if action == "pdf":
                    pdf = await body(request, 32 * MIB, raw=True)
                    if not pdf.startswith(b"%PDF-"):
                        raise HTTPException(400, "文件不是 PDF")
                    with tempfile.TemporaryDirectory(
                        dir=data, prefix="ticket-"
                    ) as root:
                        code, out = await child(root, "pdf_text", pdf, 18, capture=True)
                    if code:
                        raise HTTPException(400, "无法读取 PDF，请粘贴原文。")
                    return json.loads(out)
                if (len(q.tickets) >= 24 and not ticket) or shutil.disk_usage(
                    data
                ).free < 1024 * MIB:
                    raise HTTPException(429, "暂时没有可用空间，请稍后再试。")
                payload = await body(request, 94 * MIB)
                folder = tempfile.TemporaryDirectory(dir=data, prefix="ticket-")
                try:
                    preview = await asyncio.to_thread(
                        prepare, payload, Path(folder.name)
                    )
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    OSError,
                    AttributeError,
                    RecursionError,
                ) as exc:
                    folder.cleanup()
                    raise HTTPException(
                        400,
                        str(exc)[:220]
                        if isinstance(exc, ValueError)
                        else "文件名冲突、路径过长或格式不正确。",
                    ) from None
                await q.drop(owner)
                q.tickets[owner] = Ticket(folder, preview["digest"], preview["case"])
                return preview
        except TimeoutError:
            raise HTTPException(408, "处理超时，请缩小范围。") from None
        finally:
            q.busy.discard(owner)

    return app
