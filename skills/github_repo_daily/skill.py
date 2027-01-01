#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
github_repo_daily - 每天推荐一个 GitHub 仓库并生成文章发布到微信公众号

v1.4.0 改造要点（解决重复推荐问题）：
  1. 【P0】主数据源改为 GitHub Search API，Trending HTML 降为辅助源。
     原 Trending HTML 正则一旦失效就静默归零，导致长期落在 5 个 fallback
     仓库里轮转，这就是"连续几天推荐同一个"的根因。
  2. 【P0】history 升级为 v3 格式：
     {repo: {"last_date": "YYYY-MM-DD", "titles": ["...", "..."]}}
     同时记录仓库和已发文章标题，兼容老的 List[str] / Dict[str, str]。
  3. 【P0】pick_repo 分级选择：从未推荐 > 超过 N 天未推荐 > 随机，
     并支持 exclude 参数用于重试时排除已试过的仓库。
  4. 【P0】execute 中增加标题级重复检测：若新文章标题与同仓库历史
     标题相似，换仓库重试（最多 max_title_retry 次）。
  5. 【P1】fallback 内置池从 5 个扩到 30 个，避免池子小导致撞车。
  6. 【P1】新增 manual_blocklist 配置，永久排除某些仓库。
  7. 【P1】fetch_trending_repos 打印候选源诊断日志。

v1.3.0 改造要点：
  1. 强制文章第一行输出 `# H1`，并做标题黑名单校验
  2. `_insert_illustrations` 依赖 H1
  3. 先 `_classify_repo` 判断仓库类型，再选场景模板 + 配图风格 + 排版主题
  4. `_extract_scenario` 强制要求数字必须有素材包依据
  5. `generate_article` 的 scenario 为空时回退介绍文
  6. 封面优先级：本地高清图 > GitHub OG 图 > 第一张插图
  7. 主题按仓库类型映射
  8. article.md 归档到 archive/YYYYMMDD/
