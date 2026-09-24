import json
from utils import logger
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context

@AgentServer.custom_action("AutoContinuousReadingLoop")
class AutoContinuousReadingLoop(CustomAction):
    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        '''
        custom_param:{
            "loop_count": int,
            "read_already_read": bool
        }
        连续阅读未读故事（参考每日阅读方式，使用原版Entry_NormalTale流程）
        read_already_read: 是否阅读已读故事，默认False。若为True则不检查"仅显示未读"checkbox
        '''
        argv_dict: dict = {}
        if argv.custom_action_param:
            try:
                argv_dict = json.loads(argv.custom_action_param)
            except Exception as e:
                logger.error(f"解析参数失败: {e}")
        loop_count = argv_dict.get("loop_count", 50)
        read_already_read = argv_dict.get("read_already_read", False)
        
        if not read_already_read:
            logger.info("检查如果未开启[仅显示未读]，则开启它...")
            context.run_task("Feat_点击仅显示未读")
        else:
            logger.info("已启用[阅读已读故事]，跳过[仅显示未读]检查")
        
        for j in range(loop_count):
            story_type = "已读" if read_already_read else "未读"
            logger.info(f"正在准备阅读第{j+1}个{story_type}故事...")
            
            if context.tasker.stopping:
                logger.info("检测到停止任务, 开始退出agent")
                return CustomAction.RunResult(success=False)

            override_param = {
                "SureSkip": {
                    "next": [
                        "ClickScreenForSkip",
                        "StopRead",
                        "Flag_EndReading"
                    ]
                },
                "ClickScreenForSkip": {
                    "next": [
                        "ClickScreenForSkip",
                        "StopRead",
                        "Flag_EndReading"
                    ]
                },
                "StartReading": {
                    "interrupt": [
                        "语音下载_无语音",
                        "Feat_关闭钻石页面"
                    ]
                },
                "RequiredClickForMenu": {
                    "interrupt": "Feat_关闭钻石页面"
                },
                "ClickMenuIntale": {
                    "interrupt": [
                        "SkipInTale",
                        "Feat_关闭钻石页面"
                    ]
                }
            }

            if read_already_read:
                override_param["StartReading"]["index"] = j

            logger.info(f"使用原版流程开始阅读（阅读完一章后返回列表）{f'，选择第{j+1}个故事' if read_already_read else ''}...")
            res = context.run_task(
                "StartReading",
                pipeline_override=override_param
            )

            if not self.Check_Completed(res.nodes, "StartReading"):
                if read_already_read:
                    logger.info(f"在第{j+1}次尝试时未发现第{j+1}个'详情'，已无可阅读的故事。自动结束！")
                else:
                    logger.info(f"在第{j+1}次尝试时未发现'详情'，可能已经没有未读故事。自动结束！")
                break

            logger.info(f"第{j+1}篇{story_type}故事处理完成，准备下一篇。")

        return CustomAction.RunResult(success=True)
        
    def Check_Completed(self, run_detail, completed_node):
        if not run_detail:
            return False
        for node in run_detail:
            if node.name == completed_node:
                return node.completed
        return False
