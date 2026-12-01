#!/usr/bin/env python
"""GitHub 仓库每日推荐 CLI（适配 skill v1.4.0）

位置：skills/github_repo_daily/github_repo_daily_cli.py
     与 skill.py 同级，通过 `from skills.github_repo_daily import GitHubRepoDaily` 调用。
"""

import sys
import argparse
from pathlib import Path

# 本文件位于 skills/github_repo_daily/，parents[2] 即项目根
project_root = Path(__file__).resolve().parents[2]
if str(project_root) not in sys.path:
    sys.path.insert(0, str(project_root))

from skills.github_repo_daily import GitHubRepoDaily


def main():
    parser = argparse.ArgumentParser(description="GitHub 仓库每日推荐")

    # ---- v1.3.0 原有参数 ----
    parser.add_argument("--no-publish", action="store_true", help="不发布到微信公众号")
    parser.add_argument(
        "--theme", default=None,
        help="微信排版主题（不传则按仓库类型自动选：devtool/infra/library→github, app→magazine, tutorial→newspaper）",
    )
    parser.add_argument(
        "--backends", default=None,
        help="覆盖 LLM 后端优先级，逗号分隔（如 agnes,ollama）。不传则走 LLM_BACKENDS / GH_DAILY_LLM_BACKENDS",
    )

    # ---- v1.4.0 去重参数 ----
    parser.add_argument(
        "--exclude-recent-days", type=int, default=None, metavar="N",
        help="最近 N 天内推荐过的仓库尽量不重复（默认 7）",
    )
    parser.add_argument(
        "--max-title-retry", type=int, default=None, metavar="N",
        help="标题与历史重复时，换仓库重试的最大次数（默认 1）",
    )
    parser.add_argument(
        "--blocklist", default=None,
        help='永久排除的仓库，逗号分隔，如 "nginx/nginx,mvanhorn/last30days-skill"',
    )

    args = parser.parse_args()

    config = {
        "wechat_publish": not args.no_publish,
        # ✅ 不传 --theme 时保持 None，让 skill 里的 THEME_BY_KIND 生效
        "wechat_theme": args.theme,
    }
    if args.backends:
        config["llm_backends"] = [b.strip() for b in args.backends.split(",") if b.strip()]
    if args.exclude_recent_days is not None:
        config["exclude_recent_days"] = args.exclude_recent_days
    if args.max_title_retry is not None:
        config["max_title_retry"] = args.max_title_retry
    if args.blocklist:
        config["manual_blocklist"] = [b.strip() for b in args.blocklist.split(",") if b.strip()]

    skill = GitHubRepoDaily(config)
    result = skill.execute()

    if result["status"] in ("success", "partial_success"):
        r = result["result"]
        print(f"✅ 推荐仓库: {r['repo']}")
        print(f"🏷️  类型    : {r.get('repo_kind', '-')}")
        print(f"🎨 主题    : {r.get('theme', '-')}")
        print(f"📄 文章    : {r['article_path']}")
        print(f"🖼️  配图    : {len(r.get('illustrations', []))} 张")
        print(f"📤 已发布  : {r['published']}")
        print(f"⏱️  耗时    : {r.get('elapsed', '-')}")
    else:
        print(f"❌ 失败: {result.get('error')}")


if __name__ == "__main__":
    main()