"""

import os
import re
import json
import time
import base64
import random
import shutil
import logging
import requests
from difflib import SequenceMatcher
from pathlib import Path
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 标题黑名单：命中则替换为场景/描述推出的标题
TITLE_BLACKLIST = {"痛点", "简介", "前言", "背景", "概述", "实战复盘", "项目介绍", "关于"}

# 仓库类型 → 排版主题
THEME_BY_KIND = {
    "devtool":  "github",
    "infra":    "github",
    "library":  "github",
    "app":      "magazine",
    "tutorial": "newspaper",
}


class GitHubRepoDaily:
    name = "github_repo_daily"
    version = "1.6.0"

    def __init__(self, config: Dict[str, Any] = None):
        self.config = config or {}
        self._setup_logging()
        self._setup_config()

    def _setup_logging(self):
        level = self.config.get("log_level", "INFO")
        logging.basicConfig(
            level=getattr(logging, level.upper()),
            format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        )

    def _setup_config(self):
        defaults = {
            "output_dir": str(PROJECT_ROOT / "output" / "github_repo_daily"),
            "history_file": "history.json",
            "github_token": os.environ.get("GITHUB_TOKEN", ""),
            "wechat_theme": None,          # 若显式传入，则不做类型映射
            "wechat_publish": True,
            "max_trending": 25,
            "log_level": "INFO",

            # ---- v1.4.0 去重相关 ----
            "exclude_recent_days": 7,      # 最近 N 天内推荐过的仓库尽量不重复
            "max_title_retry": 1,          # 标题重复时，换仓库重试的最大次数
            "manual_blocklist": [],        # 人工黑名单，元素为 "owner/repo"
            # ---- v1.5.0 质量门 ----
            "min_article_chars": 1400,     # 正文最少字数（不含标题）
            "min_sections": 5,             # ## 小节最少个数
            "max_repair_rounds": 2,        # 截断/缺章自动续写补全轮数
            "quality_retry_repos": 2,      # 质量不合格时换仓库重试次数
            # ---- v1.6.0 多源素材包 ----
            "min_material_chars": 2500,    # README+补充文档等事实素材最少字数，不足换仓
            "material_pack_chars": 16000,  # 喂 LLM 的素材包上限
            "extra_doc_max_files": 4,      # docs/examples/CHANGELOG 等补充文本最多取几个
            "extra_doc_chars": 9000,       # 补充文本总上限

            # 插图与文末二维码
            "illustration_count": 0,
            "illustration_engine": "agnes",
            "illustration_width": 1024,
            "illustration_height": 1024,
            "footer_image": "assets/qr/footer_tech.png",
            "footer_alt": "关注公众号",
        }
        for k, v in defaults.items():
            self.config.setdefault(k, v)
        Path(self.config["output_dir"]).mkdir(parents=True, exist_ok=True)
        logger.info(f"📁 output_dir = {self.config['output_dir']}")

    # ---------- LLM 统一入口 ----------
    def _get_llm_backends(self) -> Optional[List[str]]:
        if self.config.get("llm_backends"):
            return list(self.config["llm_backends"])
        try:
            from config.settings import settings
            gh_backends = getattr(settings, "gh_daily_llm_backends", None)
            if gh_backends:
                return list(gh_backends)
        except Exception:
            pass
        return None

    def _llm_generate(
        self,
        prompt: str,
        *,
        temperature: float = None,
        max_tokens: int = None,
        timeout: int = None,
    ) -> str:
        from core.llm_client import get_default_client

        llm = get_default_client(
            backends=self._get_llm_backends(),
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=timeout,
            strict=False,
        )
        text = llm.generate(prompt)

        if text:
            logger.info(f"✅ LLM 返回 {len(text)} 字")
        else:
            logger.error("❌ 所有 LLM 后端均失败")
        return text

    # ---------- 历史记录（v3 格式，带标题） ----------

    def _load_history(self) -> Dict[str, Dict[str, Any]]:
        """返回 {repo_full_name: {"last_date": "YYYY-MM-DD", "titles": [str, ...]}}"""
        hist_file = Path(self.config["output_dir"]) / self.config["history_file"]
        if not hist_file.exists():
            return {}
        try:
            data = json.loads(hist_file.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"⚠️ 读取 history 失败，视为空: {e}")
            return {}

        # v1 格式：List[str]
        if isinstance(data, list):
            out = {str(r): {"last_date": "1970-01-01", "titles": []} for r in data if isinstance(r, str)}
            logger.info(f"📦 history 已从 v1 迁移（{len(out)} 条）")
            return out

        # v2 或 v3 格式
        if isinstance(data, dict):
            out: Dict[str, Dict[str, Any]] = {}
            for k, v in data.items():
                key = str(k)
                if isinstance(v, str):        # v2
                    out[key] = {"last_date": v, "titles": []}
                elif isinstance(v, dict):     # v3
                    out[key] = {
                        "last_date": v.get("last_date", "1970-01-01"),
                        "titles": list(v.get("titles") or []),
                    }
            return out

        return {}

    def _save_history(self, history: Dict[str, Dict[str, Any]]):
        hist_file = Path(self.config["output_dir"]) / self.config["history_file"]
        hist_file.write_text(json.dumps(history, ensure_ascii=False, indent=2), encoding="utf-8")

    @staticmethod
    def _title_similar(a: str, b: str, threshold: float = 0.7) -> bool:
        """字符级相似度，挡住"同一个仓库换角度重写"的重复。"""
        a, b = (a or "").strip(), (b or "").strip()
        if not a or not b:
            return False
        return SequenceMatcher(None, a, b).ratio() >= threshold

    # ---------- GitHub 相关 ----------
    def _github_headers(self):
        headers = {"Accept": "application/vnd.github.v3+json"}
        token = self.config.get("github_token")
        if token:
            headers["Authorization"] = f"token {token}"
        return headers

    # ---- 主源：GitHub Search API ----
    def _fetch_candidates_via_search(self) -> List[Dict[str, str]]:
        """
        主数据源：GitHub Search API。
        两条查询口径：
          - 最近 30 天创建、star 增长快的"新项目"
          - 最近 7 天有更新、star 高的"活跃项目"
        """
        today = datetime.now()
        queries = [
            f"created:>={(today - timedelta(days=30)).strftime('%Y-%m-%d')} stars:>50",
            f"pushed:>={(today - timedelta(days=7)).strftime('%Y-%m-%d')} stars:>5000",
        ]

        out: List[Dict[str, str]] = []
        seen = set()
        for q in queries:
            try:
                resp = requests.get(
                    "https://api.github.com/search/repositories",
                    headers=self._github_headers(),
                    params={"q": q, "sort": "stars", "order": "desc", "per_page": 30},
                    timeout=15,
                )
                resp.raise_for_status()
                items = resp.json().get("items", [])
                added = 0
                for it in items:
                    full_name = it.get("full_name", "")
                    if "/" not in full_name or full_name in seen:
                        continue
                    seen.add(full_name)
                    owner, repo = full_name.split("/", 1)
                    out.append({"owner": owner, "repo": repo, "url": it.get("html_url"),
                                "stars": it.get("stargazers_count") or 0,
                                "description": it.get("description") or "",
                                "language": it.get("language") or ""})
                    added += 1
                logger.info(f"Search API [{q[:40]}...] 新增 {added} 条")
            except Exception as e:
                logger.warning(f"Search API 查询失败（{q[:40]}...）: {e}")

        return out

    # ---- 辅源：Trending HTML ----
    def _fetch_trending_html(self) -> List[Dict[str, str]]:
        """原 Trending HTML 解析逻辑，失败时返回空列表，不再走 fallback。"""
        url = "https://github.com/trending?since=daily"
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-US,en;q=0.9",
        }

        try:
            resp = requests.get(url, headers=headers, timeout=20)
            resp.raise_for_status()
            html = resp.text
            logger.info(f"Trending 页面大小: {len(html)} 字符")
        except Exception as e:
            logger.warning(f"抓取 trending 页面失败: {e}")
            return []

        repos: List[Dict[str, str]] = []
        seen = set()

        blocks = re.findall(
            r'<article[^>]*class="[^"]*Box-row[^"]*"[^>]*>(.*?)</article>',
            html,
            re.DOTALL,
        )
        logger.info(f"匹配到 {len(blocks)} 个 Box-row 块")

        for block in blocks:
            m = re.search(r'<a\s+[^>]*href="/([^/"\s]+)/([^/"\s]+)"', block)
            if not m:
                continue
            owner, repo = m.group(1), m.group(2)
            if owner in ("trending", "topics", "collections", "sponsors",
                         "login", "signup", "features", "marketplace"):
                continue
            key = f"{owner}/{repo}"
            if key in seen:
                continue
            seen.add(key)
            repos.append({"owner": owner, "repo": repo, "url": f"https://github.com/{key}"})
            if len(repos) >= self.config["max_trending"]:
                break

        if not repos:
            logger.warning("Box-row 解析为空，改用宽松正则兜底")
            pattern = r'<h2[^>]*>\s*<a\s+[^>]*href="/([^/"\s]+)/([^/"\s]+)"'
            matches = re.findall(pattern, html, re.DOTALL)
            for owner, repo in matches[: self.config["max_trending"]]:
                if owner in ("trending", "topics", "collections"):
                    continue
                key = f"{owner}/{repo}"
                if key in seen:
                    continue
                seen.add(key)
                repos.append({"owner": owner, "repo": repo, "url": f"https://github.com/{key}"})

        return repos

    def _get_fallback_repos(self) -> List[Dict[str, str]]:
        """内置候选池：从 5 个扩到 30 个，避免池子小导致天天撞同一个。"""
        candidates = [
            ("ollama", "ollama"), ("microsoft", "vscode"), ("torvalds", "linux"),
            ("huggingface", "transformers"), ("comfyanonymous", "ComfyUI"),
            ("langchain-ai", "langchain"), ("microsoft", "autogen"),
            ("open-webui", "open-webui"), ("ggml-org", "llama.cpp"),
            ("n8n-io", "n8n"), ("langgenius", "dify"),
            ("supabase", "supabase"), ("vercel", "next.js"),
            ("vitejs", "vite"), ("oven-sh", "bun"), ("denoland", "deno"),
            ("rust-lang", "rust"), ("golang", "go"), ("nodejs", "node"),
            ("python", "cpython"), ("pytorch", "pytorch"),
            ("tensorflow", "tensorflow"),
            ("kubernetes", "kubernetes"), ("docker", "compose"),
            ("grafana", "grafana"), ("prometheus", "prometheus"),
            ("apache", "superset"), ("jupyter", "notebook"),
            ("streamlit", "streamlit"), ("gradio-app", "gradio"),
        ]
        return [
            {"owner": o, "repo": r, "url": f"https://github.com/{o}/{r}"}
            for o, r in candidates
        ]

    def fetch_trending_repos(self) -> List[Dict[str, str]]:
        """主源 Search API + 辅源 Trending HTML + 兜底内置池，最后过 blocklist。"""
        # 1) 主源
        search_repos = self._fetch_candidates_via_search()

        # 2) 辅源
        trending_repos = self._fetch_trending_html()

        # 3) 合并去重
        merged: List[Dict[str, str]] = []
        seen = set()
        for r in search_repos + trending_repos:
            key = f"{r['owner']}/{r['repo']}"
            if key in seen:
                continue
            seen.add(key)
            merged.append(r)

        # 4) 兜底
        fallback_used = 0
        if not merged:
            merged = self._get_fallback_repos()
            fallback_used = len(merged)

        # 5) blocklist 过滤
        blocklist = set(self.config.get("manual_blocklist") or [])
        if blocklist:
            before = len(merged)
            merged = [r for r in merged if f"{r['owner']}/{r['repo']}" not in blocklist]
            logger.info(f"🚫 blocklist 过滤 {before - len(merged)} 个仓库")

        # 6) 诊断日志
        logger.info(
            f"📊 候选源诊断：SearchAPI={len(search_repos)} | "
            f"TrendingHTML={len(trending_repos)} | Fallback={fallback_used} | "
            f"最终候选={len(merged)}"
        )

        random.shuffle(merged)
        return merged[: self.config["max_trending"]]

    def pick_repo(
        self,
        repos: List[Dict[str, str]],
        exclude: Optional[set] = None,
    ) -> Optional[Dict[str, str]]:
        """
        分级选择：
          1. 从未推荐过（history 里没有记录）
          2. 超过 exclude_recent_days 天没推荐过（选最久未推荐）
          3. 所有候选都在 N 天内推荐过，随机
        exclude：本次流程已试过的 full_name 集合（重试时用）
        """
        if not repos:
            return None

        exclude = exclude or set()
        history = self._load_history()
        exclude_days = int(self.config.get("exclude_recent_days", 7))
        cutoff = (datetime.now() - timedelta(days=exclude_days)).strftime("%Y-%m-%d")

        logger.info(
            f"📚 history 已记录 {len(history)} 个仓库，"
            f"本次候选 {len(repos)} 个（排除 {len(exclude)} 个）"
        )

        fresh: List[Dict[str, str]] = []
        stale: List = []

        for r in repos:
            key = f"{r['owner']}/{r['repo']}"
            if key in exclude:
                continue
            info = history.get(key)
            if not info:
                fresh.append(r)
            elif info.get("last_date", "1970-01-01") < cutoff:
                stale.append((info["last_date"], r))

        if fresh:
            def _score(r):
                import math
                stars = int(r.get("stars") or 0)
                desc = (r.get("description") or "").strip()
                score = math.log10(stars + 10) * 10
                if desc:
                    score += 8
                if 100 <= stars <= 60000:
                    score += 6          # 有热度又不至于人尽皆知
                if stars > 150000:
                    score -= 8          # 超大仓读者早看过，选题价值低
                if any(k in desc.lower() for k in ("license", "awesome list", "collection of")):
                    score -= 6          # 清单/许可证类难写出实战感
                return score + random.uniform(0, 4)
            fresh.sort(key=_score, reverse=True)
            picked = fresh[0]
            logger.info(
                f"🎯 选择：从未推荐按选题分排序（候选 {len(fresh)} 个）→ "
                f"{picked['owner']}/{picked['repo']} stars={picked.get('stars')}"
            )
            return picked

        if stale:
            stale.sort(key=lambda x: x[0])
            picked = stale[0][1]
            logger.info(
                f"🎲 选择：最久未推荐（上次 {stale[0][0]}）→ "
                f"{picked['owner']}/{picked['repo']}"
            )
            return picked

        # 所有候选都在 N 天内推荐过（池子太小），随机复用
        pool = [r for r in repos if f"{r['owner']}/{r['repo']}" not in exclude]
        if not pool:
            return None
        picked = random.choice(pool)
        logger.warning(
            f"⚠️ 所有候选都在最近 {exclude_days} 天内推荐过，随机复用 → "
            f"{picked['owner']}/{picked['repo']}"
        )
        return picked

    def _gh_get(self, url: str, headers: Dict[str, str], what: str,
                details: Dict[str, Any]):
        """GitHub API GET：失败不静默，记入 material_warnings 并打日志，返回 None 降级。"""
        try:
            resp = requests.get(url, headers=headers, timeout=12)
        except Exception as e:
            msg = f"{what} 请求异常: {e}"
            logger.warning(f"⚠️ 素材降级：{msg}")
            details.setdefault("material_warnings", []).append(msg)
            return None
        if resp.status_code == 200:
            details.setdefault("material_sources", []).append(what)
            try:
                return resp.json()
            except Exception as e:
                msg = f"{what} JSON 解析失败: {e}"
                logger.warning(f"⚠️ 素材降级：{msg}")
                details.setdefault("material_warnings", []).append(msg)
                return None
        # 404 对 release/readme 是常态（仓库没有），记 info 不算警告刷屏
        if resp.status_code == 404:
            logger.info(f"ℹ️ 素材缺失（404）：{what}")
            details.setdefault("material_warnings", []).append(f"{what} 不存在(404)")
        else:
            msg = f"{what} HTTP {resp.status_code}"
            logger.warning(f"⚠️ 素材降级：{msg}")
            details.setdefault("material_warnings", []).append(msg)
        return None

    def get_repo_details(self, owner: str, repo: str) -> Dict[str, Any]:
        """多源素材：元数据 + README + 最新 Release + 最近 commit + 文件树 + 补充文档。

        只看 README 不够（多是徽章/简介，安装与功能章节常在 docs/ 里），
        因此组装 material_pack 统一喂 LLM；任一来源失败降级并记录，不静默。
        """
        api_base = "https://api.github.com"
        headers = self._github_headers()   # 沿用现有 token 方式，不读 .env 值
        details: Dict[str, Any] = {"material_sources": [], "material_warnings": []}
        base = f"{api_base}/repos/{owner}/{repo}"

        data = self._gh_get(base, headers, "仓库元数据", details)
        if not data:
            return details
        lic = data.get("license") or {}
        details.update({
            "full_name": data.get("full_name"),
            "description": data.get("description"),
            "stars": data.get("stargazers_count"),
            "forks": data.get("forks_count"),
            "open_issues": data.get("open_issues_count"),
            "watchers": data.get("subscribers_count"),
            "language": data.get("language"),
            "topics": data.get("topics", []),
            "license": lic.get("spdx_id") or lic.get("name") or "",
            "html_url": data.get("html_url"),
            "homepage": data.get("homepage"),
            "created_at": (data.get("created_at") or "")[:10],
            "pushed_at": (data.get("pushed_at") or "")[:10],
            "default_branch": data.get("default_branch") or "main",
            "archived": bool(data.get("archived")),
            "is_fork": bool(data.get("fork")),
            "size_kb": data.get("size"),
        })

        # 语言构成（判断技术栈，比单一 language 准）
        langs = self._gh_get(f"{base}/languages", headers, "语言构成", details)
        if isinstance(langs, dict) and langs:
            total = sum(langs.values()) or 1
            details["languages"] = [
                f"{k} {v * 100 // total}%" for k, v in
                sorted(langs.items(), key=lambda x: -x[1])[:5]
            ]

        # README
        readme_data = self._gh_get(f"{base}/readme", headers, "README", details)
        details["readme"] = ""
        if readme_data and readme_data.get("content"):
            details["readme"] = base64.b64decode(
                readme_data["content"]).decode("utf-8", errors="replace")

        # 最新 Release 说明（新功能/版本亮点，标题钩子的好素材）
        rel = self._gh_get(f"{base}/releases/latest", headers, "最新Release", details)
        if rel:
            details["latest_release"] = {
                "tag": rel.get("tag_name", ""),
                "name": rel.get("name", ""),
                "published_at": (rel.get("published_at") or "")[:10],
                "body": (rel.get("body") or "")[:2500],
            }

        # 最近 commit 标题（项目是否活跃、最近在做什么）
        commits = self._gh_get(f"{base}/commits?per_page=8", headers, "最近commit", details)
        if isinstance(commits, list):
            details["recent_commits"] = [
                ((c.get("commit") or {}).get("message") or "").splitlines()[0][:120]
                for c in commits if isinstance(c, dict)
            ]

        # 文件树：关键目录 + 挑补充文档（docs/examples/CHANGELOG）
        branch = details["default_branch"]
        tree = self._gh_get(f"{base}/git/trees/{branch}?recursive=1",
                            headers, "文件树", details)
        paths: List[str] = []
        if isinstance(tree, dict):
            if tree.get("truncated"):
                logger.warning("⚠️ 文件树被 GitHub 截断，只用已返回部分挑文档")
                details["material_warnings"].append("文件树截断")
            paths = [t.get("path", "") for t in tree.get("tree", [])
                     if t.get("type") == "blob" and t.get("path")][:4000]
        top_dirs = sorted({x.split("/")[0] for x in paths if "/" in x})
        details["key_dirs"] = top_dirs[:30]
        details["file_count"] = len(paths)

        # 补充文档挑选：CHANGELOG / docs 入门 / examples 说明优先，限量
        def _doc_rank(path: str) -> int:
            low = path.lower()
            if low in ("changelog.md", "history.md", "changes.md"):
                return 0
            if re.match(r"docs/(index|readme|getting[-_ ]?started|quickstart|install|usage|guide)", low):
                return 1
            if low.startswith("examples/") and low.endswith((".md", ".rst")):
                return 2
            if low.startswith("docs/") and low.endswith((".md", ".rst")):
                return 3
            return 99
        cands = sorted([x for x in paths if _doc_rank(x) < 99], key=_doc_rank)
        extra_docs, extra_total = [], 0
        max_files = int(self.config.get("extra_doc_max_files", 4))
        max_chars = int(self.config.get("extra_doc_chars", 9000))
        for path in cands[:max_files]:
            if extra_total >= max_chars:
                break
            doc = self._gh_get(f"{base}/contents/{path}", headers,
                               f"补充文档:{path}", details)
            if not doc or not doc.get("content"):
                continue
            if int(doc.get("size") or 0) > 300_000:
                logger.warning(f"⚠️ 补充文档过大跳过: {path} ({doc.get('size')}B)")
                continue
            text = base64.b64decode(doc["content"]).decode("utf-8", errors="replace")
            text = text[:max_chars - extra_total]
            extra_docs.append({"path": path, "text": text})
            extra_total += len(text)
        details["extra_docs"] = extra_docs

        # 组装素材包 + 素材量统计（质量门用）
        details["material_pack"] = self._build_material_pack(details)
        details["material_chars"] = (
            len(details.get("readme") or "") + extra_total
            + len((details.get("latest_release") or {}).get("body") or "")
        )
        logger.info(
            f"🧺 素材包：来源 {details['material_sources']}，"
            f"事实素材 {details['material_chars']} 字，"
            f"降级/缺失 {details['material_warnings'] or '无'}"
        )
        return details

    def _build_material_pack(self, repo_info: Dict[str, Any]) -> str:
        """把多源素材组装成一份带出处标记的事实包，喂 LLM 时要求只用其中事实。"""
        limit = int(self.config.get("material_pack_chars", 16000))
        meta = [
            f"仓库：{repo_info.get('full_name','')}（{repo_info.get('html_url','')}）",
            f"描述：{repo_info.get('description') or '（无）'}",
            f"Star {repo_info.get('stars',0)} / Fork {repo_info.get('forks',0)} / "
            f"Open Issues {repo_info.get('open_issues',0)} / Watchers {repo_info.get('watchers',0)}",
            f"主语言：{repo_info.get('language') or '未标注'}；语言构成："
            f"{', '.join(repo_info.get('languages') or []) or '未获取'}",
            f"Topics：{', '.join(repo_info.get('topics') or []) or '无'}；"
            f"许可证：{repo_info.get('license') or '未标注'}",
            f"创建时间：{repo_info.get('created_at') or '未知'}；最近推送："
            f"{repo_info.get('pushed_at') or '未知'}；主页：{repo_info.get('homepage') or '无'}",
            f"关键目录：{', '.join(repo_info.get('key_dirs') or []) or '未获取'}"
            f"（文件约 {repo_info.get('file_count',0)} 个）",
        ]
        parts = ["【仓库元数据】\n" + "\n".join(meta)]
        rel = repo_info.get("latest_release") or {}
        if rel:
            parts.append(f"【最新 Release {rel.get('tag','')} {rel.get('name','')}"
                         f"（{rel.get('published_at','')}）】\n{rel.get('body','')}")
        commits = repo_info.get("recent_commits") or []
        if commits:
            parts.append("【最近 commit 标题】\n" + "\n".join(f"- {c}" for c in commits))
        for doc in repo_info.get("extra_docs") or []:
            parts.append(f"【补充文档 {doc['path']}】\n{doc['text']}")
        readme = self._readme_excerpt(repo_info, 9000)
        if readme:
            parts.append(f"【README 节选】\n{readme}")
        pack = "\n\n".join(parts)
        return pack[:limit].strip()

    def _material_excerpt(self, repo_info: Dict[str, Any], limit: int = 16000) -> str:
        pack = repo_info.get("material_pack") or ""
        if not pack:   # 旧调用/离线构造的 repo_info 没有素材包时现组装
            pack = self._build_material_pack(repo_info)
        return pack[:limit].strip()

    def _material_issues(self, repo_info: Dict[str, Any]) -> List[str]:
        """素材不足判定：事实太少写不出可信文章，质量门拦截、换仓，不硬编。"""
        issues = []
        chars = repo_info.get("material_chars")
        if chars is None:
            chars = len(repo_info.get("readme") or "")
        need = int(self.config.get("min_material_chars", 2500))
        if chars < need:
            issues.append(f"事实素材不足：{chars} 字 < {need}（README/Release/补充文档太薄）")
        if not (repo_info.get("description") or "").strip() and chars < need * 2:
            issues.append("仓库无描述且素材偏薄")
        if repo_info.get("archived"):
            issues.append("仓库已归档(archived)，不推荐")
        return issues

    # ---------- 仓库类型判断 ----------
    def _classify_repo(self, repo_info: Dict[str, Any]) -> str:
        full_name = repo_info.get("full_name", "")
        description = (repo_info.get("description") or "")[:300]
        topics = ", ".join(repo_info.get("topics", []))
        readme_head = self._material_excerpt(repo_info, 2500)

        prompt = f"""判断这个 GitHub 仓库属于哪一类，只输出一个英文单词：
