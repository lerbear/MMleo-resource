import json
import numpy as np
from utils import logger
from utils.pipeline_override import merge_keep_resource_next, to_jump_item
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context

# 偶像名标签区域（1280x720 基准坐标），点击右箭头后通过该区域像素变化判断是否真的切换了偶像
IDOL_NAME_ROI = [677, 121, 258, 42]
IDOL_SWITCH_MAX_RETRY = 3      # 右箭头点击后画面未变化时的最大重试次数
IDOL_EMPTY_TO_STOP = 2         # 连续 N 个偶像无可读故事才结束（防止全部读完后绕回起点无限循环）
IDOL_DIFF_THRESHOLD = 0.03     # 标签区域不同像素占比超过该值视为画面已变化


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
            "read_already_read": bool,
            "idol_story_mode": bool
        }
        连续阅读故事（参考每日阅读方式，使用原版Entry_NormalTale流程）
        read_already_read: 是否阅读已读故事，默认False。若为True则不检查"仅显示未读"checkbox
        idol_story_mode: 偶像故事连读模式。开启后不检查checkbox（沿用当前页面筛选），
                         读完当前偶像列表后点击右箭头切换下一个偶像；
                         点击后通过偶像名标签区域的像素变化校验是否真的切换成功，失败自动重试；
                         连续两个偶像都没有可读故事时才结束
        '''
        argv_dict: dict = {}
        if argv.custom_action_param:
            try:
                argv_dict = json.loads(argv.custom_action_param)
            except Exception as e:
                logger.error(f"解析参数失败: {e}")
        loop_count = argv_dict.get("loop_count", 50)
        read_already_read = argv_dict.get("read_already_read", False)
        idol_story_mode = argv_dict.get("idol_story_mode", False)

        if idol_story_mode:
            logger.info("已启用[偶像故事]模式：不检查checkbox，沿用当前页面筛选状态，读完当前偶像后点击右箭头换人")
        elif not read_already_read:
            logger.info("检查如果未开启[仅显示未读]，则开启它...")
            context.run_task("Feat_点击仅显示未读")
        else:
            logger.info("已启用[阅读已读故事]，跳过[仅显示未读]检查")

        empty_idol_count = 0   # 连续“无可读故事”的偶像计数
        item_index = 0         # 同一偶像内、已读模式下选取第几个详情

        for j in range(loop_count):
            story_type = "已读" if read_already_read else "未读"
            logger.info(f"正在准备阅读第{j+1}个{story_type}故事...")

            if context.tasker.stopping:
                logger.info("检测到停止任务, 开始退出agent")
                return CustomAction.RunResult(success=False)

            # MaaFramework v5.1 起 interrupt 已移除，该字段会让 override 整段被拒
            # （表现为 run_task 返回 None）。这里把旧的失败跳转目标改写为 [JumpBack]
            # 项，同时用资源里现有的兜底链补齐，避免升级后新增节点再次丢失。
            override_param = {
                # 官方 v0.9.9 起跳过后的链路是 [ClickScreenForSkip, ContinueRead]：
                # 弹出「继续阅读」时由 ContinueRead 点击「阅读」进入下一话，随后本轮子任务结束，
                # 由外层循环开启下一篇。因此这里只补 [JumpBack] 兜底，不再自造后继列表
                # （旧的自造列表缺少 ContinueRead，会导致确认弹窗无人处理而卡在原地）。
                "SureSkip": {
                    "next": merge_keep_resource_next(
                        context, "SureSkip", [to_jump_item("Feat_关闭钻石页面")]
                    )
                },
                "ClickScreenForSkip": {
                    "next": merge_keep_resource_next(
                        context, "ClickScreenForSkip", [to_jump_item("Feat_关闭钻石页面")]
                    )
                },
                # 旧 interrupt 只是「额外的失败跳转目标」，原有的普通后继必须保留，
                # 否则点完「详情」后就不会进入呼出菜单/跳过的流程了。
                "StartReading": {
                    "next": merge_keep_resource_next(
                        context, "StartReading",
                        [to_jump_item("语音下载_无语音"), to_jump_item("Feat_关闭钻石页面")]
                    )
                },
                "RequiredClickForMenu": {
                    "next": merge_keep_resource_next(
                        context, "RequiredClickForMenu", [to_jump_item("Feat_关闭钻石页面")]
                    )
                },
                "ClickMenuIntale": {
                    "next": merge_keep_resource_next(
                        context, "ClickMenuIntale",
                        [to_jump_item("SkipInTale"), to_jump_item("Feat_关闭钻石页面")]
                    )
                }
            }

            if read_already_read:
                override_param["StartReading"]["index"] = item_index

            logger.info(f"使用原版流程开始阅读（阅读完一章后返回列表）{f'，选择第{item_index+1}个故事' if read_already_read else ''}...")
            res = context.run_task(
                "StartReading",
                pipeline_override=override_param
            )

            if not self.Check_Completed(res.nodes, "StartReading"):
                if idol_story_mode:
                    empty_idol_count += 1
                    logger.info(f"当前偶像已无可读故事（连续空 {empty_idol_count}/{IDOL_EMPTY_TO_STOP}）")
                    if empty_idol_count >= IDOL_EMPTY_TO_STOP:
                        logger.info("连续多个偶像都没有可读故事，结束偶像故事阅读。")
                        break
                    logger.info("尝试点击右箭头切换到下一个偶像...")
                    if not self.SwitchIdol(context):
                        logger.error("右箭头多次点击仍未切换成功，结束偶像故事阅读（请确认是否已全部读完或页面异常）。")
                        break
                    item_index = 0
                    continue
                else:
                    if read_already_read:
                        logger.info(f"在第{j+1}次尝试时未发现第{item_index+1}个'详情'，已无可阅读的故事。自动结束！")
                    else:
                        logger.info(f"在第{j+1}次尝试时未发现'详情'，可能已经没有未读故事。自动结束！")
                    break

            empty_idol_count = 0
            if read_already_read:
                item_index += 1

            logger.info(f"第{j+1}篇{story_type}故事处理完成，准备下一篇。")

        return CustomAction.RunResult(success=True)

    def SwitchIdol(self, context: Context) -> bool:
        '''
        点击右箭头切换偶像，并通过偶像名标签区域的像素变化校验是否切换成功。
        失败自动重试，全部失败返回 False。
        '''
        for attempt in range(1, IDOL_SWITCH_MAX_RETRY + 1):
            before = self.SnapIdolName(context)
            context.run_task("偶像故事_右箭头")
            after = self.SnapIdolName(context)
            if self.IsIdolChanged(before, after):
                logger.info(f"已切换到下一个偶像（第{attempt}次尝试）")
                return True
            logger.warning(f"点击右箭头后画面未变化（第{attempt}/{IDOL_SWITCH_MAX_RETRY}次），重试...")
        return False

    def SnapIdolName(self, context: Context):
        """截取当前屏幕，用于对比偶像名标签区域"""
        try:
            img = context.tasker.controller.post_screencap().wait().get()
            return np.asarray(img)
        except Exception as e:
            logger.warning(f"截图失败: {e}")
            return None

    def IsIdolChanged(self, before, after) -> bool:
        """比较前后两帧在偶像名标签区域(IDOL_NAME_ROI)的像素差异比例"""
        if before is None or after is None:
            return False
        h_img, w_img = before.shape[:2]
        sx, sy = w_img / 1280.0, h_img / 720.0
        x, y, w, h = IDOL_NAME_ROI
        x1, y1 = int(x * sx), int(y * sy)
        x2, y2 = int((x + w) * sx), int((y + h) * sy)
        a = before[y1:y2, x1:x2, :3].astype(np.int16)
        b = after[y1:y2, x1:x2, :3].astype(np.int16)
        if a.size == 0 or a.shape != b.shape:
            return False
        ratio = float((np.abs(a - b).max(axis=2) > 30).mean())
        logger.info(f"偶像名标签区域差异比例: {ratio:.2%}（阈值 {IDOL_DIFF_THRESHOLD:.0%}）")
        return ratio > IDOL_DIFF_THRESHOLD

    def Check_Completed(self, run_detail, completed_node):
        if not run_detail:
            return False
        for node in run_detail:
            if node.name == completed_node:
                return node.completed
        return False
