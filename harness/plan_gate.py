# -*- coding: utf-8 -*-
"""大任务规划闸门：大任务的第一笔写操作，先要求把「计划 + 验收」落盘。

【为什么不是提示一下】
账本、盲改提示、修复闭环反复证明同一件事：没有代价的建议会被模型忽略。
闸门的代价是「这一次写操作不执行」，且**只拦一次**——模型重试同一操作即放行。
这样既逼它先想清楚，又不会因为任务工具没加载、或用户其实只要小改而卡死。

【怎么判定大任务（零额外 LLM）】
只看用户原话，两级信号：
  · 强信号（重构/迁移/端到端/全量/批量/从零/接入…）：话够长就算；
  · 无强信号：长文本 + 两个以上弱信号（模块/接口/数据库/发布…）才算；
  · 用户明确说「小改 / 只改一行 / 简单修一下」→ 一律不算。
误判代价可控：闸门只多花一次往返，且第二次写操作一定放行。
"""

from __future__ import annotations

STRONG = (
    "重构", "迁移", "端到端", "全量", "批量", "从零", "新项目", "接入",
    "改造", "新增功能", "实现一个", "设计并", "重写", "联调", "上线",
)
MEDIUM = (
    "模块", "接口", "数据库", "部署", "发布", "脚本", "流程", "系统",
    "功能", "页面", "服务", "权限", "登录", "支付", "报表", "导出",
)
SMALL = ("小改", "小修", "简单修", "只改", "一行", "改个名", "quick fix", "typo")

# 「从零做一个多模块项目」的判据：动词 + 对象同时命中才算。
# 只命中动词（「实现一个功能」）不该走项目级规格流程——那是模块内改动，
# 用 task_open 的交付契约就够了；误判的代价是白建一套 F/M 矩阵。
BUILD_VERBS = ("从零", "新项目", "新建项目", "搭建", "做一个", "做个",
               "开发一个", "写一个", "整一个", "实现一个", "搞一个")
BUILD_OBJS = ("系统", "平台", "网站", "网页", "app", "应用", "小程序",
              "项目", "后台", "前端", "全栈", "脚手架")


def is_build_task(message) -> bool:
    """用户是不是在「从零做一个项目」（决定闸门引向规格化构建，而不是普通计划）。"""
    t = str(message or "").strip()
    if len(t) < 12:
        return False
    low = t.lower()
    if any(w in low for w in SMALL):
        return False
    return any(w in low for w in BUILD_VERBS) and any(w in low for w in BUILD_OBJS)


def is_big_task(message) -> bool:
    """用户这句话是不是一个大任务（用于规划闸门与端到端验收）。"""
    t = str(message or "").strip()
    if len(t) < 20:
        return False
    low = t.lower()
    has_strong = any(w in t for w in STRONG)
    if any(w in low for w in SMALL) and not has_strong:
        return False
    if has_strong:
        # 中文任务描述普遍很短（20~40 字），强信号出现就算；初始长度门槛已挡掉标题党。
        return True
    hits = sum(1 for w in MEDIUM if w in t)
    return len(t) >= 120 and hits >= 2
