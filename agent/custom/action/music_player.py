import os
import json
import time
from datetime import datetime
from PIL import Image
from utils import logger

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context


def _reco_hit(context: Context, entry: str, image) -> bool:
    """maafw v5: run_recognition 未命中也会返回对象，需用 .hit 判断是否命中。"""
    reco = context.run_recognition(entry, image)
    return reco is not None and reco.hit


@AgentServer.custom_action("TargetAreaSearchAndSave")
class   TargetAreaSearchAndSave(CustomAction):
    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        #image getting
        img = context.tasker.controller.post_screencap().wait().get()
        reco = context.run_recognition("MusicalTargetRco", img)#在该识别域中识别结果自动按横轴排序，不用再处理
        if reco is None or not reco.hit:
            logger.info("识别出错，内容为空,请检查判定线样式")
            return CustomAction.RunResult(success=False)
        elif not (len(reco.filtered_results)==7) :
            logger.info("目标点不为7个，请检查难度或者更换打歌背景重新识别。如多次失败请更换其他方式。推荐音符速度设置2~4")
            return CustomAction.RunResult(success=False)
        target=reco.filtered_results[0:7]#只针对简单模式，其他模式再看
        clickpoints={}
        flag=0
        for i in target:
            flag+=1
            t=[0,0]
            t[0]=int(i.box[0]+i.box[2]/2)
            t[1]=int(i.box[1]+i.box[3]/2)
            clickpoints[f"{len(clickpoints)+1}"]=t
        path = "local/temp"
        file_path=f"{path}/Easy.json"
        os.makedirs(path, exist_ok=True)#文档操作,没有路径创造路径
        try:
            with open(file_path, 'w', encoding='utf-8') as file:
                json.dump(clickpoints,file)
        
            logger.info(f"数据已成功写入文件: {file_path}")
    
        except Exception as e:
            logger.info(f"写入文件时出错: {e}")
        return CustomAction.RunResult(success=True)

@AgentServer.custom_action("MusicPlayer")
class   MusicPlayer(CustomAction):
    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        points=[]
        with open("local/temp/Easy.json", encoding="utf-8") as f:
            data = json.load(f)
        for key in list(data.keys()):
            points.append(data[key])#points[[]]
        o_s=time.time()
        img = context.tasker.controller.post_screencap().wait().get()
        pause_flag=False
        end_flag=False         
        while((time.time()-o_s<210)):
            img = context.tasker.controller.post_screencap().wait().get()          
            while(not(pause_flag)): 
                img = context.tasker.controller.post_screencap().wait().get()#别管，自有它的道理           
                flag=0
                for key in points:#注意必须是y,x的顺序，"别问，这就是计算机视觉"                    
                    if not (img[key[1], key[0]] == [255,255,255]).all():
                        context.tasker.controller.post_click(key[0],key[1]).wait()
                        flag+=1
                if(flag>=3):
                    if _reco_hit(context, "for_end_concert_success", img) or _reco_hit(context, "for_end_concert_live", img):
                        end_flag=True   
                        break
                    elif _reco_hit(context, "for_end_after_concert_1", img) or _reco_hit(context, "for_end_after_concert_2", img) or context.tasker.stopping:
                        end_flag=True   
                        break
                    elif _reco_hit(context, "for_pause_in_concert", img):#还要加中途终止和回到打歌界面的识别
                        pause_flag=True
                        break
            if not _reco_hit(context, "for_pause_in_concert", img):pause_flag=False
            if _reco_hit(context, "for_stop_in_concert", img):break#因为识别速度过快，所以中途停止界面一定会被识别到（除非通过脚本发送快过截图时间的操作）
            elif _reco_hit(context, "ConfirmConcert", img):break#外层堆再多延迟也是应该的，这就是中途暂停的代价
            elif(context.tasker.stopping):break
            if end_flag:break            
           #超过合理时间必须强制结束，及时释放资源，同时得再加入错误识别，即为什么会停止这么久，如果只是暂停就一直暂停（这是不合理行为，不做判定），如果是在打歌画面却不动，直接引入画面判断——>成功就强制结束/重启es2
        return CustomAction.RunResult(success=True)

       


