
import requests
import re
import time
import json
import html
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
from datetime import datetime, timezone, timedelta
from email.utils import format_datetime
from urllib.parse import urljoin, urlparse, parse_qs

BASE = "https://www.newsweekjapan.jp"
CATEGORY = BASE + "/list/stories"

MAX_PAGES = 10
MAX_ITEMS = 150

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8"
}

JST = timezone(timedelta(hours=9))


def get_soup(url):
    response = requests.get(
        url, headers=HEADERS, timeout=30
    )
    response.raise_for_status()
    response.encoding = response.apparent_encoding
    return BeautifulSoup(response.text, "html.parser")


def clean_text(value):
    if not value:
        return ""
    return re.sub(
        r"\s+", " ", html.unescape(str(value))
    ).strip()


def get_meta(soup, names):
    for name in names:
        tag = soup.find("meta", attrs={"property": name})
        if not tag:
            tag = soup.find("meta", attrs={"name": name})
        if tag:
            value = clean_text(tag.get("content", ""))
            if value:
                return value
    return ""


def is_article_url(url):
    path = urlparse(url).path
    return bool(re.search(r"/articles/-/\d+", path))


def collect_articles():
    articles = []
    seen = set()

    for page in range(1, MAX_PAGES + 1):

        url = (
            CATEGORY if page == 1
            else f"{CATEGORY}?page={page}"
        )

        print(f"\n读取最新文章第 {page} 页...")

        try:
            soup = get_soup(url)
        except Exception as e:
            print("页面读取失败：", e)
            break

        found = 0

        # 只收集最新文章列表，遇到下一页分页链接就停止，
        # 避免把后面的热门排行和其他推荐内容混入。
        for a in soup.find_all("a", href=True):

            href = urljoin(BASE, a["href"]).split("#")[0]
            parsed = urlparse(href)
            query = parse_qs(parsed.query)

            # 判断是否已经进入下一页分页区域
            page_values = query.get("page", [])

            if (
                parsed.path.rstrip("/") == "/list/stories"
                and page_values
            ):
                try:
                    next_page = int(page_values[0])
                    if next_page > page:
                        break
                except ValueError:
                    pass

            if not is_article_url(href):
                continue

            if href in seen:
                continue

            title = clean_text(a.get_text(" ", strip=True))

            if not title or len(title) < 5:
                continue

            seen.add(href)

            articles.append({
                "url": href,
                "title": title
            })

            found += 1

        print(f"本页找到 {found} 篇新文章")

        if found == 0:
            break

        if len(articles) >= MAX_ITEMS:
            break

        time.sleep(1)

    return articles[:MAX_ITEMS]


def extract_jsonld(soup):
    results = []

    for tag in soup.find_all(
        "script", type="application/ld+json"
    ):
        try:
            data = json.loads(tag.string or tag.get_text())

            if isinstance(data, list):
                results.extend(data)
            elif isinstance(data, dict):
                if "@graph" in data:
                    results.extend(data["@graph"])
                else:
                    results.append(data)

        except Exception:
            continue

    return results


def extract_date(soup, jsonld):
    value = get_meta(
        soup,
        [
            "article:published_time",
            "datePublished",
            "date"
        ]
    )

    if not value:
        for data in jsonld:
            value = data.get("datePublished", "")
            if value:
                break

    if value:
        try:
            dt = datetime.fromisoformat(
                value.replace("Z", "+00:00")
            )
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=JST)
            return dt
        except ValueError:
            pass

    time_tag = soup.find("time")

    if time_tag:
        value = time_tag.get("datetime", "")

        if value:
            try:
                dt = datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=JST)
                return dt
            except ValueError:
                pass

    return datetime.now(JST)


def extract_author(soup, jsonld):
    author = get_meta(
        soup,
        ["author", "article:author"]
    )

    if author:
        return author

    for data in jsonld:
        value = data.get("author", "")

        if isinstance(value, dict):
            value = value.get("name", "")

        elif isinstance(value, list):
            value = ", ".join(
                x.get("name", "") if isinstance(x, dict)
                else str(x)
                for x in value
            )

        if value:
            return clean_text(value)

    return ""