- devtool（开发者工具：CLI、SDK、agent 框架、IDE 插件、API 客户端）
- infra（基础设施：云服务、部署、监控、数据库、网络）
- app（应用：完整的用户可直接使用的产品）
- library（库：给其他项目调用的代码包）
- tutorial（教程/示例/学习资源）

仓库：{full_name}
描述：{description}
Topics：{topics}
素材包节选：
{readme_head}

只输出单词（devtool / infra / app / library / tutorial）："""

        raw = self._llm_generate(prompt, temperature=0.1, max_tokens=20)
        kind = ""
        if raw:
            token = re.split(r"[\s,。.]+", raw.strip())[0].lower()
            if token in ("devtool", "infra", "app", "library", "tutorial"):
                kind = token
        if not kind:
            kind = "devtool"
            logger.warning("⚠️ 仓库类型识别失败，默认按 devtool 处理")
        logger.info(f"🏷️ 仓库类型: {kind}")
        return kind

    # ---------- 场景抽取 ----------
    def _extract_scenario(self, repo_info: Dict[str, Any], repo_kind: str = "devtool") -> Dict[str, str]:
        full_name = repo_info.get("full_name", "")
        description = repo_info.get("description", "") or ""
        readme = self._material_excerpt(repo_info, 8000)
        topics = ", ".join(repo_info.get("topics", []))

        kind_hint = {
            "devtool":  "场景应该贴近 README 的 Quickstart / Getting Started / Example 段落，角色是'正在做某件事的工程师'。",
            "infra":    "场景应该贴近 README 的 Deploy / Setup / Architecture 段落，角色是'负责部署/运维的工程师'。",
            "app":      "场景应该贴近 README 的 Screenshot / Demo / Use Case 段落，角色是'这个产品的目标用户'。",
            "library":  "场景应该贴近 README 的 Integration / API / Example 段落，角色是'要集成这个库的开发者'。",
            "tutorial": "场景应该贴近 README 的 Learning Path / Chapter 段落，角色是'想学这个主题的初学者'。",
        }.get(repo_kind, "")

        prompt = f"""你是一个专业的 JSON 数据生成 API。你必须严格按照 JSON 格式输出，绝不能包含任何解释性文字。

