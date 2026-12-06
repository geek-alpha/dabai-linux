"""Harness 运行时核心 —— 「大白」的稳定智能体扩展层。

职责：
1. 统一收集技能（Skill）与插件（Plugin）的工具定义，交给 agent 的 function calling；
2. 统一收集技能/插件注入 system prompt 的提示词片段；
3. 提供稳定工具路由：builtin → 技能 → 插件（未命中即放行给下一层）；
4. 提供健康状态（uptime、工具统计、最近事件）与热重载；
5. 提供通用韧性原语 retry_async（对瞬时错误退避重试）。

技能/插件出现任何加载错误都不会拖垮「大白」：坏条目被标记、
正常条目照常工作，管理页 /api/harness/* 可查看与修复。
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import isnan
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from .skills import SkillRegistry
from .plugins import PluginManager
from .state import StateStore
from .runtime import AgentRuntime
from .tasks import TaskSystem

logger = logging.getLogger("harness.core")

# 韧性重试的默认参数
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF = 1.0
# 退避封顶：attempts 调大时指数会炸到小时级，封在 30s
DEFAULT_BACKOFF_CAP = 30.0

# 可重试的瞬时错误特征（小写子串匹配；鉴权类错误绝不重试）
_TRANSIENT_HINTS = (
    "timeout", "timed out", "connection", "refused", "reset", "closed",
    "unavailable", "server error", "internal server", "bad gateway",
    "rate limit", "too many requests", "temporarily", "try again",
)
_NON_TRANSIENT_HINTS = (
    "authentication", "api key", "invalid_api_key", "unauthorized",
    "forbidden", "not found", "does not support",
    "unsupported", "doesn't support",
)

# 服务端回 5xx 但说的是「你的请求体解析不了」：确定性失败，重发一万次同一结果
_MALFORMED_HINTS = (
    "failed to parse tool call arguments",
    "failed to parse arguments",
    "invalid tool call arguments",
    # 本地 llama.cpp 的 Jinja 聊天模板拒绝非法消息布局（如非首位 system）：
    # 模板在生成 prompt 前就 raise，同一份 messages 永远同一个 500。
    "system message must be at the beginning",
    "jinja exception",
)

# 4xx 里仍值得重试的：请求超时、冲突、限流（对齐 Anthropic SDK 的 _RETRYABLE_4XX）
_RETRYABLE_4XX = frozenset({408, 409, 429})

# 裸数字不能当状态码：「需要 500 积分」「max_tokens 500」都会命中，必须带 HTTP 上下文前缀。
# 5xx 的标准描述文本（service unavailable / internal server error / bad gateway /
# gateway timeout / too many requests）已在 _TRANSIENT_HINTS 里覆盖，这里只补 "HTTP 503" 这类。
_STATUS_HINTS = tuple(
    re.compile(r"(?:http|status|status_code|code|状态码|响应码)[\s:=]{0,3}%d\b" % c)
    for c in (429, 500, 502, 503, 504)
)


class RetryableError(Exception):
    """业务侧主动声明「这次失败值得重试」。

    自定义传输层/中间件/工具抓到瞬时失败、又不想依赖文本匹配时抛它：
    retry_async 照常退避重试，次数耗尽后原样抛给调用方。
    """


def _status_code_of(e: BaseException) -> Optional[int]:
    """尽力从异常上取 HTTP 状态码（httpx / requests / openai 风格都覆盖）。

    只看明确是状态码的字段，不碰 `code`：OSError.errno 也是小整数，
    111（ECONNREFUSED）会被误读成 HTTP 111。
    """
    for attr in ("status_code", "status", "http_status"):
        v = getattr(e, attr, None)
        if isinstance(v, int) and 100 <= v <= 599:
            return v
    resp = getattr(e, "response", None)
    v = getattr(resp, "status_code", None)
    if isinstance(v, int) and 100 <= v <= 599:
        return v
    return None


def _header_of(e: BaseException, name: str) -> Optional[str]:
    """从异常的响应里取一个头（httpx.Headers 大小写不敏感；plain dict 兜一层）。

    取不到返回 None——区分「头不存在」与「头值为空」没有意义，调用方都当没给。
    """
    resp = getattr(e, "response", None)
    hdrs = getattr(resp, "headers", None)
    if hdrs is None:
        return None
    try:
        raw = hdrs.get(name)
    except Exception:
        return None
    if raw is None:
        try:
            for k, v in hdrs.items():
                if str(k).lower() == name.lower():
                    raw = v
                    break
        except Exception:
            return None
    if raw is None:
        return None
    return str(raw).strip()


def _should_retry_header(e: BaseException) -> Optional[bool]:
    """服务端显式表态：`x-should-retry: true/false`（Anthropic 私有头）。

    它比状态码和关键词都准——服务端最清楚这次是不是瞬时故障。返回 None
    表示没表态，交给常规分类器。
    """
    raw = _header_of(e, "x-should-retry")
    if raw is None:
        return None
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return None


def _is_opaque_400(e: BaseException) -> bool:
    """无说明文字的 400：响应体只回请求里的 model 名，没带任何错误说明。

    opencode zen/go 网关偶发这种 400（body = {"model": "deepseek-v4.1-flash"}）。
    2026-09-26 19:59 实测：定时任务《掌柜巡店·每日》首轮调用 13 秒即被判死，
    同一分钟内主对话轮报同一个错，而 20:0x 起同形状请求（curl 探针 + 主链路）
    全部 200 —— 它说的是上游抽风，不是请求有病，所以归入可重试。
    带真消息的 400（网关 {"error":{"message":...}}、渠道参数非法、上下文超长）
    照旧不重试，那些重发一万次还是同一个结果。
    """
    if _status_code_of(e) != 400:
        return False
    body = getattr(e, "body", None)
    if not isinstance(body, dict) or not body:
        return False
    if {"error", "message", "detail"} & set(body):
        return False
    return set(body) <= {"model"}


def _is_malformed_request(e: BaseException) -> bool:
    """5xx，但服务端指的是「这个请求体自己解析不了」——不是抖动，重试无意义。

    2026-11-29：本地 llama.cpp 对历史里被截断的 tool_calls.arguments 回 500
    "Failed to parse tool call arguments as JSON ... missing closing quote"，
    而 retry_decision 把 5xx 一律当可重试，客户端于是重连 37 次、每次都撞同一堵墙，
    用户看到的却是「网络波动」。5xx 里混着这种确定性失败，状态码不足以分类。
    """
    code = _status_code_of(e)
    if code is None or code < 500:
        return False
    msg = (str(e) or "").lower()
    return any(k in msg for k in _MALFORMED_HINTS)


def retry_decision(e: BaseException) -> Optional[bool]:
    """异常本身能确定的「该不该重试」；确定不了返回 None。

    优先级：业务主动声明（RetryableError）→ 服务端 x-should-retry 表态 →
    HTTP 状态码（含「无说明文字的 400」这个网关抽风特例）。三者都没有就只能靠
    文本猜（is_transient_error 的兜底），而猜测不该推翻任何一条明确表态——
    agent.py 的重连分类器靠这个 None 区分「确定不重试」与「猜的」。
    """
    if isinstance(e, RetryableError):
        return True
    override = _should_retry_header(e)
    if override is not None:
        return override
    if isinstance(e, (ConnectionError, TimeoutError, asyncio.TimeoutError)):
        return True
    code = _status_code_of(e)
    if code is not None:
        if _is_opaque_400(e):
            return True
        if 400 <= code < 500:
            return code in _RETRYABLE_4XX
        if _is_malformed_request(e):
            return False
        return code >= 500
    return None


def is_transient_error(e: BaseException) -> bool:
    """判断异常是否属于「瞬时错误」（网络抖动/限流/服务端 5xx）。

    能确定的（业务声明 / 服务端表态 / HTTP 状态码）优先，确定不了才退回
    关键词匹配。
    """
    decision = retry_decision(e)
    if decision is not None:
        return decision
    msg = (str(e) or "").lower()
    if any(k in msg for k in _NON_TRANSIENT_HINTS):
        return False
    if any(k in msg for k in _TRANSIENT_HINTS):
        return True
    return any(p.search(msg) for p in _STATUS_HINTS)


def _parse_http_date(txt: str) -> Optional[datetime]:
    """解析 HTTP-date（RFC 7231 允许的三种格式：IMF-fixdate / RFC 850 / asctime）。"""
    try:
        dt = parsedate_to_datetime(txt)
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:  # HTTP-date 恒为 GMT，无时区的按 UTC 算
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _clamp_retry_after(secs: float) -> Optional[float]:
    """Retry-After 归一：非正值/NaN → None（退回指数退避），超大值封顶。

    ≤0 必须退回指数退避而不是照睡 0：服务端回 `Retry-After: 0`（或负数、已过期的
    HTTP-date）时睡 0 秒就是热循环，而热循环正是被限流时最不该做的动作。
    Anthropic SDK 同样只在 `retry_after > 0` 时采用它（_base_client.py:821）。
    """
    if isnan(secs) or secs <= 0:
        return None
    return min(secs, DEFAULT_BACKOFF_CAP)


def _retry_after_of(e: BaseException) -> Optional[float]:
    """服务端给了 Retry-After 就听它的（毫秒头 / 秒数 / HTTP-date，封顶）。

    三种形式按精度从高到低认：非标准 `retry-after-ms`（毫秒，Anthropic SDK 优先
    认它，比整数秒的 retry-after 精确）→ delta-seconds（"30"）→ HTTP-date
    （"Wed, 21 Oct 2015 07:28:00 GMT"）。只认秒数时，带日期的响应会静默退回指数
    退避（~1s）——服务端要求等 30s、我们 1s 后重撞，等于把限流又加重一次。

    返回 None = 没有可用的 Retry-After，调用方退回指数退避。
    """
    ms = _header_of(e, "retry-after-ms")
    if ms is not None:
        try:
            return _clamp_retry_after(float(ms) / 1000.0)
        except (TypeError, ValueError):
            pass  # 毫秒头坏了就往下试秒数头，别整个放弃
    raw = _header_of(e, "retry-after")
    if raw is None:
        return None
    try:
        secs = float(raw)
    except (TypeError, ValueError):
        dt = _parse_http_date(raw)
        if dt is None:
            return None
        secs = (dt - datetime.now(timezone.utc)).total_seconds()
    return _clamp_retry_after(secs)


def backoff_delay(
    attempt: int,
    *,
    base: float = DEFAULT_BACKOFF,
    cap: float = DEFAULT_BACKOFF_CAP,
    max_exp: int = 10,
    jitter: bool = True,
    retry_after: Optional[float] = None,
) -> float:
    """指数退避 + 抖动（纯函数，attempt 从 1 起）。

    - 抖动乘在封顶之前：min(cap, base*2^n*jitter)，否则 1.2 倍能顶穿 cap
      （实测 attempts=12/backoff=10 时 35.1s > 30s 封顶）。
    - 服务端给了 retry_after 就听它的（同样封顶，不叠抖动）。非正值一律退回指数
      退避：服务端回 0 时照睡 0 秒就是热循环（对齐 Anthropic SDK 的
      `retry_after > 0` 判断）。
    """
    if retry_after is not None and retry_after > 0:
        return min(retry_after, cap)
    delay = base * (2 ** min(attempt - 1, max_exp))
    if jitter:
        delay *= random.uniform(0.8, 1.2)
    return min(cap, delay)


async def retry_async(coro_factory: Callable[[], Awaitable[Any]],
                      attempts: int = DEFAULT_MAX_ATTEMPTS,
                      backoff: float = DEFAULT_BACKOFF,
                      on_retry: Optional[Callable[[int, BaseException], None]] = None) -> Any:
    """对可等待的调用做退避重试（仅瞬时错误）。

    coro_factory 必须返回新的 coroutine（每次重试都重新创建请求，
    避免复用已被消费过的 stream/response）。

    用法：
        result = await retry_async(lambda: client.chat.completions.create(...))
    """
    last_exc: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            return await coro_factory()
        except Exception as e:  # noqa: BLE001 —— 需要捕捉一切以便分类
            last_exc = e
            if attempt >= attempts or not is_transient_error(e):
                raise
            delay = backoff_delay(
                attempt,
                base=backoff,
                retry_after=_retry_after_of(e),
            )
            if on_retry:
                try:
                    on_retry(attempt, e)
                except Exception:
                    pass
            logger.warning("瞬时错误，%.1fs 后第 %d/%d 次重试: %s",
                           delay, attempt + 1, attempts, e)
            await asyncio.sleep(delay)
    raise last_exc  # pragma: no cover


# 内置 skill_help 工具：渐进式披露的「按需拉取说明书」入口。
# 渐进披露开启时，on_demand 技能只注入一句话摘要，模型需要时调用本工具
# 获取该技能的完整使用说明（SKILL.md 或 prompt + 工具参数）。
SKILL_HELP_TOOL = {
    "type": "function",
    "function": {
        "name": "skill_help",
        "description": ("获取某个技能（Skill）的完整使用说明书。当用户需求涉及某技能、"
                         "或你想调用它的工具但不确定用法、参数或边界时，先调用本工具读取说明书，再执行对应工具。"),
        "parameters": {
            "type": "object",
            "properties": {
                "skill_name": {
                    "type": "string",
                    "description": "技能名，如 filesys、weather、image_gen（以 system prompt 中的技能摘要为准）。",
                }
            },
            "required": ["skill_name"]
        }
    }
}

# 内置 skill_find 工具：技能规模上来后，system prompt 不再全量罗列技能名，
# 模型先用本工具按关键词检索候选，再 skill_help 加载。纯本地打分，不依赖外部服务。
SKILL_FIND_TOOL = {
    "type": "function",
    "function": {
        "name": "skill_find",
        "description": ("按关键词检索技能（Skill）。技能很多时 system prompt 只给能力域摘要，"
                        "先在这里按技能名/用途/工具名找候选，再 skill_help 加载。"
                        "拿不准某项能力由谁提供时也可以先用它找。"),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "要找的能力或关键词，如「改代码」「发飞书」「下载视频」。",
                },
                "limit": {
                    "type": "integer",
                    "description": "最多返回几个技能（默认 5，上限 20）。",
                },
            },
            "required": ["query"]
        }
    }
}

# 内置 context_read 工具：常驻状态段的「按需读全文」入口（与 skill_help 同构）。
# 长期事业/经验库/信条/联邦来信四段不再把截断正文每轮常驻，只留一行摘要；
# 要看具体判据/命令时按需拉。渲染在 harness/self_state.py（只读，不写台账）。
CONTEXT_READ_TOOL = {
    "type": "function",
    "function": {
        "name": "context_read",
        "description": ("按需读取跨会话状态段的全文（system prompt 里只有一行摘要）："
                        "long_horizon=长期事业台账（可带项目 id）、lessons=经验库索引"
                        "（可带序号或 hash 前缀取单条全文）、conviction=信条与拒绝、"
                        "peer=联邦未读来信、project=项目档案（\"<id>\" 给目录、"
                        "\"<id>#facts\" 给单节（facts/decisions/pitfalls/focus/probed/context）、"
                        "\"<id>#all\" 给全文；不带则列全部）。"
                        "要引用某段的具体判据、命令或接力棒前先读它。"),
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                         "description": "状态段名：long_horizon / lessons / conviction / peer / project"},
                "key": {"type": "string",
                        "description": "可选：单条定位（long_horizon/project 传项目 id，"
                                       "lessons 传序号或 hash 前缀）"},
            },
            "required": ["name"],
        },
    },
}

# 内置 project_session 工具：进不进项目由大白自己决定（harness/project_session.py）
PROJECT_SESSION_TOOL = {
    "type": "function",
    "function": {
        "name": "project_session",
        "description": ("项目会话开关：enter=进入某项目的专职工程师态（之后每轮带该项目的目录层"
                        "与纪律，正文按节取 context_read(\"project\",\"<id>#facts\")，不整份压上下文）；"
                        "exit=退出，回到不加载项目上下文的轻量助手；"
                        "list=看有哪些项目档案；status=当前在不在项目里。"
                        "主人提到要动某个项目、或要在这上面下狠功夫时自己 enter，别等他说。"),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "enum": ["enter", "exit", "list", "status"],
                           "description": "enter=进入项目 / exit=退出项目 / list=列出档案 / status=当前状态"},
                "project": {"type": "string",
                            "description": "enter 时的项目 id；留空则按当前工作区猜"},
            },
            "required": ["action"],
        },
    },
}

# 渐进披露模式下注入 system prompt 的引导语
PROGRESSIVE_HINT = (
    "【渐进式技能说明】部分技能采用按需加载：摘要已在上面列出。当你想使用某技能的工具时，"
    "先调用 skill_help(\"技能名\") 读取它的完整使用说明——读完该技能的工具会立即加载为"
    "可调用，之后就可以直接执行对应工具；不要猜测参数。"
)


class EventBus:
    """轻量事件总线：订阅/广播解耦（借鉴 crewAI event_bus 的同步/异步分流）。

    - subscribe(event_type, handler) 注册监听；event_type 支持 '*' 通配；
    - emit(event_type, payload) 广播：同步 handler 直接调用，异步 handler
      用 asyncio.create_task 调度，绝不阻塞主流程；
    - 单个 handler 抛异常只记日志，不影响其它 handler 与主流程
      （与 harness「监督层永不成为故障源」原则一致）。
    """

    def __init__(self):
        import threading
        self._handlers: dict[str, list] = {}   # event_type -> [(sub_id, handler)]
        self._wildcards: list = []             # '*' 通配订阅 [(sub_id, handler)]
        self._seq = 0
        self._emit_count = 0
        self._lock = threading.Lock()

    def subscribe(self, event_type: str, handler: Callable) -> str:
        """订阅事件；返回订阅 ID（unsubscribe 用）。handler 可为同步或异步函数。"""
        with self._lock:
            self._seq += 1
            sub_id = f"sub-{self._seq}"
            if event_type == "*":
                self._wildcards.append((sub_id, handler))
            else:
                self._handlers.setdefault(event_type, []).append((sub_id, handler))
            return sub_id

    def unsubscribe(self, sub_id: str) -> bool:
        """按订阅 ID 退订；成功返回 True。"""
        with self._lock:
            for lst in self._handlers.values():
                for i, (sid, _) in enumerate(lst):
                    if sid == sub_id:
                        lst.pop(i)
                        return True
            for i, (sid, _) in enumerate(self._wildcards):
                if sid == sub_id:
                    self._wildcards.pop(i)
                    return True
        return False

    def emit(self, event_type: str, payload: Any = None) -> None:
        """广播事件。同步 handler 直接执行；异步 handler 丢事件循环后台跑。"""
        self._emit_count += 1
        with self._lock:
            handlers = list(self._handlers.get(event_type, [])) + list(self._wildcards)
        for sub_id, handler in handlers:
            try:
                res = handler(event_type, payload)
                if asyncio.iscoroutine(res):
                    try:
                        asyncio.get_running_loop().create_task(res)
                    except RuntimeError:
                        pass  # 无运行中事件循环时静默丢弃（不阻塞）
            except Exception as e:
                logger.warning("事件 %s 的订阅者 %s 异常: %s", event_type, sub_id, e)

    def stats(self) -> dict:
        """事件总线观测：订阅数、累计广播数、已注册事件类型。"""
        with self._lock:
            return {
                "subscribers": sum(len(v) for v in self._handlers.values()) + len(self._wildcards),
                "events_emitted": self._emit_count,
                "types": sorted(self._handlers.keys()),
            }


class Harness:
    """稳定运行时的门面：技能 + 插件 + 健康状态 + 热重载。"""

    def __init__(self, base_dir: Path):
        import threading
        self.base_dir = Path(base_dir)
        self.state = StateStore(self.base_dir / "harness_state.json")
        self.runtime = AgentRuntime(self)   # Agent 监督运行时（LLM/工具/对话轮）
        self.tasks = TaskSystem(self)       # 长任务/批量任务/DAG 流程系统
        self.skills = SkillRegistry(self, self.base_dir,
                                    self._opt_dir("skills_dir", "skills"))
        self.plugins = PluginManager(self, self.base_dir,
                                     self._opt_dir("plugins_dir", "plugins"))
        self.started_at = time.time()
        self._events: deque = deque(maxlen=60)   # 最近事件（健康环形缓冲）
        self.events = EventBus()                 # 事件总线（订阅/广播解耦）
        self._tool_index: dict = {}              # tool_name -> (kind, owner_name)
        self._index_lock = threading.Lock()
        self._server_app = None                  # server.py startup 注入的 FastAPI app
        self._loaded = False

    # ---------- 配置 ----------

    def _opt_dir(self, key: str, default: str) -> Path:
        """从 settings.json 的 harness 段读取目录配置（缺省用默认值）。"""
        try:
            path = self.base_dir / "settings.json"
            if path.exists():
                with open(path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                h = (cfg or {}).get("harness", {}) or {}
                val = str(h.get(key, "") or "").strip()
                if val:
                    p = Path(val)
                    if not p.is_absolute():
                        p = self.base_dir / p
                    return p
        except Exception:
            pass
        return self.base_dir / default

    # ---------- 加载 / 重载 ----------

    def ensure_loaded(self) -> None:
        if self._loaded:
            return
        self.skills.ensure_loaded()
        self.plugins.ensure_loaded()
        self._rebuild_index()
        self._offer_server_app()
        self._loaded = True
        self.record("harness", f"harness 就绪：技能 {len(self.skills.list_info())} 个，"
                               f"插件 {len(self.plugins.list_info())} 个")

    # ---------- 服务端生命周期（REST 挂载等） ----------

    def on_server_start(self, app) -> None:
        """server.py startup 事件调用：把 app 注入 harness，并通知各插件挂载资源。"""
        self.ensure_loaded()
        self._server_app = app
        self._offer_server_app()
        try:
            self.tasks.ensure_started()
        except Exception as e:
            logger.warning("任务系统启动失败: %s", e)

    def on_server_stop(self) -> None:
        """server.py shutdown 事件调用：停任务系统、通知插件清理已挂载的 REST 路由等。"""
        try:
            self.tasks.stop()
        except Exception as e:
            logger.warning("任务系统停止钩子失败: %s", e)
        for entry in self.plugins._loaded.values():
            inst = entry.get("instance")
            if inst is None:
                continue
            try:
                inst.on_server_stop()
            except Exception as e:
                logger.warning("插件 on_server_stop 钩子失败: %s", e)
        self._server_app = None

    def _offer_server_app(self) -> None:
        """把已注入的 app 提供给新加载的插件实例（幂等：每个实例只 offer 一次）。"""
        if self._server_app is None:
            return
        for entry in self.plugins._loaded.values():
            if entry.get("broken") or not self.plugins.is_enabled(entry["info"]["name"]):
                continue
            inst = entry.get("instance")
            if inst is None or entry.get("server_started"):
                continue
            try:
                inst.on_server_start(self._server_app)
            except Exception as e:
                logger.warning("插件 %s on_server_start 钩子失败: %s",
                               entry["info"].get("name"), e)
            entry["server_started"] = True

    def reload_all(self) -> dict:
        """热重载全部技能与插件（管理页/API 调用）。返回概况。"""
        n_skill = len(self.skills.discover())
        n_plugin = len(self.plugins.discover())
        for name in list(self.skills._loaded.keys()):
            self.skills.reload(name)
        for m in self.plugins.discover():
            self.plugins.reload(m["name"])
        self._rebuild_index()
        self._offer_server_app()
        try:
            self.runtime.reload_cfg()
        except Exception:
            pass
        try:
            self.tasks.reload_cfg()
        except Exception:
            pass
        self._loaded = True
        self.record("harness", f"已热重载：技能 {n_skill} 个、插件 {n_plugin} 个")
        return {"skills": n_skill, "plugins": n_plugin}

    # ---------- 工具索引 ----------

    def _rebuild_index(self) -> None:
        index: dict = {}
        for name, entry in self.skills._loaded.items():
            if entry.get("broken") or not self.skills.is_enabled(name):
                continue
            for tname in entry.get("tools", {}):
                index[tname] = ("skill", name)
        for name, entry in self.plugins._loaded.items():
            if entry.get("broken") or not self.plugins.is_enabled(name):
                continue
            for tname in entry.get("tools", {}):
                index[tname] = ("plugin", name)
        with self._index_lock:
            self._tool_index = index

    def tool_owner(self, tool_name: str) -> Optional[tuple]:
        """返回工具的属主 (kind, owner_name)，未命中返回 None。

        未命中不再就此罢手：先把「还没进加载表」的技能/插件补齐，重建索引后再查一次
        （见 _resolve_owner）。少了这一步，调用方拿到的 (None, '') 会被当成「这不是
        harness 工具」而回落到本地工具表 —— 那张表现在只剩 skill_help，于是
        「技能还没加载」被伪装成「工具不存在」，模型既没拿到结果也没有可行动的线索。
        """
        self.ensure_loaded()
        with self._index_lock:
            owner = self._tool_index.get(tool_name)
        if owner is not None:
            return owner
        return self._resolve_owner(tool_name)

    def _resolve_owner(self, tool_name: str) -> Optional[tuple]:
        """属主索引未命中时的兜底：补齐加载表 → 重建索引 → 再查一次。

        为什么会真的缺（不是空想）：
          · Harness.ensure_loaded 只在进程首次生效（_loaded 为真后直接 return），
            所以「进程起来之后才落盘 / 刚被启用的技能」不会自动进索引；
          · 热重载窗口里索引可能落后一拍。
        两条都会让 harness 路由的调用方（流程/批量步骤、子智能体 —— 它们不经过
        agent._validate_tool_call 那次自动加载）拿到一个「存在、只是还没加载」的工具，
        然后把它判成不存在：白跑一轮。err_recidivism 的 A 类（技能未加载，43/57）
        就是这个浪费模式的实测证据，本方法把同一笔浪费在 harness 这一层也堵上。

        只补加载、不注入说明书：说明书该由模型按需自己读（与 agent 侧的自动加载同一
        口径）。索引依旧由 _rebuild_index 生成，被禁用 / 损坏的技能不会因这条兜底而
        混进来 —— 启停选择不被绕过。
        """
        try:
            self.skills.ensure_loaded()
            self.plugins.ensure_loaded()
            self._rebuild_index()
        except Exception as e:
            logger.warning("补齐工具索引失败（%s）：%s", tool_name, e)
            return None
        with self._index_lock:
            return self._tool_index.get(tool_name)

    # ---------- 供 agent 使用的导出 ----------

    def _progressive_enabled(self) -> bool:
        """渐进式披露全局开关：settings.json 的 harness.progressive_disclosure。默认关闭。"""
        try:
            path = self.base_dir / "settings.json"
            st = path.stat()
            key = (st.st_mtime_ns, st.st_size)
            if (getattr(self, "_progressive_key", None) == key
                    and hasattr(self, "_progressive_val")):
                return self._progressive_val
            if path.exists():
                with open(path, "r", encoding="utf-8") as f:
                    cfg = json.load(f)
                h = (cfg or {}).get("harness", {}) or {}
                val = bool(h.get("progressive_disclosure", False))
                self._progressive_key = key
                self._progressive_val = val
                return val
        except Exception:
            pass
        return False

    def _project_skills_allow(self) -> list:
        """当前项目声明的技能白名单（project profile 的 skills_allow）。

        未进入项目 / 未配置时返回空列表 = 不限制（行为与升级前一致）。"""
        try:
            from harness import project_session as _ps

            return list(_ps.context().get("skills_allow") or [])
        except Exception:
            return []

    def collect_tool_specs(self) -> list:
        """返回全部启用技能/插件的 OpenAI 工具定义（agent 合并进 _all_tools）。

        渐进披露开启时：on_demand 技能的工具不注入（其用法经 skill_help 按需拉取），
        只返回 full 技能的工具 + 插件工具，大幅削减每轮固定注入的 schema 体积。
        项目 skills_allow 非空时，名单外技能一律按 on_demand 处理（见下）。
        始终附带内置 skill_help / skill_find 工具（唯一例外：已被某技能/插件占用同名工具时）。"""
        self.ensure_loaded()
        allow = self._project_skills_allow()
        if self._progressive_enabled() or allow:
            tools = self.skills.tool_specs_progressive(allow) + self.plugins.tool_specs()
        else:
            tools = self.skills.tool_specs() + self.plugins.tool_specs()
        names = {(t.get("function") or {}).get("name") for t in tools}
        if "skill_help" not in names:
            tools.append(SKILL_HELP_TOOL)
        if "skill_find" not in names:
            tools.append(SKILL_FIND_TOOL)
        if "context_read" not in names:
            tools.append(CONTEXT_READ_TOOL)
        if "project_session" not in names:
            tools.append(PROJECT_SESSION_TOOL)
        return tools

    def skill_tool_specs(self, skill_name: str) -> list:
        """返回某个技能的全部工具定义（无论披露级别）。

        供 skill_help 按需注册：模型读完说明书后，把该技能的工具动态加入可调用列表，
        使渐进式披露真正做到「按需启用」，而不是只披露不启用。"""
        self.ensure_loaded()
        return self.skills.tool_specs_for(str(skill_name or "").strip())

    def collect_prompt_extras(self, active_skills=None) -> str:
        """返回全部启用技能/插件注入 system prompt 的片段。

        渐进披露开启时：on_demand 技能只在已激活（active_skills，即工具已注册）时才注入
        一句话摘要，未激活的汇总成技能名清单（skill_help 按需拉详情）；full 技能仍注入
        完整 prompt；关闭时保持原有全量行为。与工具注册同步，避免「摘要常驻却调不出工具」。"""
        self.ensure_loaded()
        parts = []
        allow = self._project_skills_allow()
        if self._progressive_enabled() or allow:
            sbrief = self.skills.brief_extras(active_skills, allow)
            if sbrief:
                parts.append(sbrief)
            parts.append(PROGRESSIVE_HINT)
        else:
            sp = self.skills.prompt_extras()
            if sp:
                parts.append(sp)
        pp = self.plugins.prompt_extras()
        if pp:
            parts.append(pp)
        return "\n\n".join(parts)

    # ---------- 工具执行（稳定路由） ----------

    async def execute_tool(self, tool_name: str, arguments: dict) -> tuple:
        """执行 harness 工具（内置 skill_help 优先，其次技能/插件）。

        返回 (result_text, source)：
        - 命中内置/技能/插件工具 → (结果文本, 'harness'|'skill'|'plugin')
        - 未命中任何 harness 工具 → (None, '')（调用方继续走本地工具路由）
        """
        if tool_name == "skill_help":
            skill_name = str(arguments.get("skill_name") or arguments.get("name") or "").strip()
            text = self.skills.help_text(skill_name)
            if text is None:
                return f"技能 {skill_name} 不存在或未加载（可用技能见 system prompt 的技能摘要）", "harness"
            return text, "harness"
        if tool_name == "skill_find":
            return self.skills.find(str(arguments.get("query") or ""),
                                    arguments.get("limit") or 5), "harness"
        if tool_name == "context_read":
            from harness import self_state as _self_state

            return _self_state.read(str(arguments.get("name") or ""),
                                    str(arguments.get("key") or "")), "harness"
        if tool_name == "project_session":
            from harness import project_session as _ps

            return _ps.handle(str(arguments.get("action") or ""),
                              str(arguments.get("project") or "")), "harness"
        owner = self.tool_owner(tool_name)
        if owner is None:
            return None, ""
        kind, owner_name = owner
        # 沙箱闸门（插件与技能共用；技能层还有一道，双层兜底）
        import sandbox as _sb

        actor = _sb.current()
        deny = _sb.check_tool(actor, tool_name)
        if deny:
            return deny, kind
        # Plan Mode 闸门：只规划不动手（对标 codex collaboration mode: plan）
        try:
            import plan_mode as _pm

            _pm_deny = _pm.check(tool_name)
            if _pm_deny:
                return _pm_deny, kind
        except Exception:
            pass
        try:
            arguments = _sb.prepare_args(actor, tool_name, arguments)
        except _sb.SandboxError as e:
            return f"沙箱拒绝：{e}", kind
        # 自循环闸门：同一轮里同一个（工具+参数）重复到第 3 次直接拒绝，
        # 拒绝理由里写明该换哪个维度（见 harness/loop_guard.py）
        try:
            from harness import loop_guard as _lg

            _lg_deny = _lg.check(tool_name, arguments)
            if _lg_deny:
                self.record("warn", f"自循环闸门拒绝 {tool_name}")
                return _lg_deny, kind
        except Exception:
            pass
        # 轮级文件快照：执行前存下原内容，本轮可以整轮退回（capture 内部绝不抛异常）
        try:
            from harness import turn_snapshot as _snap

            _snap.capture(tool_name, arguments)
        except Exception:
            pass
        try:
            if kind == "skill":
                out = await self.skills.execute_tool(owner_name, tool_name, arguments)
            else:
                out = await self.plugins.execute_tool(owner_name, tool_name, arguments)
        except Exception as e:
            self.record("error", f"harness 工具 {tool_name} 执行异常: {e}")
            return f"harness 工具 {tool_name} 执行异常: {e}", kind
        # 写工具落盘 → 重复计数归零（改完代码重跑同一条命令不该被拦）
        try:
            from harness import loop_guard as _lg

            _lg.after(tool_name)
        except Exception:
            pass
        return out

    # ---------- 健康状态 ----------

    def record(self, kind: str, message: str) -> None:
        """记录一条健康事件（环形缓冲，最多 60 条）。"""
        try:
            self._events.append({"at": time.time(), "kind": str(kind), "message": str(message)[:300]})
        except Exception:
            pass

    def status(self) -> dict:
        """运行时健康状态（供 /api/harness/status 与管理页）。"""
        self.ensure_loaded()
        skill_infos = self.skills.list_info()
        plugin_infos = self.plugins.list_info()
        tool_count = {"skill": 0, "plugin": 0}
        with self._index_lock:
            for _, (kind, _owner) in self._tool_index.items():
                tool_count[kind] = tool_count.get(kind, 0) + 1
        broken = [s["name"] for s in skill_infos if s.get("broken")]             + [p["name"] for p in plugin_infos if p.get("broken")]
        try:
            runtime = self.runtime.snapshot()
        except Exception as e:
            runtime = {"error": f"运行时快照失败: {e}"}
        try:
            tasks = self.tasks.summary()
        except Exception as e:
            tasks = {"error": f"任务系统快照失败: {e}"}
        return {
            "ok": not broken,
            "uptime_seconds": round(time.time() - self.started_at, 1),
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.started_at)),
            "skills": skill_infos,
            "plugins": plugin_infos,
            "tool_count": tool_count,
            "broken": broken,
            "state_file": str(self.state.path),
            "skills_dir": str(self.skills.directory),
            "plugins_dir": str(self.plugins.directory),
            "recent_events": list(self._events)[-20:],
            "runtime": runtime,
            "tasks": tasks,
        }
