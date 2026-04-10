"""
ニュースフェッチャー
マクロ経済・暗号資産ニュースをRSSフィード/スクレイピングで取得
"""
import logging
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger("analysis")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}
TIMEOUT = 8


@dataclass
class NewsItem:
    title: str
    source: str
    url: str = ""
    published: str = ""
    summary: str = ""


# ==================== RSSフィード定義 ====================
MACRO_FEEDS = [
    {"name": "Bloomberg", "url": "https://feeds.bloomberg.com/markets/news.rss", "type": "rss"},
    {"name": "Reuters", "url": "https://www.rss.reuters.com/news/wealth.rss", "type": "rss"},
    {"name": "CNBC", "url": "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664", "type": "rss"},
    {"name": "CNN Business", "url": "https://rss.cnn.com/rss/money_news_international.rss", "type": "rss"},
    {"name": "Financial Times", "url": "https://www.ft.com/rss/home", "type": "rss"},
]

CRYPTO_FEEDS = [
    {"name": "CoinDesk", "url": "https://www.coindesk.com/arc/outboundfeeds/rss/", "type": "rss"},
    {"name": "Cointelegraph", "url": "https://cointelegraph.com/rss", "type": "rss"},
    {"name": "The Block", "url": "https://www.theblock.co/rss.xml", "type": "rss"},
    {"name": "CoinPost", "url": "https://coinpost.jp/?feed=rss2", "type": "rss"},
]


# ==================== RSS パーサー ====================
def _parse_rss(xml_text: str, source_name: str, max_items: int = 5) -> list[NewsItem]:
    """RSS/Atom XML をパースして NewsItem リストを返す"""
    items = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items

    # RSS 2.0
    for item in root.iter("item"):
        if len(items) >= max_items:
            break
        title = _el_text(item, "title")
        if not title:
            continue
        items.append(NewsItem(
            title=_clean(title),
            source=source_name,
            url=_el_text(item, "link"),
            published=_el_text(item, "pubDate"),
            summary=_clean(_el_text(item, "description"))[:200],
        ))

    # Atom フォールバック
    if not items:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall(".//atom:entry", ns):
            if len(items) >= max_items:
                break
            title = _el_text(entry, "atom:title", ns)
            link_el = entry.find("atom:link", ns)
            link = link_el.get("href", "") if link_el is not None else ""
            items.append(NewsItem(
                title=_clean(title),
                source=source_name,
                url=link,
                published=_el_text(entry, "atom:updated", ns),
                summary=_clean(_el_text(entry, "atom:summary", ns))[:200],
            ))

    return items


def _el_text(parent, tag: str, ns: dict | None = None) -> str:
    el = parent.find(tag, ns) if ns else parent.find(tag)
    return (el.text or "").strip() if el is not None else ""


def _clean(text: str) -> str:
    """HTMLタグとCDATAを除去"""
    text = re.sub(r"<!\[CDATA\[|\]\]>", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    return text.strip()


# ==================== HTML スクレイピング (フォールバック) ====================
def _scrape_headlines(url: str, source_name: str, max_items: int = 5) -> list[NewsItem]:
    """RSS取得失敗時のフォールバック: HTMLページからヘッドラインを抽出"""
    items = []
    try:
        resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        # 一般的なニュースサイトのh2/h3 から見出しを抽出
        for tag in soup.find_all(["h2", "h3"], limit=max_items * 3):
            a = tag.find("a")
            title = tag.get_text(strip=True)
            if not title or len(title) < 10:
                continue
            link = ""
            if a and a.get("href"):
                link = a["href"]
                if link.startswith("/"):
                    link = url.rstrip("/") + link
            items.append(NewsItem(title=title[:150], source=source_name, url=link))
            if len(items) >= max_items:
                break
    except Exception as e:
        logger.debug(f"HTMLスクレイピング失敗 ({source_name}): {e}")

    return items


# ==================== フィード取得 ====================
def _fetch_single_feed(feed: dict, max_items: int = 5) -> list[NewsItem]:
    """1つのフィードを取得してパース"""
    name = feed["name"]
    url = feed["url"]
    try:
        resp = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        resp.raise_for_status()
        items = _parse_rss(resp.text, name, max_items)
        if items:
            logger.debug(f"  {name}: {len(items)}件取得")
            return items
    except Exception as e:
        logger.debug(f"  {name} RSS失敗: {e}")

    # フォールバック: トップページをスクレイプ
    fallback_urls = {
        "Bloomberg": "https://www.bloomberg.com/markets",
        "Reuters": "https://www.reuters.com/business/finance/",
        "CNBC": "https://www.cnbc.com/finance/",
        "CNN Business": "https://edition.cnn.com/business",
        "Financial Times": "https://www.ft.com",
        "CoinDesk": "https://www.coindesk.com",
        "Cointelegraph": "https://cointelegraph.com",
        "The Block": "https://www.theblock.co",
        "CoinPost": "https://coinpost.jp",
    }
    fb_url = fallback_urls.get(name, "")
    if fb_url:
        return _scrape_headlines(fb_url, name, max_items)
    return []


def fetch_news(category: str = "all", max_per_source: int = 4) -> list[NewsItem]:
    """
    ニュースを並列取得
    category: "macro", "crypto", "all"
    """
    feeds = []
    if category in ("macro", "all"):
        feeds.extend(MACRO_FEEDS)
    if category in ("crypto", "all"):
        feeds.extend(CRYPTO_FEEDS)

    all_items: list[NewsItem] = []

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(_fetch_single_feed, f, max_per_source): f for f in feeds}
        for future in as_completed(futures, timeout=15):
            try:
                items = future.result()
                all_items.extend(items)
            except Exception as e:
                name = futures[future]["name"]
                logger.debug(f"  {name} 取得エラー: {e}")

    logger.info(f"ニュース取得完了: {len(all_items)}件 ({category})")
    return all_items


def format_news_for_prompt(items: list[NewsItem], max_chars: int = 3000) -> str:
    """NewsItemリストをClaude用プロンプト文字列に変換"""
    if not items:
        return "(最新ニュースの取得に失敗しました。一般的な知識に基づいて分析してください。)"

    lines = []
    char_count = 0
    for item in items:
        pub = f" ({item.published})" if item.published else ""
        line = f"[{item.source}]{pub} {item.title}"
        if item.summary:
            line += f"\n  要約: {item.summary}"
        if char_count + len(line) > max_chars:
            break
        lines.append(line)
        char_count += len(line)

    return "\n".join(lines)