【任务】
根据下面的 GitHub 仓库信息，提取一个具体的实战场景。

【约束】
- {kind_hint}
- role / pain / before 里的数字必须有素材包依据，找不到就写"未说明"。
- 如果找不到场景，只输出 {{}}。

【输出格式（必须严格遵循，不要用 Markdown 代码块包裹）】
{{
  "role": "谁在用（具体到职业+团队规模）",
  "pain": "具体痛点（带数字或具体动作）",
  "scene": "使用场景一句话",
  "before": "用之前流程（3-5步）",
  "after_hint": "素材包声称的效果（没有写未说明）",
  "evidence": "场景依据"
}}

仓库：{full_name}
描述：{description}
Topics：{topics}
素材包（事实来源）：
{readme}

JSON:"""

        raw = self._llm_generate(prompt, temperature=0.4, max_tokens=800)
        if not raw:
            return {}

        m = re.search(r"\{.*\}", raw, re.DOTALL)
        if not m:
            logger.warning(f"⚠️ 场景抽取：未找到 JSON 对象，原始返回 {len(raw)} 字")
            return {}

        try:
            data = json.loads(m.group())
        except Exception as e:
            logger.warning(f"⚠️ 场景 JSON 解析失败: {e}，原始返回: {raw[:200]}")
            return {}

        role = data.get("role") or data.get("角色") or data.get("user") or ""
        pain = data.get("pain") or data.get("痛点") or data.get("problem") or ""
        scene = data.get("scene") or data.get("场景") or ""

        if not role and isinstance(data.get("scenario"), dict):
            nested = data["scenario"]
            role = nested.get("role") or nested.get("角色") or ""
            pain = nested.get("pain") or nested.get("痛点") or ""
            scene = nested.get("scene") or nested.get("场景") or ""

        if not role or not pain:
            logger.warning(f"⚠️ 场景字段缺失：role={role!r}, pain={pain!r}，原始 keys: {list(data.keys())}")
            return {}

        return {
            "role": role,
            "pain": pain,
            "scene": scene or "日常开发里的一个环节",
            "before": data.get("before") or data.get("之前") or "未说明",
            "after_hint": data.get("after_hint") or data.get("效果") or "未说明",
            "evidence": data.get("evidence") or data.get("依据") or "基于素材包描述",
        }

    # ---------- 标题兜底工具 ----------
    @staticmethod
    def _fallback_title(repo_info: Dict[str, Any], scenario: Dict[str, str]) -> str:
        repo_short = (repo_info.get("full_name") or "这个项目").split("/")[-1]
        pain = re.sub(r"[，。；：、\s]+", "", (scenario.get("pain") or ""))[:18]
        stars = int(repo_info.get("stars") or 0)
        if pain:
            return f"{repo_short}：专治{pain}"[:34]
        if stars >= 10000:
            return f"{stars // 10000}万 Star 的 {repo_short}，强在哪"[:34]
        desc = re.sub(r"\s+", " ", (repo_info.get("description") or "")).strip()
        if desc:
            return f"{repo_short}：{desc}"[:34].rstrip("，。")
        return f"开源项目 {repo_short} 值不值得用"

    def _ensure_h1(self, article: str, repo_info: Dict[str, Any], scenario: Dict[str, str]) -> str:
        if not article:
            return article

        lines = article.split("\n", 1)
        first = lines[0].strip()
        rest = lines[1] if len(lines) > 1 else ""

        if not first.startswith("# "):
            title = self._fallback_title(repo_info, scenario)
            logger.info(f"⚠️ 模型未输出 H1，已补标题: {title}")
            return f"# {title}\n\n{article.strip()}"

        h1 = first[2:].strip()

        if h1 in TITLE_BLACKLIST:
            better = self._fallback_title(repo_info, scenario)
            logger.info(f"⚠️ H1 命中黑名单「{h1}」，已替换为: {better}")
            return f"# {better}\n{rest}"

        if len(h1) > 40 or h1 == repo_info.get("full_name"):
            better = self._fallback_title(repo_info, scenario)
            logger.info(f"⚠️ H1 长度超限 ({len(h1)} 字)，已自动截断为: {better}")
            return f"# {better}\n{rest}"

        return article


    # ---------- v1.5.0 质量门：README 节选 / 标题候选 / 完整性校验 / 续写补全 ----------
    @staticmethod
    def _readme_excerpt(repo_info: Dict[str, Any], limit: int = 9000) -> str:
        """智能节选：去徽章/图片/HTML，优先保留功能/安装/用法章节，而非只取开头。"""
        raw = repo_info.get("readme") or ""
        if not raw:
            return ""
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", raw)          # 图片/徽章
        text = re.sub(r"<[^>]+>", " ", text)                          # HTML 标签
        text = re.sub(r"\n{3,}", "\n\n", text)
        if len(text) <= limit:
            return text.strip()
        parts = [text[:2500]]
        wanted = ("feature", "quickstart", "getting started", "install", "usage",
                  "example", "how to", "功能", "特性", "安装", "使用", "快速开始", "上手")
        sections = re.split(r"(?=^#{1,3} )", text, flags=re.M)
        for sec in sections:
            head = sec[:80].lower()
            if any(w in head for w in wanted):
                parts.append(sec[:1800])
            if sum(len(x) for x in parts) >= limit:
                break
        out = "\n\n".join(parts)
        return out[:limit].strip()

    @staticmethod
    def _title_score(title: str, repo_info: Dict[str, Any]) -> float:
        t = (title or "").strip()
        if not t:
            return -999
        score = 0.0
        n = len(t)
        # v1.6.0 放宽：公众号标题可更长，14-34 字满分，长钩子不重罚
        if 14 <= n <= 34:
            score += 20
        elif 10 <= n < 14 or 34 < n <= 40:
            score += 12
        elif 8 <= n < 10 or 40 < n <= 48:
            score += 4
        else:
            score -= 15
        if re.search(r"\d", t):
            score += 10                      # 数字钩子
        if any(k in t for k in ("不", "别", "终于", "一条命令", "分钟", "秒", "本地", "免费", "开源")):
            score += 8                       # 痛点/对比/场景钩子
        if "，" in t or "," in t or "：" in t or "?" in t or "？" in t:
            score += 5
        if n >= 18 and ("，" in t or "：" in t):
            score += 6                       # 场景+痛点+结果的长钩子结构
        repo_short = (repo_info.get("full_name") or "").split("/")[-1]
        if repo_short and repo_short.lower() in t.lower():
            score += 4
        for bad in ("核弹", "杀疯", "神级", "必看", "震惊", "颠覆", "炸裂", "推荐", "盘点", "...", "…"):
            if bad in t:
                score -= 15                  # 标题党/截断痕迹
        if t == repo_info.get("full_name"):
            score -= 50
        return score

    def _generate_title(self, repo_info, scenario) -> str:
        full_name = repo_info.get("full_name", "")
        prompt = f"""给一篇 GitHub 开源项目公众号文章起标题，只输出 5 个候选，每行一个，不要编号不要解释。
