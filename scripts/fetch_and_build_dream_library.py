from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent if SCRIPT_DIR.name == "scripts" else SCRIPT_DIR
VENDOR = ROOT / "vendor" / "zhihu-cli"
if VENDOR.exists():
    sys.path.insert(0, str(VENDOR))

from zhihu_cli.auth import cookie_str_to_dict, get_cookie_string  # noqa: E402
from zhihu_cli.client import ZhihuClient  # noqa: E402


QUESTION_ID = "24070983"
SOURCE_ANSWER_ID = "3233016795"
TARGET_COUNT = 10_000
PAGE_SIZE = 20

RAW_DIR = ROOT / "data" / "raw"
LIBRARY_DIR = ROOT / "dream_library"
BY_TAG_DIR = LIBRARY_DIR / "by_tag"
RAW_JSONL = RAW_DIR / "zhihu_24070983_answers.jsonl"
REJECTED_JSONL = LIBRARY_DIR / "rejected_answers.jsonl"
ITEMS_JSONL = LIBRARY_DIR / "dreams.jsonl"
ITEMS_MD = LIBRARY_DIR / "dreams.md"
INDEX_MD = LIBRARY_DIR / "README.md"
METADATA_JSON = LIBRARY_DIR / "metadata.json"


TAG_RULES: list[tuple[str, list[str]]] = [
    ("前世轮回", ["前世", "轮回", "投胎", "转世", "因果", "业力", "三世"]),
    ("鬼怪灵异", ["鬼", "灵异", "闹鬼", "魂", "阴间", "坟", "墓", "纸人", "僵尸"]),
    ("亲人故人", ["妈妈", "爸爸", "父亲", "母亲", "爷爷", "奶奶", "外婆", "外公", "亲人", "去世"]),
    ("死亡惊醒", ["死", "死亡", "尸体", "杀", "血", "葬", "活埋", "醒了", "吓醒"]),
    ("飞行坠落", ["飞", "坠落", "掉下", "跳楼", "悬崖", "高空", "失重"]),
    ("追逐逃亡", ["追", "逃", "跑", "躲", "抓", "追杀", "逃命"]),
    ("考试校园", ["考试", "学校", "教室", "老师", "同学", "作业", "高考", "大学"]),
    ("爱情关系", ["喜欢", "男朋友", "女朋友", "对象", "恋爱", "结婚", "前任", "爱人"]),
    ("预知现实", ["预知", "成真", "现实", "后来", "第二天", "一模一样", "应验"]),
    ("清醒梦梦中梦", ["清醒梦", "梦中梦", "知道自己在做梦", "醒不过来", "鬼压床"]),
    ("动物异形", ["猫", "狗", "蛇", "鸟", "鱼", "虫", "动物", "怪物", "龙"]),
    ("战争灾难", ["战争", "爆炸", "地震", "洪水", "末日", "灾难", "逃难"]),
    ("神佛玄学", ["佛", "菩萨", "神", "仙", "寺", "庙", "算命", "塔罗", "玄学"]),
    ("水火自然", ["水", "海", "河", "湖", "火", "雨", "雪", "风", "山"]),
    ("城市空间", ["房子", "家", "城市", "街", "楼", "电梯", "房间", "门", "路"]),
]

LOW_VALUE_PATTERNS = [
    r"^(谢邀|人在.*刚下|先占坑|占个坑|插眼|cy|mark|马克|蹲|蹲后续|不会写|不知道|没有|没做过|无|如题)[。.!！\s]*$",
    r"^(哈哈哈+|笑死|太长不看|已收藏|收藏了|关注了|求赞|点赞|赞我|前排|第一)[。.!！\s]*$",
    r"^(\d+|[.。!！?？~～、，,\s]|[哈啊嗯哦额]+)$",
]

PROMO_RE = re.compile(r"(加微|微信|QQ|私信|公众号|课程|广告|推广|链接|淘宝|闲鱼|代购|VX|v信)", re.I)
HTML_BREAK_RE = re.compile(r"</p>|<br\s*/?>|</li>|</h\d>", re.I)
HTML_TAG_RE = re.compile(r"<[^>]+>")
SPACE_RE = re.compile(r"[ \t\r\f\v]+")
BLANK_LINES_RE = re.compile(r"\n{3,}")


def strip_html(value: str) -> str:
    value = HTML_BREAK_RE.sub("\n", value or "")
    value = HTML_TAG_RE.sub("", value)
    value = html.unescape(value)
    value = value.replace("\u200b", "")
    value = SPACE_RE.sub(" ", value)
    lines = [line.strip() for line in value.splitlines()]
    value = "\n".join(line for line in lines if line)
    return BLANK_LINES_RE.sub("\n\n", value).strip()