def extract_body_summary(soup, title):
    selectors = [
        "article",
        ".article-body",
        ".articleBody",
        ".article_detail",
        ".article-detail",
        ".story-body",
        ".entry-content",
        "main"
    ]

    paragraphs = []

    for selector in selectors:
        container = soup.select_one(selector)

        if not container:
            continue

        for p in container.find_all("p"):
            text = clean_text(p.get_text(" ", strip=True))

            if len(text) < 25:
                continue

            if text == title:
                continue

            if any(x in text for x in [
                "続きを読むには会員登録",
                "ログインが必要",
                "会員登録が必要",
                "広告",
                "関連記事",
                "この記事をシェア",
                "メールアドレスとパスワード"
            ]):
                continue

            paragraphs.append(text)

        if paragraphs:
            break

    # 从正文多个段落提取主要内容
    sentences = []

    for paragraph in paragraphs:
        parts = re.split(
            r"(?<=[。！？])\s*",
            paragraph
        )

        for part in parts:
            part = clean_text(part)

            if len(part) >= 15:
                sentences.append(part)

    selected = []
    total = 0

    for sentence in sentences:
        if sentence in selected:
            continue

        selected.append(sentence)
        total += len(sentence)

        if total >= 280 or len(selected) >= 5:
            break

    return "".join(selected)[:600]


def extract_summary(soup, title):
    # 优先采用网站现有摘要
    candidates = [
        get_meta(soup, ["og:description"]),
        get_meta(soup, ["description"]),
        get_meta(soup, ["twitter:description"])
    ]

    for summary in candidates:
        summary = clean_text(summary)

        if (
            summary
            and summary != title
            and len(summary) >= 20
            and "続きを読むには" not in summary
            and "会員登録が必要" not in summary
        ):
            return summary[:700]

    # 网页没有可用摘要时才从正文提取
    return extract_body_summary(soup, title)


def get_article(item):
    print("处理：", item["title"][:55])

    try:
        soup = get_soup(item["url"])

        h1 = soup.find("h1")

        if h1:
            item["title"] = clean_text(
                h1.get_text(" ", strip=True)
            )

        jsonld = extract_jsonld(soup)

        item["summary"] = extract_summary(
            soup, item["title"]
        )

        item["author"] = extract_author(
            soup, jsonld
        )

        item["date"] = extract_date(
            soup, jsonld
        )

        item["image"] = get_meta(
            soup,
            ["og:image", "twitter:image"]
        )

        if not item["summary"]:
            item["summary"] = item["title"]

        return item

    except Exception as e:
        print("文章处理失败：", e)

        item["summary"] = item["title"]
        item["author"] = ""
        item["date"] = datetime.now(JST)
        item["image"] = ""

        return item


def build_rss(items):
    ET.register_namespace(
        "media",
        "http://search.yahoo.com/mrss/"
    )

    root = ET.Element("rss", version="2.0")

    channel = ET.SubElement(root, "channel")

    ET.SubElement(channel, "title").text = (
        "Newsweek Japan - 最新記事（総合）"
    )

    ET.SubElement(channel, "link").text = CATEGORY

    ET.SubElement(channel, "description").text = (
        "ニューズウィーク日本版 最新記事"
    )

    ET.SubElement(channel, "language").text = "ja"

    for item in items:
        node = ET.SubElement(channel, "item")

        ET.SubElement(node, "title").text = (
            item["title"]
        )

        ET.SubElement(node, "link").text = (
            item["url"]
        )

        ET.SubElement(
            node, "guid", isPermaLink="true"
        ).text = item["url"]

        ET.SubElement(node, "description").text = (
            item["summary"]
        )

        if item.get("author"):
            ET.SubElement(node, "author").text = (
                item["author"]
            )

        dt = item.get("date", datetime.now(JST))

        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=JST)

        ET.SubElement(node, "pubDate").text = (
            format_datetime(
                dt.astimezone(timezone.utc)
            )
        )

        if item.get("image"):
            ET.SubElement(
                node,
                "{http://search.yahoo.com/mrss/}thumbnail",
                url=item["image"]
            )

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")

    tree.write(
        "feed.xml",
        encoding="utf-8",
        xml_declaration=True
    )


def main():
    articles = collect_articles()

    if not articles:
        raise RuntimeError(
            "没有找到最新文章，请检查栏目页面结构"
        )

    print(f"\n共找到 {len(articles)} 篇文章")

    results = []

    for index, item in enumerate(articles, 1):
        print(f"\n[{index}/{len(articles)}]")

        results.append(get_article(item))

        time.sleep(1)

    build_rss(results)

    print("\nRSS生成成功！")
    print("最终文章数量：", len(results))


if __name__ == "__main__":
    main()