要求：
- 每个 14-34 字（公众号可放宽），有钩子但不标题党：可用「场景+痛点+结果」长钩子，如「本地跑大模型总爆显存？这个开源工具一条命令搞定」。
- 数字只能用下面给的 Star 数或描述里已有的，不许编造效果数字。
- 禁止：核弹、杀疯、神级、必看、震惊、颠覆、推荐、盘点。
- 好例子风格：「一条命令，本地跑起大模型」「37万星！别再瞎学技术了」「不越狱不改网，本机模拟 GPS」
仓库：{full_name}（Star {repo_info.get('stars', 0)}，语言 {repo_info.get('language','')}，Topics {", ".join(repo_info.get('topics', []))}）
描述：{repo_info.get('description','')}
最新Release：{(repo_info.get('latest_release') or {}).get('tag','无')}；关键目录：{", ".join((repo_info.get('key_dirs') or [])[:8])}
读者痛点：{scenario.get('pain','')}
使用场景：{scenario.get('scene','')}"""
        raw = self._llm_generate(prompt, temperature=0.8, max_tokens=400)
        cands = []
        for line in (raw or "").splitlines():
            t = re.sub(r"^[0-9\-\*\.\s#]+", "", line).strip().strip("<>")
            if 8 <= len(t) <= 48 and not any(b in t for b in ("核弹","杀疯","神级","必看","震惊","颠覆","炸裂")):
                cands.append(t)
        cands.append(self._fallback_title(repo_info, scenario))
        best = max(cands, key=lambda t: self._title_score(t, repo_info))
        logger.info(f"🏷️ 标题候选 {cands} → 选用「{best}」(分 {self._title_score(best, repo_info):.0f})")
        return best

    def _validate_article(self, article: str, repo_info: Dict[str, Any]) -> List[str]:
        """完整性校验，返回问题列表；空列表才允许发布。"""
        issues = []
        if not article or not article.strip():
            return ["正文为空"]
        lines = article.strip().splitlines()
        title = lines[0].replace("# ", "").strip() if lines and lines[0].startswith("# ") else ""
        if not title:
            issues.append("缺 H1 标题")
        elif title == repo_info.get("full_name"):
            issues.append("标题只是仓库名")
        elif len(title) < 8 or len(title) > 40 or title.endswith("...") or title.endswith("…"):
            issues.append(f"标题长度/截断不合格：{title!r}")
        if repo_info.get("material_chars") is not None:
            issues.extend(self._material_issues(repo_info))
        body = "\n".join(lines[1:])
        body_chars = len(re.sub(r"\s|!\[[^\]]*\]\([^)]*\)", "", body))
        if body_chars < int(self.config.get("min_article_chars", 1400)):
            issues.append(f"正文太短：{body_chars} 字 < {self.config.get('min_article_chars', 1400)}")
        sections = re.findall(r"^## ", body, flags=re.M)
        if len(sections) < int(self.config.get("min_sections", 5)):
            issues.append(f"小节太少：{len(sections)} < {self.config.get('min_sections', 5)}")
        groups = {
            "是什么/解决什么": ("是什么", "解决", "痛点", "为什么"),
            "亮点": ("亮点", "为什么值得", "区别", "优势", "强在"),
            "怎么用": ("怎么用", "上手", "关键步骤", "安装", "使用方式", "跑起来"),
            "适合谁": ("适合谁", "适合", "不适合"),
        }
        for name, kws in groups.items():
            if not any(k in body for k in kws):
                issues.append(f"缺章节内容：{name}")
        url = repo_info.get("html_url") or ""
        if url and url not in article:
            issues.append("缺仓库链接")
        tail = article.strip().rstrip("`>*_ ")
        if tail and tail[-1] not in "。！？.!?）)】》\"'":
            issues.append(f"疑似截断，结尾是：…{tail[-30:]!r}")
        if "未做完整实测" not in article and "基于" not in tail[-200:]:
            issues.append("缺文末来源说明")
        return issues

    def _repair_article(self, article: str, repo_info, scenario) -> str:
        """截断/缺章时让模型续写补全，最多 max_repair_rounds 轮。"""
        for rnd in range(1, int(self.config.get("max_repair_rounds", 2)) + 1):
            issues = self._validate_article(article, repo_info)
            if not issues:
                return article
            logger.warning(f"⚠️ 文章质量不合格（第{rnd}轮补全）：{issues}")
            prompt = f"""下面这篇公众号文章不完整，问题：{'；'.join(issues)}。
