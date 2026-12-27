import os
import json

from utils import logger

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context


# 自动打歌执行次数选项索引 -> loop_count 映射表
LOOP_COUNT_MAP = {
    0: -1,  # 体力耗尽（推荐）
    1: 1,   # 1次
    2: 3,   # 3次
    3: 5,   # 5次
    4: 7,   # 7次
    5: -2,  # 前往高级设置自定义次数（从高级设置读取）
}

# 结算兜底链是一串节点：MaaFramework v5.1 起，一轮 next 中命中一个 [JumpBack]
# 节点并执行完 action 后，本轮子任务即结束（不会顺手处理点掉「继续」后弹出的后续界面）。
# 因此需要多轮调用，逐个吃掉结算/弹窗，直到命中「已回到选歌界面」锚点。
SETTLE_MAX_ROUNDS = 8

# BP回复选项 -> pipeline_override 映射表
# 与巡演使用完全相同的逻辑：启用 Feat_BP回复 + 对应分支节点
BP_RECOVERY_OVERRIDES = {
    0: {    # 不回复BP：启用 Feat_BP回复 但不启用哨子/钻石分支，流程走到 BP回复_不回复_取消（点取消关闭弹窗）
        "Feat_BP回复": {"enabled": True},
    },
    1: {    # 使用限时哨子回复BP（与巡演相同的逻辑）
        "Feat_BP回复": {"enabled": True},
        "Flag_哨子回复_next": {"enabled": True, "threshold": 0.7},
    },
    2: {    # 使用钻石回复BP（与巡演相同的逻辑）
        "Feat_BP回复": {"enabled": True},
        "Flag_钻石回复_next": {"enabled": True, "threshold": 0.7},
        "Flag_哨子回复_next": {
            "enabled": True,
            "threshold": 0.7,
            "template": [
                "BP回复_只有哨子.png",
                "BP回复_限时和不限时哨子.png",
                "BP回复_哨子们和钻石.png"
            ],
        },
    },
}

# 调整消耗的BP数 -> pipeline_override 映射表
BP_TARGET_OVERRIDES = {
    0: {},  # 不调整BP（interface case index=0）
    1: {  # 0BP
        "Flag_已在目标BP": {"expected": ["BP -0$", "BP-0$", "^-0$", "^0$"], "replace": ["O", "0"]},
        "BP调整_TO": {"expected": ["^0倍$"], "replace": ["O", "0"]},
    },
    2: {  # 1BP
        "Flag_已在目标BP": {"expected": ["BP -1$", "BP-1$", "^-1$", "^1$"], "replace": ["O", "0"]},
        "BP调整_TO": {"expected": ["^5倍$"]},
    },
    3: {  # 2BP
        "Flag_已在目标BP": {"expected": ["BP -2$", "BP-2$", "^-2$", "^2$"], "replace": ["O", "0"]},
        "BP调整_TO": {"expected": ["^8倍$"]},
    },
    4: {  # 3BP
        "Flag_已在目标BP": {"expected": ["BP -3$", "BP-3$", "^-3$", "^3$"], "replace": ["O", "0"]},
        "BP调整_TO": {"expected": ["^10倍$"]},
    },
}

# 调整使用的编队 -> pipeline_override 映射表
TEAM_OVERRIDES = {
    0: {  # 不调整编队
        "Feat_编队调整": {"next": ["Flag_目标编队"]},
        "Flag_目标编队": {"expected": [".*"]},
    },
    1: {  # 在当前编队使用自动组队
        "Feat_编队调整": {"next": ["Feat_自动组队"]},
        "Feat_自动组队_End": {"next": "Feat_编队调整_End"},
    },
    2: {},                                               # 演唱会组队01（默认）
    3: {"Flag_目标编队": {"expected": ["演唱会组队02"]}},  # 演唱会组队02
    4: {"Flag_目标编队": {"expected": ["演唱会组队03"]}},  # 演唱会组队03
    5: {"Flag_目标编队": {"expected": ["演唱会组队04"]}},  # 演唱会组队04
    6: {"Flag_目标编队": {"expected": ["演唱会组队05"]}},  # 演唱会组队05
    7: {"Flag_目标编队": {"expected": ["演唱会组队06"]}},  # 演唱会组队06
    8: {"Flag_目标编队": {"expected": ["演唱会组队07"]}},  # 演唱会组队07
}

