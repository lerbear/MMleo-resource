import os
import json

from utils import logger

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context


def _extract_next_names(raw_next) -> list:
    """把 get_node_data 返回的 next 统一成节点名列表。

    运行时接口可能返回字符串数组，也可能返回对象数组
    （形如 {'anchor':…, 'jump_back':…, 'name':…}）；直接 str() 会把 dict 变成
    字符串而被 PipelineChecker 拒收。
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


# 活动曲打歌执行次数选项索引 -> loop_count 映射表
LOOP_COUNT_MAP = {
    0: -1,  # 通行证耗尽（推荐）
    1: 1,   # 1次
    2: 3,   # 3次
    3: 5,   # 5次
    4: 7,   # 7次
    5: -2,  # 前往高级设置自定义次数（从高级设置读取）
}

# 结算兑底链是一串节点：v5.1 起一轮 next 命中一个 [JumpBack] 节点执行完即结束本轮子任务，
# 不会顺手处理后续弹窗，因此需多轮调用逐个吃掉，直到回到 State4 锚点。
SETTLE_MAX_ROUNDS = 8

# 是否检测自动选项索引 -> detect_auto 映射表
DETECT_AUTO_MAP = {
    0: True,   # 开启
    1: False,  # 关闭
}

# config.json 路径
_cur_dir = os.path.dirname(os.path.abspath(__file__))
# action/ -> custom/ -> agent/ -> 项目根目录
ROOT_DIR = os.path.normpath(os.path.join(_cur_dir, "..", "..", ".."))
CONFIG_FILE = os.path.join(ROOT_DIR, "config", "config.json")


def _load_task_config() -> tuple:
    """从 config.json 读取 活动曲打歌 的选项索引和高级设置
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
        if task_item.get("name") == "活动曲打歌":
            option_map = {}
            for opt in task_item.get("option", []):
                option_map[opt["name"]] = opt["index"]

            advanced_data = {}
            for adv in task_item.get("advanced", []):
                if adv.get("data"):
                    advanced_data.update(adv["data"])

            return option_map, advanced_data

    return {}, {}