请只输出【续写补全部分】（不要重复已有内容，不要输出标题），把文章补完整：
- 若上文在句中截断，先把那句话自然接完。
- 补齐缺失小节（用 ## 标题）：是什么/解决什么、亮点、怎么上手、适合谁/不适合谁。
- 最后必须有仓库链接 {repo_info.get('html_url','')} 和一行：> 本文基于 {repo_info.get('full_name','')} 的 README、Release 与公开信息整理，未做完整实测，关键步骤仅供参考。
- 补全部分至少 600 字，事实只依据下面素材包，不编造数字/功能/命令。
素材包：
{self._material_excerpt(repo_info, 10000)}

已有文章结尾（从这里往下接）：
…{article[-800:]}"""
            cont = self._llm_generate(prompt, temperature=0.6, max_tokens=3000)
            if not cont or len(cont.strip()) < 100:
                logger.error("❌ 补全生成失败/太短")
                break
            cont = re.sub(r"^```(?:markdown|md)?\s*\n", "", cont.strip())
            cont = re.sub(r"\n```\s*$", "", cont)
            article = article.rstrip() + "\n\n" + cont.strip()
        return article

    # ---------- 文章生成 ----------
    def generate_article(
        self,
        repo_info: Dict[str, Any],
        scenario: Dict[str, str] = None,
        repo_kind: str = "devtool",
    ) -> str:
        scenario = scenario or {}
        if not scenario.get("role") or not scenario.get("pain"):
            logger.warning("⚠️ 场景抽取为空，回退到介绍文模式（同样过质量门）")
            return self._generate_intro_article(repo_info)

        full_name = repo_info.get("full_name", "未知仓库")
        title = self._generate_title(repo_info, scenario)
        prompt = f"""你是一个在一线写代码的工程师，写一篇公众号文章。不是项目介绍文，而是"我用这个仓库解决了什么具体问题"的实战复盘。
标题已定，第一行必须原样输出：# {title}
第二行输出一句话摘要：> 摘要：用 40-70 字说清这项目解决什么、适合谁。
结构必须按下面 6 节，每节用 ## 二级标题，一节都不能少：
## 痛点：{scenario.get('role','')} 遇到「{scenario.get('pain','')}」，写出具体动作和耗时
## 之前我们是怎么做的：{scenario.get('before','未说明')}，3-5 步，写出笨拙感
## 为什么最后选了这个项目：对比 2 个替代方案，说清取舍，这也是它的亮点所在
## 怎么上手（关键步骤）：3-5 步，每步说清做什么、为什么；命令只写素材包里有的
## 跑完之后：只写素材包能支撑的效果，没说的用"按项目文档描述，可以……"，不编数字
## 适合谁 / 不适合谁：明确边界，别当广告
最后单独一行仓库链接：{repo_info.get('html_url','')}
再加一行：> 本文基于 {full_name} 的 README、Release 与公开信息整理，未做完整实测，关键步骤仅供参考。
要求：全文 1600-2200 字，中文，语气像技术群里跟同事讲；禁止"赋能/闭环/抓手"；禁止编造实测数字；必须写完整、结尾是完整句号，不许中途停笔。
仓库：{full_name}，Star {repo_info.get('stars',0)}，语言 {repo_info.get('language','')}，Topics {", ".join(repo_info.get('topics', []))}
描述：{repo_info.get('description','')}
场景依据：{scenario.get('evidence','基于素材包描述')}；README 声称效果：{scenario.get('after_hint','未说明')}
素材包（唯一事实来源，只用其中事实，不编造数字/功能）：
{self._material_excerpt(repo_info)}"""
        article = self._llm_generate(prompt, temperature=0.7, max_tokens=5000)
        if not article:
            logger.warning("⚠️ 正文生成失败，回退介绍文模式")
            return self._generate_intro_article(repo_info)
        article = re.sub(r"^```(?:markdown|md)?\s*\n", "", article.strip())
        article = re.sub(r"\n```\s*$", "", article)
        # 强制使用已选标题
        lines = article.splitlines()
        if lines and lines[0].startswith("# "):
            lines[0] = f"# {title}"
            article = "\n".join(lines)
        else:
            article = f"# {title}\n\n{article}"
        return self._repair_article(article, repo_info, scenario)

    def _generate_intro_article(self, repo_info: Dict[str, Any]) -> str:
        full_name = repo_info.get("full_name", "未知仓库")
        title = self._generate_title(repo_info, {})
        prompt = f"""你是一个技术博主，写一篇 GitHub 开源项目公众号文章，结构完整、不许中途停笔。
标题已定，第一行原样输出：# {title}
第二行：> 摘要：40-70 字说清解决什么、适合谁。
正文 6 节（## 标题，一节不能少）：
## 这是什么，解决什么问题
## 为什么值得看（亮点）：和同类比区别在哪
## 怎么上手：安装/运行步骤，只写素材包里有的命令
## 实际能怎么用：2-3 个具体场景
## 适合谁 / 不适合谁
## 链接与提醒
最后单独一行：{repo_info.get('html_url','')}
再加：> 本文基于 {full_name} 的 README、Release 与公开信息整理，未做完整实测，关键步骤仅供参考。
全文 1500-2000 字，通俗易懂，不编造数字和功能，结尾完整句号。
仓库：{full_name}，Star {repo_info.get('stars',0)}，语言 {repo_info.get('language','')}，标签 {", ".join(repo_info.get('topics', []))}
描述：{repo_info.get('description','')}
素材包（唯一事实来源，只用其中事实，不编造数字/功能）：
{self._material_excerpt(repo_info)}"""
        article = self._llm_generate(prompt, temperature=0.7, max_tokens=5000)
        if not article:
            logger.error("❌ 介绍文生成也失败，返回空（上层换仓库/报错，绝不发布残稿）")
            return ""
        article = re.sub(r"^```(?:markdown|md)?\s*\n", "", article.strip())
        article = re.sub(r"\n```\s*$", "", article)
        lines = article.splitlines()
        if lines and lines[0].startswith("# "):
            lines[0] = f"# {title}"
            article = "\n".join(lines)
        else:
            article = f"# {title}\n\n{article}"
        return self._repair_article(article, repo_info, {})

    # ---------- 插图 prompt 提炼 ----------
    def _generate_illustration_prompts(
        self,
        repo_info: Dict[str, Any],
        article: str,
        count: int = 3,
        repo_kind: str = "devtool",
    ) -> List[str]:
        if count <= 0:
            return []

        full_name = repo_info.get("full_name", "")
        article_excerpt = article[:800].replace("\n", " ")

        style_hint = {
            "devtool": "abstract tech illustration, geometric shapes, glowing nodes, cyber security concept, dark background, no text, no UI",
            "infra":   "cloud infrastructure concept art, glowing server nodes, data streams, high tech, no text, no charts",
            "app":     "clean product concept illustration, soft gradients, flat design, light background, no text, no screenshot",
            "library": "abstract modular structure, glowing 3D blocks, isometric tech art, clean background, no text, no code",
            "tutorial":"learning journey concept, floating books and abstract lightbulbs, flat design, no text",
        }.get(repo_kind, "clean technical illustration, light background, no text")

        prompt = f"""You are an illustrator. Based on the following tech article, write {count} English prompts for AI image generation.
Requirements:
1. Each prompt <= 30 English words.
2. Style: {style_hint}.
3. Theme should relate to the repo's purpose or use case.
4. **STRICT RULE: Absolutely NO TEXT, NO LETTERS, NO WORDS, NO CODE, NO FLOWCHARTS with boxes.** Use only abstract shapes and glowing lines.
5. Output ONLY a JSON array, e.g.: ["prompt 1", "prompt 2", "prompt 3"]

Repo: {full_name}
Article excerpt: {article_excerpt}