# config.json 路径
_cur_dir = os.path.dirname(os.path.abspath(__file__))
# action/ -> custom/ -> agent/ -> 项目根目录
ROOT_DIR = os.path.normpath(os.path.join(_cur_dir, "..", "..", ".."))
CONFIG_FILE = os.path.join(ROOT_DIR, "config", "config.json")


def _deep_merge(base: dict, override: dict) -> dict:
    """深度合并两个字典，override 中的值覆盖 base"""
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def _extract_next_names(raw_next) -> list:
    """把 get_node_data 返回的 next 统一成节点名列表。

    注意：运行时接口可能返回字符串数组，也可能返回对象数组
    （形如 {'anchor':…, 'jump_back':…, 'name':…}）。若直接把 dict str() 成
    字符串再传给 override，会被 PipelineChecker 判为非法节点名而整段拒收。
    """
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


def _load_task_config() -> tuple:
    """从 config.json 读取 自动普通演唱会 的选项索引和高级设置
    Returns: (option_map, advanced_data)
      option_map: {option_name: index}
      advanced_data: {field_name: value}
    """
    if not os.path.exists(CONFIG_FILE):
        logger.warning(f"Config file not found: {CONFIG_FILE}")
        return {}, {}

    try:
        with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
            config = json.load(f)
    except Exception as e:
        logger.warning(f"Failed to read config.json: {e}")
        return {}, {}

    for task_item in config.get("TaskItems", []):
        if task_item.get("name") == "自动普通演唱会":
            option_map = {}
            for opt in task_item.get("option", []):
                option_map[opt["name"]] = opt["index"]

            advanced_data = {}
            for adv in task_item.get("advanced", []):
                if adv.get("data"):
                    advanced_data.update(adv["data"])

            return option_map, advanced_data

    return {}, {}


