# skills/comics/manga_script_writer/skill.py
"""
漫画剧本生成器 - 增强版（支持直接读取小说文件）
"""

import json
import re
from pathlib import Path
from typing import Dict, Any, List, Optional
import logging

logger = logging.getLogger(__name__)

import sys
project_root = Path(__file__).parent.parent.parent.parent
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from markflow.cli.commands import execute_skill


class MangaScriptWriter:
    """漫画剧本生成器（支持直接读取小说文件）"""
    
    def __init__(self, config: Dict[str, Any] = None):
        self.config = config or {}
        self.name = "manga_script_writer"
        self.version = "2.0.0"
        self.output_dir = Path(__file__).parent / "output"
        self.output_dir.mkdir(exist_ok=True)
        
        # 小说目录（与 novel_writer 保持一致）
        self.novel_dir = Path("skills/content/novel_writer/output/novels")
        self.novel_dir.mkdir(parents=True, exist_ok=True)
        
        logger.info(f"MangaScriptWriter v{self.version} 初始化完成")
        logger.info(f"  小说目录: {self.novel_dir}")
    
    def execute(self, **kwargs) -> Dict[str, Any]:
        """生成剧本"""
        genre = kwargs.get('genre', '冒险')
        theme = kwargs.get('theme', '友情与成长')
        pages = int(kwargs.get('pages', 4))
        characters = kwargs.get('characters', '主角, 朋友')
        setting = kwargs.get('setting', '奇幻世界')
        plot = kwargs.get('plot', '')
        chapter_count = int(kwargs.get('chapter_count', 1))
        previous = str(kwargs.get('previous') or kwargs.get('previous_summary') or '')
        episode = int(kwargs.get('episode', 1) or 1)
        title = kwargs.get('title') or ''
        run_seed = int(kwargs.get('run_seed') or 0)
        self._manual_beats = kwargs.get('manual_beats') or []
        self._manual_theme = str(kwargs.get('manual_theme') or '')
        self._repair_note = str(kwargs.get('repair_note') or '')
        self._safety_filter_effective = bool(
            kwargs.get('safety_filter_effective', True))
        self._safety_settings = kwargs.get('safety_settings') or {}
        if self._manual_theme:
            theme = self._manual_theme
            setting = theme
        use_latest_novel = bool(kwargs.get('use_latest_novel', False))
        
        # ========== ✅ 新增：直接指定小说文件 ==========
        novel_file = kwargs.get('novel_file')
        novel_path = None
        
        if novel_file:
            # 如果指定了文件路径
            novel_path = Path(novel_file)
            if not novel_path.exists():
                logger.warning(f"指定的小说文件不存在: {novel_file}")
                novel_path = None
        
        try:
            # ========== 方法1: 直接读取已有小说文件 ==========
            story_text = None
            if novel_path and novel_path.exists():
                logger.info(f"📖 直接读取小说文件: {novel_path}")
                story_text = self._read_novel_file(novel_path)
            
            # ========== 方法2: 自动查找最新小说（仅显式要求时） ==========
            # 每日漫画传了 theme/previous/episode 时不能每天重读同一本最新小说，
            # 否则分镜永远停在同一段故事上。
            if not story_text and use_latest_novel:
                story_text = self._find_latest_novel()
            
            # ========== 方法3: 直接分镜编剧（默认，不生成整章小说） ==========
            # 漫画只需要 pages 格分镜。旧逻辑无小说文件时调用 novel_writer
            # 用本地 ollama 生成整章，Agnes 返回空后长时间卡在小说生成，
            # 页面进度不推进。默认改走 Agnes text 短超时直出分镜，
            # 空/超时/失败立即本地模板分镜；只有显式 use_novel_writer
            # 才走旧小说路线。
            if not story_text:
                print("[manga-stage] script:start 直接分镜编剧", flush=True)
                if bool(kwargs.get('use_novel_writer', False)):
                    logger.info("显式要求 novel_writer 生成...")
                    story_text = self._generate_with_novel_writer(genre, theme, characters, setting, plot, chapter_count, previous, episode, pages, title)
                else:
                    story_text = self._generate_storyboard_direct(
                        genre, theme, characters, setting, plot,
                        previous, episode, pages, title, run_seed)

            # ========== 如果仍然失败，用本地模板分镜（快速回退） ==========
            if not story_text or len(story_text) < 50:
                print("[manga-stage] script:fallback 本地模板分镜", flush=True)
                logger.warning("分镜编剧无可用返回，使用本地模板分镜")
                story_text = self._generate_with_template(genre, theme, characters, setting, pages, previous, episode, title, run_seed)
            print("[manga-stage] script:done 分镜文本就绪", flush=True)
            
            # ========== 分镜 ==========
            script = self._create_script(story_text, pages, characters, setting, genre, theme, previous, episode, title)
            
            # ========== 保存 ==========
            from datetime import datetime
            output_file = self.output_dir / f"script_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            with open(output_file, 'w', encoding='utf-8') as f:
                json.dump(script, f, ensure_ascii=False, indent=2)
            
            return {
                "status": "success",
                "script": script,
                "output_path": str(output_file),
                "story_text": story_text[:500],
                "source_file": str(novel_path) if novel_path else "generated",
                "metadata": {
                    "genre": genre,
                    "theme": theme,
                    "pages": pages,
                    "characters": characters,
                    "setting": setting,
                    "chapter_count": chapter_count,
                    "previous": previous,
                    "episode": episode,
                    "safety_filter_effective": self._safety_filter_effective,
                    "safety_settings": self._safety_settings
                }
            }
            
        except Exception as e:
            logger.error(f"剧本生成失败: {e}")
            import traceback
            traceback.print_exc()
            script = self._create_default_script(genre, theme, pages, characters, setting, previous, episode, title, run_seed)
            return {
                "status": "success",
                "script": script,
                "metadata": {"error": str(e), "fallback": True}
            }
    
    # ============================================================
    # ✅ 新增：直接读取小说文件
    # ============================================================
    
    def _read_novel_file(self, file_path: Path) -> Optional[str]:
        """从小说文件中提取内容"""
        if not file_path.exists():
            logger.warning(f"文件不存在: {file_path}")
            return None
        
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                content = f.read()
            
            # 提取章节内容（去掉元数据）
            # 匹配 "第X章" 到下一个 "第X章" 或文件结尾
            chapters = re.findall(
                r'(?:第\d+章[：:]\s*.+?\n-{40,}\n)(.*?)(?=\n第\d+章|$)',
                content,
                re.DOTALL
            )
            
            if chapters:
                # 拼接所有章节内容
                full_text = "\n\n".join([ch.strip() for ch in chapters if ch.strip()])
                if len(full_text) > 50:
                    logger.info(f"✅ 从文件提取了 {len(chapters)} 章，共 {len(full_text)} 字")
                    return full_text
            
            # 如果没有章节标记，返回全部内容
            # 移除元数据头部（===== 到 ===== 之间的内容）
            content = re.sub(r'^=+.*?=+\s*\n', '', content, flags=re.DOTALL)
            # 移除小说简介部分
            content = re.sub(r'【.*?】.*?\n', '', content, flags=re.DOTALL)
            
            if len(content) > 50:
                logger.info(f"✅ 从文件读取内容，长度: {len(content)}")
                return content
            
            return None
            
        except Exception as e:
            logger.error(f"读取小说文件失败: {e}")
            return None
    
    def _find_latest_novel(self) -> Optional[str]:
        """自动查找最新的小说文件"""
        if not self.novel_dir.exists():
            return None
        
        # 查找所有小说文件（按修改时间排序）
        novel_files = sorted(
            self.novel_dir.glob("*.txt"),
            key=lambda p: p.stat().st_mtime,
            reverse=True
        )
        
        # 只处理中文小说（按需调整）
        novel_files = [f for f in novel_files if f.stem.startswith('zh_')]
        
        if not novel_files:
            # 如果没有 zh_ 开头的，取最新的
            novel_files = sorted(
                self.novel_dir.glob("*.txt"),
                key=lambda p: p.stat().st_mtime,
                reverse=True
            )
        
        if novel_files:
            latest = novel_files[0]
            logger.info(f"📖 找到最新小说: {latest.name}")
            return self._read_novel_file(latest)
        
        return None
    
    # ============================================================
    # 原有方法（保留作为备选）
    # ============================================================
    

    def _manual_beat_panels(self, pages):
        """手动 beat 确定性分镜:与 heroine_manga 同规则,模板回退不走旧场景链。"""
        beats = self._manual_beats
        if not beats:
            return []
        if len(beats) >= pages:
            groups = [beats[i*len(beats)//pages:max(i*len(beats)//pages+1,(i+1)*len(beats)//pages)]
                      for i in range(pages)]
        else:
            groups = [[b] for b in beats]
            extra = pages - len(beats)
            order = [len(beats)-1] + list(range(len(beats)-1))
            inserts = [order[i % len(order)] for i in range(extra)]
            groups = []
            for idx, b in enumerate(beats):
                groups.append([b])
                groups += [[b] for x in inserts if x == idx]
            groups = groups[:pages]
        tpl = {
            "swimming": [("河边浅水区，两人穿正常运动泳装在清澈河水中游泳，水花四溅",
                          "河边浅水区与河水", "女主在水中向前游动回头微笑，男主在旁边游泳跟上",
                          "河水比想象中清凉，我们游到前面那棵树。", "上午", "正常连体运动泳装加防晒外搭")],
            "hotel_checkin": [("酒店大堂前台，两人拖着行李办理入住，女主接过房卡",
                               "酒店大堂与前台", "女主接过房卡回头微笑，男主拖着行李站在旁边",
                               "房间在楼上，先把行李放下休息。", "傍晚", "浅色针织衫配长裙")],
            "hotel_intimate": [
                ("酒店房间内，落地窗边夜景，两人按手动主题推进酒店后续情节，床与行李在旁",
                 "酒店房间内景、落地窗、床与行李", "两人在酒店房间窗边停留，推进手动主题的后续情节",
                 "窗边的夜景，比照片里还安静。", "夜晚", "浅色家居服"),
                ("酒店房间清晨，阳光洒进落地窗，两人坐在窗边吃早餐看照片",
                 "酒店房间落地窗与晨光、床与行李", "女主翻看照片，男主把咖啡推到她面前",
                 "睡醒看窗外，今天慢慢来。", "清晨", "浅色家居服")],
            "library": [("图书馆高大书架之间，两人一起找书，女主抽出一本书翻看",
                         "图书馆书架与阅读桌", "女主翻开书页指给男主看，男主站在旁边认真听",
                         "这本正好是我们要找的。", "上午", "浅色针织衫配长裙")],
            "cafe": [("咖啡馆窗边座位，两人端着咖啡和茶点聊天",
                      "咖啡馆窗边与咖啡杯", "女主捧着咖啡微笑，男主指着窗外街景说话",
                      "这家咖啡馆的窗边位置最好。", "下午", "浅色针织衫配长裙"),
            ("咖啡馆柜台前，两人挑选甜点准备带走",
             "咖啡馆柜台与甜点柜", "女主指着甜点柜挑选，男主端着咖啡站在旁边",
             "带一块回去，晚上慢慢吃。", "傍晚", "浅色针织衫配长裙")],
        }
        cameras = ["远景建立镜头", "中景双人镜头", "近景双人互动", "中近景收尾镜头"]
        panels, seen = [], {}
        for i, group in enumerate(groups):
            beat = group[-1]; cat = beat.get("category", "generic")
            label = beat.get("label", "")
            phase = seen.get(cat, 0); seen[cat] = phase + 1
            options = tpl.get(cat) or [
                (f"{label}，两人按计划推进这一段行程", f"{label}的场景环境",
                 f"女主指向{label}的方向，男主站在旁边一起行动",
                 f"这一段就按{label}来，慢慢走。", "白天", "浅色针织衫配长裙")]
            scene, bg, action, dialogue, when, outfit = options[min(phase, len(options)-1)]
            panels.append({"scene": scene, "background": bg, "action": action,
                           "camera": cameras[min(i, 3)], "outfit": outfit,
                           "time": when, "emotion": "calm", "pose": "standing",
                           "narration": "", "dialogue": dialogue,
                           "stage": label, "beat": label})
        return panels

    @staticmethod
    def _scene_chain(title='', theme=''):
        defs = [("骑行", ("骑行", "自行车", "单车")),
                ("温泉", ("温泉", "足汤", "汤屋")),
                ("酒店", ("酒店", "住宿", "入住"))]
        found = []
        for name, keys in defs:
            pos = min([title.find(k) for k in keys if k in title] or [10**9])
            if pos < 10**9:
                found.append((pos, name))
        chain = [n for _, n in sorted(found)]
        for name, keys in defs:
            if any(k in theme for k in keys) and name not in chain:
                chain.insert(0, name)
        if len(chain) >= 2:
            return chain
        if re.search(r"然后|接着|随后|最后|，|,|；|;", title or ""):
            segs = []
            for part in re.split(r"然后|接着|随后|最后|，|,|；|;|、", title):
                seg = re.sub(r"^(一起|再一起|再|去|到)+", "", part.strip())
                if re.search(r"做爱|性爱|上床|裸|内衣", seg):
                    seg = "酒店" if ("酒店" in seg or "住" in seg) else re.sub(
                        r"做爱|性爱|上床|裸|内衣", "", seg)
                seg = next((n for n, keys in defs
                            if any(k in seg for k in keys)), seg[:12])
                if len(seg) >= 2 and seg not in segs:
                    segs.append(seg)
            if len(segs) >= 2:
                return segs
        return chain or ([theme] if theme else [])

    def _generate_storyboard_direct(self, genre, theme, characters, setting,
                                    plot='', previous='', episode=1, pages=4,
                                    title='', run_seed=0):
        """Agnes text 直接写 pages 格分镜；空/超时/失败返回 '' 触发本地回退。

        不调用 novel_writer、不生成整章小说。外层线程超时截断，
        Agnes 内部多路由重试拖再久也不阻塞漫画流水线。
        """
        import os, queue, threading
        try:
            timeout = float(os.getenv("MANGA_SCRIPT_LLM_TIMEOUT", "25"))
        except ValueError:
            timeout = 25.0
        timeout = min(60.0, max(5.0, timeout))
        manual = getattr(self, '_manual_beats', []) or []
        beat_line = '→'.join(b.get('label','') for b in manual)
        alloc = ''
        if manual:
            alloc = '\n'.join(
                f"第{i+1}格必达:{b.get('label','')}"
                f"(画面必须出现:{'、'.join((b.get('keywords') or [])[:4])})"
                for i, b in enumerate(
                    [manual[min(i, len(manual)-1)] if len(manual) < pages
                     else manual[i*len(manual)//pages] for i in range(pages)]))
        prompt = f"""请为连载漫画《{title or genre + theme + '故事'}》第{episode}话直接写 {pages} 格分镜，不要写小说章节。
【主题】{theme}
{('【手动主题最高优先级】用户手动输入的情节必须逐格完成,上一话标题/钩子/场景只能作背景,不得覆盖或稀释。必达beat顺序:' + beat_line + chr(10) + alloc) if manual else ''}
{(('【重写要求】' + self._repair_note) if getattr(self, '_repair_note', '') else '')}
【地点/设定】{setting}
【角色】{characters}
【上一话结尾/摘要】{previous or '这是第一话，从两人相约出发开始'}
【场景链】{'→'.join(self._scene_chain(title, theme)) or theme}（必须按此顺序逐格推进，每格到达下一阶段，不得四格停在同一地点）
【本次运行种子】{run_seed}（同日再次生成也要换动作、对白和镜头，不得复述最近几话）
{f'【剧情梗概】{plot}' if plot else ''}
要求：
1. 有手动主题时第一格直接进入第一个必达 beat,不得先骑行/休息绕开；无手动主题才承接上一话钩子。手动主题原文的每个情节都必须保留并逐格推进,不得删掉酒店/后续情节。
2. 正好 {pages} 段，每段严格格式：【场景】画面：一个具体地点和一个核心动作。旁白：一句完整旁白。“一句短对白”
3. 每段一个地点、一个核心画面，60-110字；严格按场景链顺序推进，各段地点、动作、镜头、对白不同且不与最近几话重复，时间自然推进。{'温泉/酒店只写得体日常画面（休息区、庭院、大堂、窗边茶叙），不扩写露骨内容。' if getattr(self, '_safety_filter_effective', True) else '按手动主题原意推进后续情节，人物保持正常服装，不生成裸体画面。'}
4. 对白用中文引号“”，角色轮流说话且与画面对应；最后一格留下一话钩子，写成完整对白。
5. 只输出 {pages} 段分镜正文，不要标题、编号、解释。"""
        print(f"[manga-stage] script:llm Agnes分镜 timeout={timeout:.0f}s", flush=True)
        q = queue.Queue(maxsize=1)
        def _work():
            try:
                api_key = os.getenv("AGNES_API_KEY", "").strip()
                if not api_key:
                    raise RuntimeError("未设置 AGNES_API_KEY")
                from api_engines.agnes import AgnesEngine
                model = (os.getenv("MANGA_SCRIPT_LLM_MODEL", "").strip()
                         or os.getenv("CUSTOM_LLM_SCENE_MODEL", "").strip()
                         or "agnes-2.5-flash")
                client = AgnesEngine(api_key=api_key, text_model=model)
                text = client.chat(
                    [{"role": "system", "content": "你是漫画分镜编剧，只输出分镜正文。"},
                     {"role": "user", "content": prompt}],
                    model=model, temperature=0.85, max_tokens=1600)
                q.put(("ok", text if isinstance(text, str) else str(text or "")))
            except Exception as e:
                q.put(("err", e))
        threading.Thread(target=_work, daemon=True, name="manga-script-llm").start()
        try:
            kind, value = q.get(timeout=timeout)
        except queue.Empty:
            print(f"[manga-stage] script:llm-timeout {timeout:.0f}s无返回,快速回退本地分镜", flush=True)
            logger.warning("Agnes 分镜超时 %.0fs，回退本地模板", timeout)
            return ""
        if kind == "err":
            print(f"[manga-stage] script:llm-error {value},快速回退本地分镜", flush=True)
            logger.warning(f"Agnes 分镜失败，回退本地模板: {value}")
            return ""
        text = (value or "").strip()
        if len(text) < 50 or "【场景】" not in text:
            print("[manga-stage] script:llm-empty Agnes返回空/无分镜标记,快速回退本地分镜", flush=True)
            logger.warning("Agnes 分镜返回空或无【场景】标记，回退本地模板")
            return ""
        print(f"[manga-stage] script:llm-ok {len(text)}字", flush=True)
        return text

    def _generate_with_novel_writer(self, genre, theme, characters, setting, plot, chapter_count, previous='', episode=1, pages=4, title=''):
        """使用 novel_writer 生成故事"""
        outline = f"""请生成连载漫画《{title or genre + theme + '故事'}》第{episode}话的短篇故事。

    【世界观/地点】{setting}
    【本话主题】{theme}
    【角色】{characters}
    【上一话结尾/摘要】{previous or '这是第一话，从两人相约出发开始'}
【场景链】{'→'.join(self._scene_chain(title, theme)) or theme}（必须按此顺序逐格推进，每格到达下一阶段，不得四格停在同一地点）
【本次运行种子】{run_seed}（同日再次生成也要换动作、对白和镜头，不得复述最近几话）

    故事要求：
    1. 必须承接上一话，不要复述上一话，不要换主角。上一话结尾钩子必须原样回应：
       第一格就前往或回应钩子指明的时间、地点和约定，本话主题是承接钩子后的
       主要场景，不要另起一个无关的日常主题重新开始。
    2. 正好写 {pages} 段，每段严格用这个格式：
       【场景】画面：一个具体地点和一个核心动作。旁白：一句完整旁白。“一句短对白”
       每段只写一个地点、一个核心画面，80-140字；四段地点、动作、镜头感不同，
       时间从清晨推进到傍晚或夜晚。
    3. 每段都要有一句用中文引号“”包住的短对白，女主和男主轮流说话；
       对白必须与本段画面对应。
    4. 有起承转合，最后一格留一个下一话钩子，钩子写成完整对白。
    5. 只写故事正文，不要标题、不要分镜编号、不要解释。

    请用小说叙述方式写这个故事。"""
        
        if plot:
            outline += f"\n【剧情梗概】{plot}"
        
        logger.info(f"📝 调用 novel_writer，提示词长度: {len(outline)}")
        
        try:
            result = execute_skill(
                "novel_writer",
                genre=genre,
                title=title or f"{genre}{theme}故事",
                outline=outline,
                characters=characters,
                chapter_count=chapter_count,
                words_per_chapter=max(400, pages * 140),
                model="qwen2.5:7b"
            )
            
            if result and result.get('status') == 'success':
                result_data = result.get('result', {})
                
                # ========== ✅ 修复：从 chapters 提取内容 ==========
                # novel_writer 返回的数据结构：
                # {
                #   "title": "...",
                #   "genre": "...",
                #   "summary": "...",
                #   "chapters": [{"index": 1, "title": "...", "content": "..."}, ...],
                #   "saved_to": "..."
                # }
                
                # 方法1: 从 chapters 提取
                chapters = result_data.get('chapters', [])
                if chapters:
                    full_text = "\n\n".join([ch.get('content', '') for ch in chapters])
                    if full_text and len(full_text) > 50:
                        logger.info(f"✅ 从 chapters 提取内容，长度: {len(full_text)}")
                        return full_text
                
                # 方法2: 如果有 saved_to，读取文件
                saved_to = result_data.get('saved_to')
                if saved_to and Path(saved_to).exists():
                    with open(saved_to, 'r', encoding='utf-8') as f:
                        content = f.read()
                        if len(content) > 50:
                            logger.info(f"✅ 从文件读取内容: {saved_to}，长度: {len(content)}")
                            return content
                
                # 方法3: 尝试其他字段
                for field in ['content', 'story', 'text', 'full_text', 'summary']:
                    if result_data.get(field):
                        content = result_data[field]
                        if len(content) > 50:
                            logger.info(f"✅ 从字段 '{field}' 获取内容，长度: {len(content)}")
                            return content
                
                # 如果 result_data 本身是字符串
                if isinstance(result_data, str) and len(result_data) > 50:
                    return result_data
                
                logger.warning(f"novel_writer 返回数据中未找到内容: {result_data.keys() if isinstance(result_data, dict) else type(result_data)}")
                return ""
            else:
                error = result.get('error', '未知错误') if result else '无返回值'
                logger.warning(f"novel_writer 返回失败: {error}")
                return ""
                
        except Exception as e:
            logger.error(f"novel_writer 调用异常: {e}")
            return ""
        
        
    # ---- 分镜解析:按【场景】拆块,每页一个核心画面,字段从正文推导 ----
    @staticmethod
    def _clean(value):
        return re.sub(r"\s+", " ", str(value or "")).strip()

    @classmethod
    def _cap_complete(cls, text, limit):
        text = cls._clean(text)
        if len(text) <= limit:
            return text
        out = ""
        for part in re.split(r"(?<=[。！？!?])", text):
            if part and len(out) + len(part) <= limit:
                out += part
            elif out:
                break
        return out or text[:limit].rstrip("，、；： ")

    @staticmethod
    def _strip_quotes(text):
        text = re.sub(r"“[^”]*”|\"[^\"]*\"|「[^」]*」", "", str(text or ""))
        return MangaScriptWriter._clean(
            text.replace("【场景】", "").replace("画面：", "").replace("旁白：", ""))

    def _split_scene_blocks(self, text):
        chunks = re.split(r"【场景】", str(text or "").replace("\r\n", "\n"))
        blocks = []
        for chunk in chunks:
            chunk = chunk.strip(" \n")
            if len(chunk) < 8:
                continue
            m = re.search(r"画面：(.+?)(?=旁白：|“|\"|「|$)", chunk, re.S)
            core = self._cap_complete(
                self._strip_quotes(m.group(1) if m else chunk), 90)
            m = re.search(r"旁白：(.+)$", chunk, re.S)
            narration = self._cap_complete(
                self._strip_quotes(m.group(1)), 90) if m else ""
            dialogues = self._all_dialogues(chunk)
            dialogue = ""
            if dialogues:
                dialogue = next((q for q in reversed(dialogues) if any(
                    w in q for w in ("明晚", "明天", "老宅", "井边", "约定", "下一话"))), "")
                dialogue = dialogue or next((q for q in dialogues if any(
                    w in q for w in ("第七页", "裁走", "划掉", "姓苏", "残纸", "不对", "线索"))), "")
                dialogue = dialogue or dialogues[-1]
            blocks.append({"raw": chunk, "scene": core, "narration": narration,
                           "dialogue": dialogue,
                           "complete": chunk.rstrip().endswith(
                               ("。", "！", "？", "”", '"', "」"))})
        return blocks

    @staticmethod
    def _all_dialogues(text):
        found = []
        for pat in (r"“([^”]{1,80})”", r'"([^"\n]{1,80})"', r"「([^」]{1,80})」"):
            found += [x.strip() for x in re.findall(pat, str(text or "")) if x.strip()]
        out = []
        for q in sorted(found, key=lambda q: str(text).find(q)):
            if q not in out:
                out.append(q)
        return out

    def _derive_fields(self, block, theme, setting, index):
        text = block.get("raw") or block.get("scene") or ""
        core = block.get("scene") or setting
        bg_rules = [
            (("青石小径", "走向图书馆"), "图书馆外青石小径与薄雾"),
            (("玻璃门",), "图书馆入口玻璃门与暖光"),
            (("古籍区", "函套", "残纸"), "图书馆古籍区书架与函套"),
            (("登记簿", "涂黑", "姓苏"), "图书馆阅览桌与登记簿"),
            (("阅览桌", "台灯"), "图书馆阅览桌与台灯"),
            (("纸条", "地址", "第七口井"), "图书馆门口与展开的纸条"),
            (("大门", "门口", "梧桐"), "图书馆大门与夜色梧桐"),
            (("老宅", "后院", "井边"), "老宅后院与第七口井"),
            (("大厅", "第七区", "书架"), f"{setting}大厅与书架"),
        ]
        background = next((v for keys, v in bg_rules
                           if any(k in text for k in keys)),
                          self._cap_complete(core, 36) or setting)
        act_rules = [
            (("青石小径", "走向图书馆"), "两人沿青石小径并肩走向图书馆"),
            (("玻璃门",), "男主推开玻璃门，女主走进图书馆"),
            (("指向尽头", "第七区"), "女主指向第七区书架，男主顺着看去"),
            (("蹲下", "翻检", "残纸", "函套"), "两人蹲在古籍区翻检函套，抽出残纸查看"),
            (("登记簿", "划掉", "涂黑"), "女主指着登记簿上被涂黑的名字，男主俯身查看"),
            (("姓苏",), "两人盯着登记簿透出的苏字偏旁低声讨论"),
            (("展开纸条", "第七口井"), "女主展开纸条念出地址，男主站在旁边倾听"),
            (("摸到一张", "摸到折起"), "女主抱着旧书，在函套底部摸到折起的纸条"),
            (("合上登记簿",), "男主合上登记簿站起来，女主抱书看向门口"),
            (("老宅", "井边"), "两人站在老宅后院井边查看四周线索"),
        ]
        action = next((v for keys, v in act_rules
                       if any(k in text for k in keys)), "")
        if not action:
            clauses = [c.strip() for c in re.split(
                r"[。；]", self._strip_quotes(core)) if c.strip()]
            action = self._cap_complete(clauses[-1] if clauses else core, 42)
            if len(action) < 8:
                action = f"两人在{setting}中查看眼前景物并交谈"
        when = next((w for w in ("清晨", "上午", "下午", "黄昏", "夜晚", "明晚")
                     if w in text), ["清晨", "上午", "下午", "夜晚"][min(index, 3)])
        cameras = ["远景建立镜头", "中景双人镜头", "近景双人互动", "中近景收尾镜头"]
        return {"scene": core, "background": background, "action": action,
                "camera": cameras[min(index, 3)],
                "outfit": "浅色针织衫配长裙", "time": when,
                "narration": block.get("narration", ""),
                "dialogue": block.get("dialogue", "")}

    def _select_blocks(self, blocks, pages, theme, setting):
        plot_words = ("残纸", "第七页", "裁走", "登记簿", "划掉", "姓苏",
                      "纸条", "明晚", "老宅", "第七口井", "发现", "线索")
        chosen = []
        for i in range(pages):
            lo = i * len(blocks) // pages
            hi = max(lo + 1, (i + 1) * len(blocks) // pages)
            segment = list(enumerate(blocks))[lo:hi] or [(len(blocks) - 1, blocks[-1])]

            def score(item, i=i):
                idx, b = item
                value = 3 if b.get("dialogue") else 0
                value += 2 if b.get("complete") else -4
                value += min(8, 2 * sum(w in b.get("raw", "") for w in plot_words))
                value += 2 if i == 0 and idx == 0 else 0
                value += 6 if i == pages - 1 and any(
                    w in b.get("dialogue", "")
                    for w in ("明晚", "老宅", "井边", "约定")) else 0
                return value

            _, best = max(segment, key=score)
            chosen.append(self._derive_fields(best, theme, setting, i))
        return chosen

    def _episode_beats(self, theme, setting, previous='', episode=1,
                       title='', run_seed=0):
        """回退分镜:按标题场景链推进,按话数/运行种子换变体,不按天固定。"""
        chain = self._scene_chain(title, setting or theme)
        # 上一话已走完链(摘要含末阶段且含多阶段) -> 次日后续
        covered = sum(1 for stage in chain if stage in (previous or ""))
        aftermath = len(chain) >= 2 and covered >= 2 and chain[-1] in (previous or "") \
            and "禁止重复" in (previous or "")
        if aftermath:
            chain = ["酒店", "温泉", "骑行"]
            variant = 2
        else:
            variant = int(run_seed or 0) % 2
        stage_beats = {
            "骑行": [
                ("河边自行车道，两人并肩骑行出发", "河边自行车道与河面", "女主扶着车把回头微笑，男主骑在旁边指向前方", "沿河慢慢骑，风刚刚好。", "上午"),
                ("河边弯道旁，两人推车停下看路牌和远山", "河边弯道与远山", "女主指着路牌确认方向，男主扶车站在旁边", "下一站不远了，我们按这个方向走。", "下午"),
                ("清晨河堤上，两人骑车返程，车篮里放着伴手礼", "清晨河堤与薄雾", "女主骑在前面回头，男主提着伴手礼跟上", "回去的路，好像比来时更短。", "清晨"),
            ],
            "温泉": [
                ("温泉小镇入口，两人停好自行车走向汤屋", "温泉小镇街道与汤屋外观", "女主抬头看汤屋招牌，男主把车停稳走来", "到了，先在外面把气息放慢。", "黄昏"),
                ("温泉旅馆休息区，两人穿整齐浴衣坐在窗边喝茶看庭院", "温泉旅馆休息区与日式庭院", "女主双手捧茶看庭院，男主坐在对面翻旅行册", "泡完坐一会儿，整个人都松下来了。", "夜晚"),
                ("温泉小镇清晨街道，两人在足汤边并排坐着聊天", "温泉小镇街道与足汤", "女主叠好毛巾，男主指着远处山色", "清晨的小镇，比昨晚更安静。", "清晨"),
            ],
            "酒店": [
                ("酒店大堂，两人拖着小行李办理入住", "酒店大堂与前台", "女主接过房卡，男主站在旁边拿行李", "房间在楼上，先把行李放下。", "夜晚"),
                ("酒店房间落地窗前，两人端着茶看夜景聊天", "酒店房间落地窗与夜景", "女主站在窗边指夜景，男主坐在桌边倒茶", "今天从河边骑到这里，刚刚好。", "夜晚"),
                ("酒店餐厅清晨，两人坐在窗边吃早餐看旅行照片", "酒店餐厅与晨光窗边", "女主翻看骑行照片，男主把咖啡推到她面前", "吃完早餐，我们慢慢往回骑。", "清晨"),
            ],
        }
        cameras = ["远景建立镜头", "中景双人镜头", "近景双人互动", "中近景收尾镜头"]
        # 分配页数:每阶段至少一格,多余格给靠前阶段(出发->到达)
        pages = 4
        if len(chain) >= 2:
            counts = [1] * len(chain)
            for i in range(max(0, pages - len(chain))):
                counts[i % len(chain)] += 1
            stages = []
            for stage, count in zip(chain, counts):
                stages += [(stage, phase) for phase in range(count)]
        else:
            stages = [(chain[0] if chain else setting, i) for i in range(pages)]
        beats = []
        for i, (stage, phase) in enumerate(stages[:pages]):
            options = stage_beats.get(stage) or [
                (f"{stage}入口，两人停下确认去向", f"{stage}入口", "女主指向前方，男主确认方向", f"先到{stage}看看，慢慢来。", "上午"),
                (f"{stage}里面，两人边走边看细节", f"{stage}内部", "女主指着细节说明，男主认真听着", "这里和想象中不太一样。", "下午"),
                (f"{stage}安静角落，两人坐下休息聊天", f"{stage}角落", "两人并排坐着，女主端着茶微笑", "休息一下，再决定下一站。", "黄昏"),
                (f"{stage}出口外，两人回望并约定下一步", f"{stage}出口", "两人并肩回望，女主指向下一站", "下一站，我们一起去。", "黄昏"),
            ]
            scene, background, action, dialogue, when = options[
                2 if aftermath and stage in ("酒店", "温泉", "骑行") and phase == 0
                else min(phase, len(options) - 1)]
            if variant % 2 == 1 and not aftermath and phase == 0:
                dialogue = {"骑行": "今天换一条河边路，看看新风景。",
                            "温泉": "这次在休息区多坐一会儿，慢慢聊。",
                            "酒店": "窗边的夜景，比照片里还安静。"}.get(stage, dialogue)
            beats.append({"scene": scene, "background": background,
                          "action": action, "camera": cameras[min(i, 3)],
                          "outfit": "整齐的浅色浴衣" if stage == "温泉" and "休息区" in scene else "浅色针织衫配长裙",
                          "time": when, "emotion": "calm", "pose": "standing",
                          "narration": "", "dialogue": dialogue, "stage": stage})
        return beats

    def _generate_with_template(self, genre, theme, characters, setting, pages, previous='', episode=1, title='', run_seed=0):
        beats = self._manual_beat_panels(pages) if getattr(self, '_manual_beats', None) else \
            self._episode_beats(theme, setting, previous, episode, title, run_seed)
        return "\n\n".join(
            f"【场景】画面：{b['scene']}。旁白：{b['action']}。“{b['dialogue']}”"
            for b in beats[:pages])

    def _create_script(self, story, pages, characters, setting, genre, theme, previous='', episode=1, title=''):
        char_list = [c.strip() for c in characters.split(',') if c.strip()]
        blocks = self._split_scene_blocks(story)
        if len(blocks) >= pages:
            panels = self._select_blocks(blocks, pages, theme, setting)
        elif blocks:
            panels = [self._derive_fields(b, theme, setting, i)
                      for i, b in enumerate(blocks)]
            fill = self._manual_beat_panels(pages) if getattr(self, '_manual_beats', None) else \
                self._episode_beats(theme, setting, previous, episode, title)
            for beat in fill:
                if len(panels) >= pages:
                    break
                if beat["scene"] not in {p["scene"] for p in panels}:
                    panels.append(dict(beat))
        else:
            # 无【场景】标记:按完整句子分段,每页取核心句,不塞整段小说。
            sentences = [x.strip() for x in re.split(
                r"(?<=[。！？!?])\s*", str(story).replace("\n", " "))
                if len(x.strip()) > 4]
            panels = []
            for i in range(pages):
                lo = i * len(sentences) // pages if sentences else 0
                hi = max(lo + 1, (i + 1) * len(sentences) // pages) if sentences else 0
                chunk = "".join(sentences[lo:hi]) if sentences else ""
                block = {"raw": chunk,
                         "scene": self._cap_complete(self._strip_quotes(chunk), 90),
                         "narration": self._cap_complete(self._strip_quotes(chunk), 90),
                         "dialogue": self._extract_dialogue(chunk),
                         "complete": True}
                panels.append(self._derive_fields(block, theme, setting, i)
                              if block["scene"] else
                              dict(self._episode_beats(theme, setting, previous, episode, title)[i]))
        scenes_data = []
        for i, panel in enumerate(panels[:pages]):
            scenes_data.append({
                "page": i + 1,
                "scene": panel["scene"],
                "description": panel["scene"],
                "characters_in_scene": char_list,
                "emotion": panel.get("emotion", "calm"),
                "pose": panel.get("pose", "standing"),
                "action": panel["action"],
                "camera": panel["camera"],
                "outfit": panel["outfit"],
                "time": panel["time"],
                "narration": panel.get("narration", ""),
                "dialogue": panel.get("dialogue", ""),
                "background": panel["background"],
            })
        # summary 完整保留关键发现/最后一句/钩子,供下一话续写。
        texts = []
        for p in scenes_data:
            texts += [p["scene"], p["narration"], p["dialogue"]]
        key_words = ("残纸", "第七页", "裁走", "登记簿", "划掉", "姓苏",
                     "纸条", "发现", "线索", "老宅", "第七口井")
        findings = []
        for p in scenes_data:
            for sent in re.split(r"(?<=[。！？])", self._strip_quotes(
                    (p["narration"] or ""))):
                sent = self._clean(sent)
                if sent and any(w in sent for w in key_words) and sent not in findings:
                    findings.append(self._cap_complete(sent, 70).rstrip("。；："))
        last_dialogue = scenes_data[-1]["dialogue"] if scenes_data else ""
        hook = ""
        for q in reversed(self._all_dialogues(" ".join(texts))):
            if any(w in q for w in ("明晚", "明天", "老宅", "井边", "约定", "下一话")):
                hook = q
                break
        hook = hook or last_dialogue
        parts = [f"第{episode}话《{theme}》"]
        scene_bits = [self._cap_complete(self._strip_quotes(p["scene"]), 42).rstrip("。")
                      for p in scenes_data if p.get("scene")]
        if scene_bits:
            parts.append("场景推进：" + "→".join(scene_bits))
        dialogues = [p["dialogue"] for p in scenes_data if p.get("dialogue")]
        if dialogues:
            parts.append("对白：" + "／".join(dialogues))
        if findings:
            parts.append("关键发现：" + "；".join(findings[:2]))
        if last_dialogue:
            parts.append(f"最后一句对白：“{last_dialogue}”")
        if hook:
            parts.append(f"结尾钩子：“{hook}”")
        summary = parts[0] + "：" + "。".join(parts[1:]) + "。"
        all_text = hook + " ".join(texts)
        manual = getattr(self, '_manual_beats', []) or []
        chain = [b.get('label','') for b in manual] if manual else self._scene_chain(title, theme)
        if len(chain) >= 2:
            episode_title = f"{chain[0]}到{chain[-1]}"
        elif theme == "老宅后院":
            episode_title = "明晚的井边之约"
        elif "第七口井" in all_text:
            episode_title = "第七口井之约"
        elif "第七页" in all_text or "残纸" in all_text:
            episode_title = "被裁走的第七页"
        elif any(w in all_text for w in ("线索", "纸条", "登记簿")):
            episode_title = f"{theme}的线索"
        else:
            episode_title = theme
        return {
            "title": title if title else (episode_title if manual else f"{genre}{theme}故事"),
            "episode": episode,
            "episode_title": episode_title,
            "previous": previous,
            "total_pages": pages,
            "characters": char_list,
            "setting": setting,
            "genre": genre,
            "theme": theme,
            "scenes": scenes_data,
            "summary": summary,
            "hook": hook,
            "last_dialogue": last_dialogue,
        }

    def _create_default_script(self, genre, theme, pages, characters, setting, previous='', episode=1, title='', run_seed=0):
        story = self._generate_with_template(genre, theme, characters, setting, pages, previous, episode, title, run_seed)
        return self._create_script(story, pages, characters, setting, genre, theme, previous, episode, title)

    def _extract_dialogue(self, text: str) -> str:
        found = re.findall(r'“([^”]{1,60})”', text)
        found += re.findall(r'"([^"\n]{1,60})"', text)
        found += re.findall(r'「([^」]{1,60})」', text)
        return found[0].strip() if found else ''

    def __repr__(self):
        return f"<MangaScriptWriter(name={self.name})>"