JSON array:"""

        raw = self._llm_generate(prompt, temperature=0.8, max_tokens=500)

        if raw:
            m = re.search(r"\[.*\]", raw, re.DOTALL)
            if m:
                try:
                    arr = json.loads(m.group())
                    arr = [str(x).strip() for x in arr if str(x).strip()]
                    if arr:
                        return arr[:count]
                except json.JSONDecodeError:
                    pass

        return [
            f"abstract tech diagram inspired by {full_name}, clean minimal, "
            f"light background, no text, no code"
        ]

    # ---------- 插图生成 ----------
    def _generate_illustrations(self, prompts: List[str], save_dir: Path) -> List[Path]:
        if not prompts:
            return []

        save_dir.mkdir(parents=True, exist_ok=True)
        paths: List[Path] = []

        try:
            from api_engines import create_engine
            from config.settings import settings

            engine_name = self.config.get("illustration_engine", "agnes")

            if engine_name == "agnes":
                engine_cfg = {
                    "AGNES_API_KEY": settings.agnes_api_key,
                    "AGNES_BASE_URL": settings.agnes_base_url,
                    "AGNES_IMAGE_MODEL": settings.agnes_image_model,
                }
            elif engine_name == "pollinations":
                engine_cfg = {"POLLINATIONS_MODEL": settings.pollinations_model}
            elif engine_name == "siliconflow":
                engine_cfg = {
                    "SILICONFLOW_API_KEY": settings.siliconflow_api_key,
                    "SILICONFLOW_MODEL": settings.siliconflow_model,
                }
            else:
                logger.warning(f"不支持的插图引擎: {engine_name}")
                return []

            engine = create_engine(engine_name, engine_cfg)
            if engine is None:
                logger.warning(f"插图引擎初始化失败: {engine_name}")
                return []

            w = self.config["illustration_width"]
            h = self.config["illustration_height"]

            for i, prompt in enumerate(prompts, 1):
                try:
                    logger.info(f"🎨 生成插图 [{i}/{len(prompts)}]: {prompt[:60]}...")
                    img = engine.generate_single(
                        prompt=prompt,
                        negative="text, watermark, signature, ui, code, letters, words, numbers, logo",
                        width=w,
                        height=h,
                        steps=20,
                        cfg=7.5,
                    )
                    path = save_dir / f"illustration_{i:02d}.png"
                    img.save(path, "PNG", optimize=True)
                    paths.append(path)
                    time.sleep(1)
                except Exception as e:
                    logger.warning(f"⚠️ 插图 {i} 生成失败: {e}")
                    continue
        except Exception as e:
            logger.error(f"❌ 插图生成流程异常: {e}")

        return paths

    # ---------- 插图插入 ----------
    def _insert_illustrations(self, article: str, image_paths: List[Path]) -> str:
        if not image_paths:
            return article

        lines = article.split("\n")
        result: List[str] = []
        img_idx = 0
        n = len(image_paths)
        head_seen = False

        for line in lines:
            if (not head_seen) and line.startswith("# ") and not line.startswith("## "):
                result.append(line)
                if img_idx < n:
                    result.extend(["", f"![illustration](assets/{image_paths[img_idx].name})", ""])
                    img_idx += 1
                head_seen = True
                continue

            if line.startswith("## ") and img_idx < n:
                result.extend(["", f"![illustration](assets/{image_paths[img_idx].name})", ""])
                img_idx += 1

            result.append(line)

        if img_idx < n:
            result.extend(["", f"![illustration](assets/{image_paths[img_idx].name})", ""])
            if n - img_idx - 1 > 0:
                logger.warning(f"⚠️ 有 {n - img_idx - 1} 张插图未能插入，已丢弃")

        return "\n".join(result)

    # ---------- 封面 ----------
    def _fetch_cover_image(self, repo_info: Dict[str, Any], save_dir: Path) -> Optional[Path]:
        full_name = repo_info.get("full_name") or ""
        if "/" not in full_name:
            return None

        owner, repo = full_name.split("/", 1)

        local_cover = Path(self.config["output_dir"]) / "covers" / f"{owner}_{repo}.png"
        if local_cover.exists():
            logger.info(f"✅ 使用本地高清封面: {local_cover}")
            return local_cover

        og_url = f"https://opengraph.githubassets.com/1/{owner}/{repo}"
        save_dir.mkdir(parents=True, exist_ok=True)
        cover_path = save_dir / "cover.png"

        try:
            from PIL import Image
            import io as _io

            resp = requests.get(og_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=20)
            resp.raise_for_status()
            img = Image.open(_io.BytesIO(resp.content)).convert("RGB")

            w, h = img.size
            target_ratio = 2.35
            if w / h > target_ratio:
                new_w = int(h * target_ratio)
                left = (w - new_w) // 2
                img = img.crop((left, 0, left + new_w, h))
            else:
                new_h = int(w / target_ratio)
                top = (h - new_h) // 2
                img = img.crop((0, top, w, top + new_h))

            img = img.resize((900, 383), Image.Resampling.LANCZOS)
            img.save(cover_path, "PNG", optimize=True)
            return cover_path
        except Exception as e:
            logger.warning(f"⚠️ 封面下载/处理失败: {e}")
            return None

    # ---------- 发布到微信 ----------
    def publish_to_wechat(
        self,
        article_md: str,
        repo_info: Optional[Dict[str, Any]] = None,
        cover_image: Optional[Path] = None,
        work_dir: Optional[Path] = None,
        theme: Optional[str] = None,
    ) -> bool:
        if repo_info:
            issues = self._validate_article(article_md, repo_info)
            if issues:
                logger.error(f"❌ 发布前质量门拦截：{issues}")
                return False
        try:
            from skills.wechat_formatter import WechatFormatter

            if work_dir is None:
                work_dir = Path(self.config["output_dir"]) / "tmp" / datetime.now().strftime("%Y%m%d_%H%M%S")
            work_dir = Path(work_dir)
            assets_dir = work_dir / "assets"
            assets_dir.mkdir(parents=True, exist_ok=True)

            if cover_image and cover_image.exists():
                target = assets_dir / cover_image.name
                if cover_image != target and not target.exists():
                    shutil.copy2(cover_image, target)

            md_file = work_dir / "article.md"
            if not md_file.exists():
                md_file.write_text(article_md, encoding="utf-8")

            cover_path = cover_image if cover_image and cover_image.exists() else None

            footer_path = self._get_footer_image()

            fmt = WechatFormatter()
            fmt_kwargs = {
                "theme": theme or self.config.get("wechat_theme") or "newspaper",
                "open": False,
            }
            if footer_path and footer_path.exists():
                fmt_kwargs["footer_image"] = str(footer_path)
                fmt_kwargs["footer_alt"] = self.config["footer_alt"]

            result = fmt.format(str(md_file), **fmt_kwargs)
            if result.get("status") != "success":
                logger.error(f"排版失败: {result.get('error')}")
                return False

            article_dir = Path(result["result"]["article_dir"])

            if self.config.get("wechat_publish", True):
                if cover_path and cover_path.exists():
                    images_dir = article_dir / "images"
                    images_dir.mkdir(parents=True, exist_ok=True)
                    target = images_dir / cover_path.name
                    if not target.exists():
                        shutil.copy2(cover_path, target)

                pub_result = fmt.publish(str(article_dir))
                if pub_result.get("status") == "success":
                    logger.info("✅ 已发布到公众号草稿箱")
                    return True
                else:
                    logger.error(f"❌ 发布失败: {pub_result.get('error')}")
                    return False
            else:
                logger.info(f"排版完成，未发布。输出目录: {article_dir}")
                return False

        except Exception as e:
            logger.error(f"发布到微信失败: {e}")
            import traceback
            traceback.print_exc()
            return False

    def _get_footer_image(self) -> Optional[Path]:
        rel = self.config.get("footer_image")
        if not rel:
            return None
        p = Path(rel)
        if not p.is_absolute():
            p = PROJECT_ROOT / p
        return p if p.exists() else None

    # ---------- 主入口 ----------
    def execute(self, **kwargs) -> Dict[str, Any]:
        start_time = time.time()
        logger.info(f"执行技能: {self.name} (v{self.version})")

        work_dir: Optional[Path] = None
        archive_md: Optional[Path] = None

        try:
            repos = self.fetch_trending_repos()
            if not repos:
                return {"status": "error", "error": "未获取到任何仓库"}

            history = self._load_history()
            max_retry = int(self.config.get("max_title_retry", 1)) + int(self.config.get("quality_retry_repos", 2))

            tried: set = set()
            repo: Optional[Dict[str, str]] = None
            details: Dict[str, Any] = {}
            repo_kind = "devtool"
            scenario: Dict[str, str] = {}
            article = ""
            full_name = ""

            # ---- 选仓 + 生成 + 标题重复检测（最多尝试 max_retry+1 次）----
            for attempt in range(max_retry + 1):
                repo = self.pick_repo(repos, exclude=tried)
                if not repo:
                    if attempt == 0:
                        return {"status": "error", "error": "没有可用仓库"}
                    logger.warning("⚠️ 重试后仍无可用仓库，使用上一次结果兜底")
                    break

                owner, repo_name = repo["owner"], repo["repo"]
                full_name = f"{owner}/{repo_name}"
                tried.add(full_name)
                logger.info(f"今日推荐（第 {attempt + 1} 次尝试）: {full_name}")

                details = self.get_repo_details(owner, repo_name)
                if not details.get("full_name"):
                    logger.warning(f"⚠️ 无法获取仓库详情，跳过: {full_name}")
                    continue

                mat_issues = self._material_issues(details)
                if mat_issues:
                    logger.error(f"❌ 素材不足，换仓库重试：{mat_issues}")
                    continue

                repo_kind = self._classify_repo(details)

                scenario = self._extract_scenario(details, repo_kind=repo_kind)
                logger.info(
                    f"🎯 场景抽取: {scenario.get('role', '（空，走介绍文）')} / "
                    f"{scenario.get('pain', '')}"
                )

                article = self.generate_article(details, scenario=scenario, repo_kind=repo_kind)
                if not article:
                    logger.warning("⚠️ 文章生成失败，换仓库重试")
                    continue

                # 质量门：不完整绝不发布，换仓库重试
                issues = self._validate_article(article, details)
                if issues:
                    logger.error(f"❌ 文章质量不合格，换仓库重试：{issues}")
                    article = ""
                    continue

                # 标题级重复检测
                title = article.split("\n", 1)[0].replace("# ", "").strip()
                old_titles = history.get(full_name, {}).get("titles", [])
                if old_titles and any(self._title_similar(title, t) for t in old_titles):
                    logger.warning(
                        f"⚠️ 标题与历史重复：{title!r}，"
                        f"同仓库历史标题：{old_titles}，换仓库重试"
                    )
                    article = ""
                    continue

                break  # 成功

            if not article or not details.get("full_name"):
                return {"status": "error", "error": "所有候选都未能生成完整合格的文章（已拦截残稿，未发布）"}

            work_dir = Path(self.config["output_dir"]) / "tmp" / datetime.now().strftime("%Y%m%d_%H%M%S")
            assets_dir = work_dir / "assets"
            assets_dir.mkdir(parents=True, exist_ok=True)

            # 插图
            illustration_paths: List[Path] = []
            try:
                prompts = self._generate_illustration_prompts(
                    details, article, count=self.config["illustration_count"], repo_kind=repo_kind,
                )
                if prompts:
                    illustration_paths = self._generate_illustrations(prompts, assets_dir)
            except Exception as e:
                logger.warning(f"⚠️ 插图流程失败，继续无图文章: {e}")

            if illustration_paths:
                article = self._insert_illustrations(article, illustration_paths)

            md_file = work_dir / "article.md"
            md_file.write_text(article, encoding="utf-8")

            # 封面
            cover = self._fetch_cover_image(details, assets_dir)
            if not cover and illustration_paths:
                cover = illustration_paths[0]

            # 主题
            theme = self.config.get("wechat_theme") or THEME_BY_KIND.get(repo_kind, "newspaper")
            logger.info(f"🎨 排版主题: {theme}")

            illustration_str_paths = [str(p) for p in illustration_paths]

            # 发布
            published = self.publish_to_wechat(
                article_md=article,
                repo_info=details,
                cover_image=cover,
                work_dir=work_dir,
                theme=theme,
            )

            # 归档
            archive_dir = PROJECT_ROOT / "output" / "github_repo_daily" / "archive" / datetime.now().strftime("%Y%m%d")
            archive_dir.mkdir(parents=True, exist_ok=True)
            archive_md = archive_dir / f"{repo_name}.md"
            try:
                shutil.copy2(md_file, archive_md)
                logger.info(f"📦 已归档: {archive_md}")
            except Exception as e:
                logger.warning(f"⚠️ 归档失败: {e}")
                archive_md = md_file

            # ==================== 同步到 Hexo 博客 ====================
            try:
                blog_repo = Path("E:/SD_OpenVINO/austinnie.github.io")
                posts_dir = blog_repo / "source" / "_posts"
                post_image_dir = blog_repo / "source" / "images" / repo_name

                if self.config.get('wechat_publish', True) and blog_repo.exists() and posts_dir.exists():
                    safe_filename = re.sub(r'[^a-zA-Z0-9_-]', '', repo_name) + ".md"
                    hexo_post_path = posts_dir / safe_filename

                    md_content = archive_md.read_text(encoding="utf-8")

                    if illustration_paths:
                        post_image_dir.mkdir(parents=True, exist_ok=True)
                        for img_path in illustration_paths:
                            target_img_path = post_image_dir / img_path.name
                            shutil.copy2(img_path, target_img_path)
                            old_ref = f"assets/{img_path.name}"
                            new_ref = f"/images/{repo_name}/{img_path.name}"
                            md_content = md_content.replace(old_ref, new_ref)
                        logger.info(f"🖼️ 已同步 {len(illustration_paths)} 张图片到博客目录: /images/{repo_name}/")

                    lines = md_content.split("\n")
                    title_line = lines[0].replace("# ", "").strip()
                    body_content = "\n".join(lines[1:]).strip()
                    body_content += "\n\n---\n\n![关注公众号](/images/footer.png)\n"

                    date_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    hexo_content = f"""---