@AgentServer.custom_action("NormalConcertAutoLoop")
class NormalConcertAutoLoop(CustomAction):

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        '''
        loop_count 从 config.json 的选项索引确定，不再依赖 custom_action_param
        （因为 MFAAvalonia 的 pipeline_override 合并机制无法可靠传递 custom_action_param）。
        BP回复、BP目标、编队调整同样从 config.json 读取，
        通过 context.override_pipeline() 全局注册。
        '''
        logger.info(f"raw custom_action_param: [{argv.custom_action_param}] (ignored, using config.json)")

        # --- 读取用户选项 ---
        option_indices, advanced_data = _load_task_config()
        logger.info(f"Loaded option indices from config: {option_indices}")
        logger.info(f"Loaded advanced data from config: {advanced_data}")

        # --- 确定 loop_count ---
        loop_idx = option_indices.get("自动打歌执行次数", 0)
        loop_count = LOOP_COUNT_MAP.get(loop_idx, -1)

        # 如果选择了"前往高级设置"，从高级设置读取自定义次数
        if loop_count == -2:
            custom_count = advanced_data.get("输入打歌次数", "").strip()
            if custom_count:
                try:
                    loop_count = int(custom_count)
                except (ValueError, TypeError):
                    logger.warning(f"Invalid custom loop count: {custom_count}, using default -1")
                    loop_count = -1
            else:
                logger.warning("Advanced setting '输入打歌次数' is empty, using default -1")
                loop_count = -1

        is_infinite_loop = (loop_count == -1)
        actual_loop_count = loop_count if loop_count > 0 else 999999
        logger.info(f"loop_count={loop_count} (from option index {loop_idx}), is_infinite_loop={is_infinite_loop}, actual_loop_count={actual_loop_count}")

        global_override = {}

        # BP回复
        bp_idx = option_indices.get("BP回复", 0)
        bp_ov = BP_RECOVERY_OVERRIDES.get(bp_idx, {})
        global_override = _deep_merge(global_override, bp_ov)
        logger.info(f"BP recovery: index={bp_idx}, override={json.dumps(bp_ov, ensure_ascii=False)}")

        # BP目标
        bp_target_idx = option_indices.get("调整消耗的BP数", 1)
        bp_target_ov = BP_TARGET_OVERRIDES.get(bp_target_idx, {})
        global_override = _deep_merge(global_override, bp_target_ov)
        logger.info(f"BP target: index={bp_target_idx}, override={json.dumps(bp_target_ov, ensure_ascii=False)}")

        # 编队
        team_idx = option_indices.get("调整使用的编队", 0)
        team_ov = TEAM_OVERRIDES.get(team_idx, {})
        global_override = _deep_merge(global_override, team_ov)
        logger.info(f"Team formation: index={team_idx}, override={json.dumps(team_ov, ensure_ascii=False)}")

        if global_override:
            logger.info(f"Applying global pipeline override: {json.dumps(global_override, ensure_ascii=False)}")
            context.override_pipeline(global_override)
        else:
            logger.info("No global pipeline override to apply (all default)")

        # --- 开始打歌循环 ---
        bp_auto_configured = False

        for j in range(actual_loop_count):
            logger.info(f"Starting round {j+1}...")

            if context.tasker.stopping:
                logger.info("Stop detected, exiting...")
                return CustomAction.RunResult(success=False)

            nodes0 = context.run_task("Feat_确认普通歌曲").nodes
            if not self.Check_Completed(nodes0, "Feat_确认普通歌曲"):
                logger.warning("Failed to click confirm button (not on song selection screen?)")
                if is_infinite_loop:
                    logger.info("Infinite mode: Cannot continue, ending task")
                    return CustomAction.RunResult(success=True)
                return CustomAction.RunResult(success=True)

            nodes = context.run_task("Feat_难度调整_普通").nodes
            if not self.Check_Completed(nodes, "Feat_难度调整_End"):
                logger.warning("Difficulty adjustment failed")
                if is_infinite_loop:
                    logger.info("Infinite mode: Flow error, ending task")
                    return CustomAction.RunResult(success=True)
                return CustomAction.RunResult(success=True)

            logger.info("Adjusting team formation...")
            nodes_team = context.run_task("Feat_编队调整").nodes
            if not self.Check_Completed(nodes_team, "Feat_编队调整_End"):
                logger.warning("Team formation adjustment failed")
                if is_infinite_loop:
                    logger.info("Infinite mode: Team adjustment error, ending task")
                    return CustomAction.RunResult(success=True)
                return CustomAction.RunResult(success=True)

            if not bp_auto_configured:
                logger.info("First run: Executing BP adjustment and auto button check...")
                flag = context.run_task("Feat_普通演唱会BP恢复调整").nodes

                if self.Check_Completed(flag, "Feat_BP回复_End"):
                    logger.info("BP recovery completed (first round)")
                elif self.Check_Completed(flag, "Feat_BP调整_End"):
                    logger.info("BP adjustment completed (no recovery needed)")
                elif self.Check_Completed(flag, "BP回复_不回复_取消"):
                    logger.info("BP exhausted on first round, canceling...")
                    return CustomAction.RunResult(success=True)
                else:
                    logger.info("No BP adjustment triggered (BP might be sufficient)")

                logger.info("Checking auto-play button status...")
                nodes2 = context.run_task("Feat_普通打歌开启自动").nodes
                if not self.Check_Completed(nodes2, "自动已经处于开启状态"):
                    logger.warning("Cannot confirm auto-play button status, will try to start anyway")
                bp_auto_configured = True

            logger.info("Clicking 'Start Concert'...")
            nodes3 = context.run_task("Feat_开始普通演唱会").nodes
            if not nodes3:
                logger.warning("Failed to start concert")
                if is_infinite_loop:
                    logger.info("Infinite mode: Cannot start concert, insufficient BP?")
                    return CustomAction.RunResult(success=True)
                return CustomAction.RunResult(success=True)

            if self.Check_Completed(nodes3, "BP回复_不回复_取消"):
                logger.info(f"Round {j+1}: BP exhausted, dialog canceled")
                return CustomAction.RunResult(success=True)

            bp_recovery_triggered = self.Check_Completed(nodes3, "Feat_BP回复")
            bp_recovery_completed = self.Check_Completed(nodes3, "Feat_BP回复_End")

            if bp_recovery_triggered and not bp_recovery_completed:
                logger.warning(f"Round {j+1}: BP recovery triggered but NOT completed!")
                if is_infinite_loop:
                    logger.info("Infinite mode: BP exhausted, cannot recover, ending task")
                    return CustomAction.RunResult(success=True)
                else:
                    logger.warning(f"Fixed-count mode: BP insufficient at round {j+1}/{actual_loop_count}")
                    return CustomAction.RunResult(success=True)
            elif bp_recovery_completed:
                logger.info(f"Round {j+1}: BP recovery successful, proceeding...")
            else:
                logger.info(f"Round {j+1}: BP sufficient, concert starting normally...")

            logger.info("Concert in progress, waiting for settlement...")

            # 动态读取资源当前定义：MaaFramework v5.1 起 interrupt 已并入 next，
            # 若在这里整段硬编码 next，会把资源里升级后新增的 [JumpBack] 兜底链一起冲掉
            # （迁移前这些节点挂在独立的 interrupt 字段上，不受 next 覆写影响）。
            # 因此保留资源原有 next，只把自定义锚点插入到 [JumpBack] 链之前。
            node_def = context.get_node_data("Feat_演唱会结算") or {}
            base_next = _extract_next_names(node_def.get("next"))
            if not base_next:
                # 读不到节点定义时退化为原有选歌锚点，行为与上一版一致
                base_next = [
                    "Flag_星光演唱会",
                    "Flag_演唱会",
                    "Flag_巡演曲目列表界面",
                    "Flag_TourMap",
                ]

            anchor = "Flag_普通演唱会确认"
            merged = [x for x in base_next if x != anchor]
            insert_at = len(merged)
            for i, item in enumerate(merged):
                if item.startswith("[JumpBack]"):
                    insert_at = i
                    break
            merged.insert(insert_at, anchor)

            override = {
                "Feat_演唱会结算": {
                    "next": merged
                },
                anchor: {
                    "roi": [886, 491, 394, 229],
                    "recognition": "OCR",
                    "expected": ["确定", "确认"]
                }
            }
            settled = False
            for attempt in range(SETTLE_MAX_ROUNDS):
                if context.tasker.stopping:
                    break
                detail4 = context.run_task("Feat_演唱会结算", pipeline_override=override)
                nodes4 = detail4.nodes if detail4 else []
                if not nodes4:
                    logger.warning("结算子任务无返回，中止")
                    break
                logger.info(f"结算第 {attempt + 1} 轮完成节点: " + ", ".join(n.name for n in nodes4))
                if self.Check_Completed(nodes4, "Flag_普通演唱会确认") or self.Check_Completed(nodes4, "Flag_演唱会"):
                    settled = True
                    break

            if not settled:
                logger.warning("Failed to return to concert start page (timeout or UI stuck)")
                if is_infinite_loop:
                    logger.info("Infinite mode: Settlement abnormal, ending task")
                return CustomAction.RunResult(success=True)

            logger.info(f"Round {j+1} completed successfully! Back to main screen.")

        total_rounds = min(j + 1, actual_loop_count)
        logger.info(f"All rounds completed! Total: {total_rounds} rounds")
        return CustomAction.RunResult(success=True)

    def Check_Completed(self, run_detail, completed_node):
        if not run_detail:
            return False
        for node in run_detail:
            if node.name == completed_node:
                return node.completed
        return False