def is_low_value(text: str) -> tuple[bool, str]:
    compact = re.sub(r"\s+", "", text).lower()
    if len(compact) < 20:
        return True, "too_short"
    if PROMO_RE.search(text):
        return True, "promo"
    if any(re.match(pattern, compact, re.I) for pattern in LOW_VALUE_PATTERNS):
        return True, "low_value_phrase"
    if len(set(compact)) <= 4 and len(compact) < 80:
        return True, "repetitive"
    dream_hits = len(re.findall(r"梦|梦见|梦到|醒|睡|前世|回溯|鬼|灵异|现实|梦里", text))
    if len(compact) < 80 and dream_hits == 0:
        return True, "not_dream_like"
    return False, ""


def detect_tags(text: str) -> list[str]:
    tags: list[str] = []
    for tag, words in TAG_RULES:
        if any(word in text for word in words):
            tags.append(tag)
    return tags or ["未分类梦境"]


def summarize(text: str, max_len: int = 90) -> str:
    first = re.split(r"[。！？\n]", text.strip(), maxsplit=1)[0].strip()
    if not first:
        first = text.strip().replace("\n", " ")
    if len(first) > max_len:
        return first[:max_len].rstrip() + "..."
    return first


def normalize_answer(raw: dict[str, Any], ordinal: int) -> dict[str, Any] | None:
    text = strip_html(raw.get("content") or raw.get("excerpt") or "")
    rejected, reason = is_low_value(text)
    if rejected:
        return {
            "rejected": True,
            "reason": reason,
            "id": str(raw.get("id", "")),
            "text": text,
        }

    author = raw.get("author") or {}
    tags = detect_tags(text)
    return {
        "rejected": False,
        "ordinal": ordinal,
        "id": str(raw.get("id", "")),
        "url": f"https://www.zhihu.com/question/{QUESTION_ID}/answer/{raw.get('id', '')}",
        "source_question_id": QUESTION_ID,
        "source_answer_id": SOURCE_ANSWER_ID,
        "author_name": author.get("name", "匿名用户"),
        "author_url_token": author.get("url_token", ""),
        "voteup_count": raw.get("voteup_count", 0),
        "comment_count": raw.get("comment_count", 0),
        "created_time": raw.get("created_time"),
        "updated_time": raw.get("updated_time"),
        "tags": tags,
        "summary": summarize(text),
        "text": text,
        "char_count": len(text),
    }


