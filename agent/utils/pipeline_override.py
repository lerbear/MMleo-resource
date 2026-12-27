"""Pipeline override 辅助：安全地覆写节点的 next。

背景：MaaFramework v5.1 起 `interrupt` 字段被移除，旧的「失败跳转目标」要改写为
`[JumpBack]节点名` 并放进同一个 `next`。由此带来两个坑：

1. 运行时 `context.get_node_data()` 返回的 next 可能是字符串数组，也可能是对象数组
   （形如 {'anchor':…, 'jump_back':…, 'name':…}）。直接 str() 会把 dict 变成字符串，
   被 PipelineChecker 判为非法节点名，导致整段 override 被拒、run_task 返回 None。
2. 覆写整个 next 会把资源里升级后新增的 `[JumpBack]` 兜底链一起冲掉（这些节点在旧版
   挂在独立的 interrupt 字段上，不受 next 覆写影响）。

因此统一用这里的函数：读取资源当前定义、按 name 提取，并只把 `[JumpBack]` 兜底链补回来。
"""

from __future__ import annotations


def extract_next_names(raw_next) -> list:
    """把 get_node_data 返回的 next 统一成节点名列表（兼容字符串与对象两种形态）。"""
    if isinstance(raw_next, str):
        return [raw_next]
    if isinstance(raw_next, list):
        names = []
        for item in raw_next:
            if isinstance(item, dict):
                name = item.get("name")
                if isinstance(name, str):
                    names.append(name)
            elif isinstance(item, str):
                names.append(item)
        return names
    return []


def resource_jump_chain(context, node_name: str) -> list:
    """取资源中该节点现有的 [JumpBack] 兜底链（保持原顺序）。"""
    node_def = context.get_node_data(node_name) or {}
    return [n for n in extract_next_names(node_def.get("next")) if n.startswith("[JumpBack]")]


def merge_with_resource_jumps(context, node_name: str, head_items) -> list:
    """以调用方给出的节点列表为主体，补回资源里的 [JumpBack] 兜底链（去重）。

    用途：旧代码用 interrupt 指定失败跳转目标，迁移到 v5.1+ 后这些目标要变成
    [JumpBack] 项放回 next；直接整段覆写又会丢掉资源新增的兜底节点，故只补链。
    """
    merged = [x for x in (head_items or []) if isinstance(x, str)]
    for item in resource_jump_chain(context, node_name):
        if item not in merged:
            merged.append(item)
    return merged


def merge_keep_resource_next(context, node_name: str, extra_items) -> list:
    """保留资源当前 next 的全部内容（普通项与 [JumpBack] 都在），再追加额外项（去重）。

    适用场景：旧代码用 interrupt 指定「失败跳转目标」，迁移后这些目标要作为
    [JumpBack] 项追加到 next，而不能因此丢掉原本的普通后继节点。
    """
    node_def = context.get_node_data(node_name) or {}
    merged = extract_next_names(node_def.get("next"))
    for item in extra_items or []:
        if isinstance(item, str) and item not in merged:
            merged.append(item)
    return merged


def to_jump_item(target: str) -> str:
    """把旧 interrupt 的跳转目标写成新版 [JumpBack] 项。"""
    return target if str(target).startswith("[JumpBack]") else "[JumpBack]" + str(target)