@AgentServer.custom_action("ActivitySongAutoLoop")
class ActivitySongAutoLoop(CustomAction):

    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        '''
        loop_count 从 config.json 的选项索引确定，不再依赖 custom_action_param
        （因为 MFAAvalonia 的 pipeline_override 合并机制无法可靠传递 custom_action_param）。
        detect_auto 同样从 config.json 读取。
        '''
        logger.info(f"raw custom_action_param: [{argv.custom_action_param}] (ignored, using config.json)")

        # --- 读取用户选项 ---
        option_indices, advanced_data = _load_task_config()
        logger.info(f"Loaded option indices from config: {option_indices}")
        logger.info(f"Loaded advanced data from config: {advanced_data}")

        # --- 确定 loop_count ---
        loop_idx = option_indices.get("活动曲打歌执行次数", 0)
        loop_count = LOOP_COUNT_MAP.get(loop_idx, -1)

        # 如果选择了"前往高级设置"，从高级设置读取自定义次数
        if loop_count == -2:
            custom_count = advanced_data.get("输入活动曲打歌次数", "").strip()
            if custom_count:
                try:
                    loop_count = int(custom_count)
                except (ValueError, TypeError):
                    logger.warning(f"Invalid custom loop count: {custom_count}, using default -1")
                    loop_count = -1
            else:
                logger.warning("Advanced setting '输入活动曲打歌次数' is empty, using default -1")
                loop_count = -1

        is_infinite_loop = (loop_count == -1)
        actual_loop_count = loop_count if loop_count > 0 else 999999
        logger.info(f"loop_count={loop_count} (from option index {loop_idx}), is_infinite_loop={is_infinite_loop}, actual_loop_count={actual_loop_count}")

        # --- 确定 detect_auto ---
        detect_auto_idx = option_indices.get("是否检测自动", 0)
        detect_auto = DETECT_AUTO_MAP.get(detect_auto_idx, True)
        logger.info(f"detect_auto={detect_auto} (from option index {detect_auto_idx})")

        # --- 导航阶段（State 1→2→3→4）---
        logger.info("Navigation phase: entering activity song selection screen...")
        nodes_nav = context.run_task("Flag_活动曲选曲大厅").nodes
        if not self.Check_Completed(nodes_nav, "Feat_点击活动歌曲卡片"):
            logger.warning("Navigation failed: could not reach State 4 (activity song selection screen)")
            return CustomAction.RunResult(success=True)

        logger.info("Navigation successful: reached State 4")

        # --- 循环阶段（State 4→5→6→7→8→4 闭环）---
        for j in range(actual_loop_count):
            logger.info(f"Starting round {j+1}...")

            if context.tasker.stopping:
                logger.info("Stop detected, exiting...")
                return CustomAction.RunResult(success=False)

            # State 4: 点击确定
            logger.info("Clicking 'Confirm' on State 4...")
            nodes0 = context.run_task("Feat_活动曲确定").nodes
            if not self.Check_Completed(nodes0, "活动曲确定完成"):
                logger.warning("Failed to click confirm button (not on State 4?)")
                return CustomAction.RunResult(success=True)

            # State 5: 自动开关检测（受 detect_auto 配置控制）
            if detect_auto:
                logger.info("Checking auto-play button status (OCR)...")
                nodes1 = context.run_task("Feat_活动曲打歌开启自动").nodes
                if not self.Check_Completed(nodes1, "活动曲自动已开启"):
                    logger.warning("Cannot confirm auto-play button status, will try to start anyway")
            else:
                logger.info("Skipping auto-play detection (detect_auto=False), preserving current auto state")

            # State 5→6: 点击开始演唱会
            logger.info("Clicking 'Start Concert' on Live Unit...")
            nodes2 = context.run_task("Feat_活动曲开始演唱会").nodes

            # 通行证耗尽判断：未识别到通行证弹窗的"开始演唱会"按钮且未直接进入打歌，判定通行证耗尽
            if not self.Check_Completed(nodes2, "通行证确认_开始演唱会_活动曲") and not self.Check_Completed(nodes2, "活动曲演唱会打歌中"):
                logger.info(f"Round {j+1}: 'Start Concert' button not found in pass popup, pass exhausted, ending task")
                return CustomAction.RunResult(success=True)

            # State 7→8: 等待结算并回跳 State 4
            logger.info("Concert in progress, waiting for settlement...")

            # 同 normal_concert：v5.1 起 interrupt 并入 next，
            # 整段覆写会丢掉资源的 [JumpBack] 退出链，这里只取退出链拼在自定义锚点之后
            node_def = context.get_node_data("Feat_演唱会结算") or {}
            base_next = _extract_next_names(node_def.get("next"))
            if not base_next:
                base_next = [
                    "Flag_星光演唱会",
                    "Flag_演唱会",
                    "Flag_巡演曲目列表界面",
                    "Flag_TourMap",
                ]

            jump_chain = [x for x in base_next if x.startswith("[JumpBack]")]
            override = {
                "Feat_演唱会结算": {
                    "next": ["Feat_从活动主界面回State4", "Flag_活动曲State4确认"] + jump_chain
                }
            }
            settled = False
            for attempt in range(SETTLE_MAX_ROUNDS):
                if context.tasker.stopping:
                    break
                detail3 = context.run_task("Feat_演唱会结算", pipeline_override=override)
                nodes3 = detail3.nodes if detail3 else []
                if not nodes3:
                    logger.warning("结算子任务无返回，中止")
                    break
                logger.info(f"结算第 {attempt + 1} 轮完成节点: " + ", ".join(n.name for n in nodes3))
                if self.Check_Completed(nodes3, "Flag_活动曲State4确认"):
                    settled = True
                    break

            if not settled:
                logger.warning("Failed to return to State 4 (timeout or UI stuck)")
                return CustomAction.RunResult(success=True)

            logger.info(f"Round {j+1} completed successfully! Back to State 4.")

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