title: "{title_line}"
date: {date_str}
tags: [GitHub, 技术分享]
---

{body_content}
"""
                    hexo_post_path.write_text(hexo_content, encoding="utf-8")
                    logger.info(f"✅ 已同步到 Hexo 博客（含 Footer 图）: {hexo_post_path}")

                    import subprocess
                    subprocess.run(["git", "add", "."], cwd=blog_repo, check=True)
                    subprocess.run(["git", "commit", "-m", f"auto: 发布文章 {repo_name}"], cwd=blog_repo, check=True)
                    subprocess.run(["git", "push", "origin", "master"], cwd=blog_repo, check=True)
                    logger.info("🚀 博客已自动推送到 GitHub，Actions 正在部署...")
                else:
                    logger.warning(f"⚠️ 找不到博客仓库路径或 _posts 目录，跳过同步: {blog_repo}")
            except Exception as e:
                logger.error(f"❌ 同步到 Hexo 博客失败: {e}")
            # ===================================================================

            # ---- v1.4.0：写 history（仓库 + 标题 + 日期）----
            today = datetime.now().strftime("%Y-%m-%d")
            entry = history.setdefault(full_name, {"last_date": "1970-01-01", "titles": []})
            entry["last_date"] = today
            article_title = article.split("\n", 1)[0].replace("# ", "").strip()
            if article_title and article_title not in entry["titles"]:
                entry["titles"].append(article_title)
            self._save_history(history)
            logger.info(f"📝 history 已更新：{full_name} → {today}（共 {len(history)} 条）")

            elapsed = time.time() - start_time

            if published:
                status = "success"
            elif not self.config.get("wechat_publish", True):
                status = "success"
            else:
                status = "partial_success"

            return {
                "status": status,
                "result": {
                    "repo": full_name,
                    "repo_url": details.get("html_url"),
                    "repo_kind": repo_kind,
                    "theme": theme,
                    "article_path": str(archive_md),
                    "illustrations": illustration_str_paths,
                    "published": published,
                    "elapsed": f"{elapsed:.2f}s",
                },
                "metadata": {"skill": self.name, "version": self.version},
            }

        except Exception as e:
            logger.error(f"执行失败: {e}")
            import traceback
            traceback.print_exc()
            return {"status": "error", "error": str(e), "skill": self.name}

        finally:
            if work_dir is not None:
                try:
                    if work_dir.exists():
                        shutil.rmtree(work_dir, ignore_errors=True)
                        logger.info(f"🧹 已清理临时目录: {work_dir}")
                except Exception as e:
                    logger.warning(f"⚠️ 清理临时目录失败: {e}")
