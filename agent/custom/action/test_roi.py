import json
from utils import logger
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context


@AgentServer.custom_action("TestOCR_AutoButton_Action")
class TestOCR_AutoButton_Action(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        logger.info("=== Test_OCR_AutoButton: 全屏OCR检测自动按钮 ===")
        img = context.tasker.controller.post_screencap().wait().get()
        reco = context.run_recognition("Test_OCR_AutoButton", img)
        if reco and reco.filterd_results:
            for r in reco.filterd_results:
                logger.info(f"  检测到: text='{r.text}' box={r.box} score={r.score:.3f}")
            logger.info(f"  共检测到 {len(reco.filterd_results)} 个结果")
        else:
            logger.info("  未检测到任何匹配文本(ON/OFF/自动/自动组队)")
        return CustomAction.RunResult(success=True)


@AgentServer.custom_action("TestOCR_Checkbox_Action")
class TestOCR_Checkbox_Action(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        logger.info("=== Test_OCR_Checkbox: 双模式检测checkbox ===")
        img = context.tasker.controller.post_screencap().wait().get()

        logger.info("--- 模式1: OCR检测文本位置 ---")
        reco_ocr = context.run_recognition("Test_OCR_Checkbox", img)
        if reco_ocr and reco_ocr.filterd_results:
            for r in reco_ocr.filterd_results:
                logger.info(f"  OCR检测到: text='{r.text}' box={r.box} score={r.score:.3f}")
        else:
            logger.info("  OCR未检测到任何文本")

        logger.info("--- 模式2: TemplateMatch检测'不打勾'模板 ---")
        reco_tmpl = context.run_recognition("Test_TM_Checkbox", img)
        if reco_tmpl and reco_tmpl.filterd_results:
            for r in reco_tmpl.filterd_results:
                logger.info(f"  TM匹配到! box={r.box} score={r.score:.3f}")
            logger.info(f"  ✅ TemplateMatch成功: 共{len(reco_tmpl.filterd_results)}个匹配")
        else:
            logger.info("  ❌ TemplateMatch未找到'故事未读_不打勾.png'匹配!")
            if hasattr(reco_tmpl, 'detail') and reco_tmpl.detail:
                logger.info(f"  detail: {reco_tmpl.detail}")

        return CustomAction.RunResult(success=True)
