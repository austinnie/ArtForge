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
            
            # ========== 方法3: 调用 novel_writer 生成（仅当没有现有小说时） ==========
            if not story_text:
                logger.info("未找到现有小说，调用 novel_writer 生成...")
                story_text = self._generate_with_novel_writer(genre, theme, characters, setting, plot, chapter_count, previous, episode, pages, title)
            
            # ========== 如果仍然失败，用模板生成 ==========
            if not story_text or len(story_text) < 50:
                logger.warning("无法获取小说内容，使用模板生成")
                story_text = self._generate_with_template(genre, theme, characters, setting, pages, previous, episode)
            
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
                    "episode": episode
                }
            }
            
        except Exception as e:
            logger.error(f"剧本生成失败: {e}")
            import traceback
            traceback.print_exc()
            script = self._create_default_script(genre, theme, pages, characters, setting, previous, episode, title)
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
    
    def _generate_with_novel_writer(self, genre, theme, characters, setting, plot, chapter_count, previous='', episode=1, pages=4, title=''):
        """使用 novel_writer 生成故事"""
        outline = f"""请生成连载漫画《{title or genre + theme + '故事'}》第{episode}话的短篇故事。

    【世界观/地点】{setting}
    【本话主题】{theme}
    【角色】{characters}
    【上一话结尾/摘要】{previous or '这是第一话，从两人相约出发开始'}

    故事要求：
    1. 必须承接上一话，不要复述上一话，不要换主角。
    2. 正好写 {pages} 个连续分镜段落，每段换一个具体地点、动作和镜头感，时间从清晨推进到傍晚或夜晚。
    3. 每段都要有一句用中文引号“”包住的短对白，女主和男主轮流说话。
    4. 有起承转合，最后一格留一个下一话钩子。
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
        
        
    def _episode_beats(self, theme, setting, previous='', episode=1):
        """本话四拍：地点/动作/镜头/服装/时间/对白都不同，并承接上一话。"""
        opening = f"承接上一话的{previous}，两人来到{setting}" if previous else f"两人相约来到{setting}"
        return [
            {"scene": f"{opening}入口，女主指着远处的标志回头招呼男主",
             "background": f"{setting}入口与远景", "action": "女主回头招手，男主快步跟上",
             "camera": "远景建立镜头", "outfit": "浅色针织衫配长裙", "time": "清晨金光",
             "emotion": "excited", "pose": "walking", "dialogue": "快看，今天从这里开始！"},
            {"scene": f"{setting}深处的小路，男主递给女主一杯热饮，两人边走边聊",
             "background": f"{setting}小路与树影", "action": "男主递热饮，女主双手接过",
             "camera": "中景侧面跟拍", "outfit": "风衣配围巾", "time": "上午柔光",
             "emotion": "happy", "pose": "walking", "dialogue": "你居然还记得我喜欢这个。"},
            {"scene": f"{setting}最热闹的角落，两人一起完成一个小挑战后相视大笑",
             "background": f"{setting}人群与摊位/展品", "action": "两人合力完成小挑战，击掌大笑",
             "camera": "近景双人互动", "outfit": "衬衫裙配薄外套", "time": "午后明亮阳光",
             "emotion": "happy", "pose": "jumping", "dialogue": "成功了！我就说我们能行。"},
            {"scene": f"{setting}出口外的观景处，两人并肩看夕阳，约定下一站",
             "background": f"{setting}出口与夕阳天空", "action": "并肩看远方，女主指向下一站方向",
             "camera": "背影远景收尾", "outfit": "针织裙配披肩", "time": "黄昏逆光",
             "emotion": "calm", "pose": "standing", "dialogue": "下一话，我们去更远的地方。"},
        ]

    def _generate_with_template(self, genre, theme, characters, setting, pages, previous='', episode=1):
        beats = self._episode_beats(theme, setting, previous, episode)
        return "\n\n".join(
            f"{b['scene']}。{b['action']}。“{b['dialogue']}”" for b in beats[:pages])

    def _create_script(self, story, pages, characters, setting, genre, theme, previous='', episode=1, title=''):
        char_list = [c.strip() for c in characters.split(',') if c.strip()]
        beats = self._episode_beats(theme, setting, previous, episode)
        # 把正文句子均匀分到各页，而不是只取开头几段
        sentences = [x.strip() for x in re.split(r'(?<=[。！？!?])\s*', story.replace('\n', ' ')) if len(x.strip()) > 4]
        chunks = []
        if sentences:
            for i in range(pages):
                lo = i * len(sentences) // pages
                hi = max(lo + 1, (i + 1) * len(sentences) // pages)
                chunks.append(''.join(sentences[lo:hi])[:220])
        scenes_data = []
        for i in range(pages):
            beat = beats[i % len(beats)]
            desc = chunks[i] if i < len(chunks) and chunks[i] else beat["scene"]
            dialogue = self._extract_dialogue(desc) or beat["dialogue"]
            scenes_data.append({
                "page": i + 1,
                "scene": desc,
                "description": desc,
                "characters_in_scene": char_list,
                "emotion": beat["emotion"],
                "pose": beat["pose"],
                "action": beat["action"],
                "camera": beat["camera"],
                "outfit": beat["outfit"],
                "time": beat["time"],
                "dialogue": dialogue,
                "background": beat["background"],
            })
        return {
            "title": title or f"{genre}{theme}故事",
            "episode": episode,
            "previous": previous,
            "total_pages": pages,
            "characters": char_list,
            "setting": setting,
            "genre": genre,
            "theme": theme,
            "scenes": scenes_data,
            "summary": f"第{episode}话《{theme}》：" + "；".join(x["scene"][:40] for x in scenes_data),
        }

    def _create_default_script(self, genre, theme, pages, characters, setting, previous='', episode=1, title=''):
        story = self._generate_with_template(genre, theme, characters, setting, pages, previous, episode)
        return self._create_script(story, pages, characters, setting, genre, theme, previous, episode, title)

    def _extract_dialogue(self, text: str) -> str:
        found = re.findall(r'“([^”]{1,60})”', text)
        found += re.findall(r'"([^"\n]{1,60})"', text)
        found += re.findall(r'「([^」]{1,60})」', text)
        return found[0].strip() if found else ''

    def __repr__(self):
        return f"<MangaScriptWriter(name={self.name})>"