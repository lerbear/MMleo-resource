import json
from utils import logger
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context


@AgentServer.custom_action("CatCompanionLoop")
class CatCompanionLoop(CustomAction):
    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        """
        陪伴猫咪循环执行器
        custom_param: {
            "loop_count": int  # 循环次数，-1 表示无限循环直到道具不足
        }
        """
        argv_dict: dict = {}
        if argv.custom_action_param:
            try:
                argv_dict = json.loads(argv.custom_action_param)
            except Exception as e:
                logger.error(f"解析参数失败: {e}")

        loop_count = argv_dict.get("loop_count", -1)
        infinite_loop = (loop_count == -1)
        actual_loop_count = loop_count if loop_count > 0 else 999999

        logger.info(
            f"开始陪伴猫咪流程，循环次数: "
            f"{'无限(直到道具不足)' if infinite_loop else loop_count}"
        )

        for j in range(actual_loop_count):
            if context.tasker.stopping:
                logger.info("检测到停止任务，退出陪伴猫咪循环")
                break

            logger.info(f"=== 第 {j + 1} 轮陪伴 ===")
            res = context.run_task("CC_CompanionTask")

            if not res.nodes or context.tasker.stopping:
                logger.info("检测到任务停止（可能道具不足），退出循环")
                break

            logger.info(f"第 {j + 1} 轮完成")

        total = min(j + 1, actual_loop_count)
        logger.info(f"陪伴猫咪流程结束，共完成 {total} 轮")
        return CustomAction.RunResult(success=True)