@AgentServer.custom_action("MusicPlayer_Test")
class MusicPlayer_Test(CustomAction):
    def run(
        self,
        context: Context,
        argv: CustomAction.RunArg,
    ) -> CustomAction.RunResult:
        points=[]
        with open("local/temp/Easy.json", encoding="utf-8") as f:
            data = json.load(f)
        for key in list(data.keys()):
            points.append(data[key])
        o_s=time.time()
        img = context.tasker.controller.post_screencap().wait().get()
        pause_flag=False
        end_flag=False     
        # 记录每个通道上一次触发的时间，防止同一音符连续多次触发点击
        last_click_time = {i: 0 for i in range(len(points))}
        # 用于保存计划中的延时点击任务 [(触发时间, x, y)]
        scheduled_clicks = []
        
        # === 核心状态机状态 ===
        was_white = {i: True for i in range(len(points))}

        while((time.time()-o_s<210)):
            img = context.tasker.controller.post_screencap().wait().get()          
            while(not(pause_flag)): 
                img = context.tasker.controller.post_screencap().wait().get()           
                flag=0
                current_loop_t = time.time()
                
                # 1. 执行队列中到期的点击
                pending_clicks = []
                for t_click, cx, cy in scheduled_clicks:
                    if current_loop_t >= t_click:
                        context.tasker.controller.post_click(cx, cy).wait()
                    else:
                        pending_clicks.append((t_click, cx, cy))
                scheduled_clicks = pending_clicks
                
                # 2. 检测音符
                for idx, key in enumerate(points):
                    x, y = key[0], key[1]
                    c_center = img[y, x]
                    
                    is_white = (c_center[0] == 255 and c_center[1] == 255 and c_center[2] == 255)
                    
                    if is_white:
                        was_white[idx] = True
                    else:
                        if was_white[idx]:
                            # ✨ 奇迹发生点：【首次接触】的这一帧！
                            # 只有在音符底边刚刚触碰靶心时（刚从白变非白），我们才去判断它是不是大光球！
                            # 因为长条的“头部”只是个普通黄飘带，没有火花，亮度绝不会超过600。
                            # 原先你会遇到长条尾判被误伤，就是因为按住长条时会持续爆发耀眼的判定火花，导致程序在半途被火花亮瞎，错认为大光球！
                            was_white[idx] = False
                            
                            if idx == 3:
                                b, g, r = int(c_center[0]), int(c_center[1]), int(c_center[2])
                                color_sum = r + g + b
                                
                                # 结合之前验证过的：仅算总和 > 600 是不够的，普通蓝键边缘高光也能顶到600！
                                # 必须结合最高标准：要求红绿蓝三通道必须全部近乎满值（绝对纯白）！这是大光球发光核心独有的特权！
                                # 普通蓝键再亮，它的红通道(r)也绝不可能超过 225。长条头部(黄)再亮，蓝通道(b)也绝不超过 225。
                                if b > 225 and g > 225 and r > 225:
                                    last_click_time[idx] = current_loop_t
                                    scheduled_clicks.append((current_loop_t + 0.08, x, y))
                                    flag += 1
                                    continue
                            
                            # 普通音符、普通长条头部署理（非大光球） -> 零延时狠狠砸下去！
                            last_click_time[idx] = current_loop_t
                            context.tasker.controller.post_click(x, y).wait()
                            flag += 1
                        else:
                            # ✨ 【持续接触】状态（比如按压长条的过程中、拖尾火花中）
                            # 既然已经在里面了，无论火花多亮，我们都不再重新鉴定是不是大光球！
                            # 直接进入原版的无脑加特林狂点模式，保长条保尾判！
                            if current_loop_t - last_click_time[idx] > 0.12:
                                last_click_time[idx] = current_loop_t
                                context.tasker.controller.post_click(x, y).wait()
                                flag += 1
                if(flag>=3):
                    if _reco_hit(context, "for_end_concert_success", img) or _reco_hit(context, "for_end_concert_live", img):
                        end_flag=True   
                        break
                    elif((_reco_hit(context, "for_end_after_concert_1", img))or(_reco_hit(context, "for_end_after_concert_2", img))or(context.tasker.stopping)):
                        end_flag=True   
                        break
                    elif(_reco_hit(context, "for_pause_in_concert", img)):
                        pause_flag=True
                        break
            if(not(_reco_hit(context, "for_pause_in_concert", img))):pause_flag=False
            if(_reco_hit(context, "for_stop_in_concert", img)):break
            elif(_reco_hit(context, "ConfirmConcert", img)):break
            elif(context.tasker.stopping):break
            if end_flag:break            
        return CustomAction.RunResult(success=True)