def append_jsonl(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for item in items:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")


def load_existing_raw_ids() -> set[str]:
    if not RAW_JSONL.exists():
        return set()
    ids: set[str] = set()
    with RAW_JSONL.open("r", encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                item = json.loads(line)
                ids.add(str(item.get("id", "")))
            except json.JSONDecodeError:
                continue
    return ids


def fetch_answers(target: int, sleep_seconds: float, sort_by: str) -> None:
    cookie = get_cookie_string()
    if not cookie:
        raise SystemExit("未找到知乎登录态，请先运行 zhihu login。")

    existing = load_existing_raw_ids()
    fetched_total = len(existing)
    offset = fetched_total
    print(f"已存在原始回答 {fetched_total} 条，从 offset={offset} 继续抓取。", flush=True)

    with ZhihuClient(cookie_str_to_dict(cookie)) as client:
        while fetched_total < target:
            page_limit = min(PAGE_SIZE, target - fetched_total)
            result = client.get_question_answers(
                QUESTION_ID,
                offset=offset,
                limit=page_limit,
                sort_by=sort_by,
            )
            data = result.get("data", [])
            paging = result.get("paging", {})
            if not data:
                print("接口未返回更多回答，停止。", flush=True)
                break

            new_items = []
            for item in data:
                item_id = str(item.get("id", ""))
                if item_id and item_id not in existing:
                    new_items.append(item)
                    existing.add(item_id)

            append_jsonl(RAW_JSONL, new_items)
            fetched_total += len(new_items)
            offset += len(data)

            print(
                f"抓取进度：raw={fetched_total}/{target}, offset={offset}, "
                f"page={len(data)}, new={len(new_items)}, is_end={paging.get('is_end')}",
                flush=True,
            )
            if paging.get("is_end"):
                break
            if sleep_seconds > 0:
                time.sleep(sleep_seconds)


def iter_raw_answers() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    with RAW_JSONL.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                items.append(json.loads(line))
    return items


def build_library() -> None:
    raw_items = iter_raw_answers()
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    BY_TAG_DIR.mkdir(parents=True, exist_ok=True)
    for path in [ITEMS_JSONL, REJECTED_JSONL, ITEMS_MD, INDEX_MD, METADATA_JSON]:
        if path.exists():
            path.unlink()
    for old_tag_file in BY_TAG_DIR.glob("*.md"):
        old_tag_file.unlink()

    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    tag_map: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for raw in raw_items:
        item = normalize_answer(raw, len(accepted) + 1)
        if not item:
            continue
        if item.pop("rejected"):
            rejected.append(item)
            continue
        accepted.append(item)
        for tag in item["tags"]:
            tag_map[tag].append(item)

    append_jsonl(ITEMS_JSONL, accepted)
    append_jsonl(REJECTED_JSONL, rejected)

    # Markdown is written with UTF-8 BOM so Windows PowerShell 5 and Notepad
    # display Chinese correctly without needing an explicit encoding flag.
    with ITEMS_MD.open("w", encoding="utf-8-sig") as f:
        f.write("# 梦境库全集\n\n")
        f.write(f"来源问题：https://www.zhihu.com/question/{QUESTION_ID}\n\n")
        for item in accepted:
            f.write(f"## {item['ordinal']:05d}. {item['summary']}\n\n")
            f.write(f"- 来源：{item['url']}\n")
            f.write(f"- 作者：{item['author_name']}\n")
            f.write(f"- 标签：{', '.join(item['tags'])}\n")
            f.write(f"- 赞同：{item['voteup_count']}；评论：{item['comment_count']}\n\n")
            f.write(item["text"] + "\n\n")

    for tag, items in sorted(tag_map.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        safe = re.sub(r"[\\/:*?\"<>|\s]+", "_", tag).strip("_")
        with (BY_TAG_DIR / f"{safe}.md").open("w", encoding="utf-8-sig") as f:
            f.write(f"# {tag}\n\n")
            f.write(f"共 {len(items)} 条。\n\n")
            for item in items:
                f.write(f"## {item['ordinal']:05d}. {item['summary']}\n\n")
                f.write(f"来源：{item['url']}\n\n")
                f.write(item["text"] + "\n\n")

    tag_counts = Counter(tag for item in accepted for tag in item["tags"])
    reject_counts = Counter(item["reason"] for item in rejected)
    metadata = {
        "source_question_url": f"https://www.zhihu.com/question/{QUESTION_ID}",
        "seed_answer_url": f"https://www.zhihu.com/question/{QUESTION_ID}/answer/{SOURCE_ANSWER_ID}",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "raw_answers": len(raw_items),
        "accepted_dreams": len(accepted),
        "rejected_answers": len(rejected),
        "tag_counts": dict(tag_counts.most_common()),
        "reject_counts": dict(reject_counts.most_common()),
        "files": {
            "raw_jsonl": str(RAW_JSONL.relative_to(ROOT)),
            "dreams_jsonl": str(ITEMS_JSONL.relative_to(ROOT)),
            "dreams_markdown": str(ITEMS_MD.relative_to(ROOT)),
            "tag_directory": str(BY_TAG_DIR.relative_to(ROOT)),
        },
    }
    METADATA_JSON.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")

    with INDEX_MD.open("w", encoding="utf-8-sig") as f:
        f.write("# 梦境库\n\n")
        f.write("从知乎问题回答中抽取、清洗和分类的梦境文本库。\n\n")
        f.write("## 数据来源\n\n")
        f.write(f"- 问题：https://www.zhihu.com/question/{QUESTION_ID}\n")
        f.write(f"- 用户给定回答：https://www.zhihu.com/question/{QUESTION_ID}/answer/{SOURCE_ANSWER_ID}\n\n")
        f.write("## 规模\n\n")
        f.write(f"- 原始抓取：{len(raw_items)} 条回答\n")
        f.write(f"- 清洗保留：{len(accepted)} 条梦境\n")
        f.write(f"- 过滤剔除：{len(rejected)} 条灌水/无效内容\n\n")
        f.write("## 文件\n\n")
        f.write("- `dreams.jsonl`：结构化梦境库，每行一条 JSON。\n")
        f.write("- `dreams.md`：按抓取顺序合并的可读 Markdown 全集。\n")
        f.write("- `by_tag/`：按主题标签拆分的 Markdown 文件。\n")
        f.write("- `rejected_answers.jsonl`：被过滤内容及原因，便于复核。\n")
        f.write("- `metadata.json`：统计信息。\n\n")
        f.write("## 标签统计\n\n")
        for tag, count in tag_counts.most_common():
            f.write(f"- {tag}: {count}\n")
        f.write("\n## 过滤规则\n\n")
        f.write("过滤极短回答、纯占坑/插眼/求赞、广告推广、重复字符，以及短且不含梦境关键词的回答。\n")

    print(f"梦境库生成完成：raw={len(raw_items)}, accepted={len(accepted)}, rejected={len(rejected)}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch Zhihu answers and build a cleaned dream library.")
    parser.add_argument("--target", type=int, default=TARGET_COUNT, help="最多抓取多少条原始回答")
    parser.add_argument("--sleep", type=float, default=0.15, help="每页请求间隔秒数")
    parser.add_argument("--sort", default="default", choices=["default", "created"], help="知乎回答排序")
    parser.add_argument("--build-only", action="store_true", help="只基于已有 raw jsonl 生成梦境库")
    args = parser.parse_args()

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    if not args.build_only:
        fetch_answers(args.target, args.sleep, args.sort)
    build_library()


if __name__ == "__main__":
    main()
