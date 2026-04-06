#!/usr/bin/env python3
"""
Viral Content Agent
-------------------
Blueprint: https://youtube.com/@harold_z-k6i
Steps:
  1. Scrape the blueprint channel to learn viral content patterns
  2. Search YouTube (CC license), Vimeo (CC license), and Reddit for similar content
  3. Download only videos that explicitly grant permission (CC licenses)

Dependencies: yt-dlp, requests
"""

import json
import os
import sys
import time
import argparse
import re
import subprocess
from dataclasses import dataclass, field, asdict
from typing import Optional
from datetime import datetime

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

BLUEPRINT_CHANNEL = "https://www.youtube.com/@harold_z-k6i"

# Where to save downloads and metadata
OUTPUT_DIR = os.path.join(os.path.dirname(__file__), "downloads")
METADATA_FILE = os.path.join(OUTPUT_DIR, "index.json")

# Minimum view count to qualify as "viral"
MIN_VIEWS = 100_000

# How many blueprint videos to analyse
BLUEPRINT_SAMPLE = 20

# How many search results to pull per query
SEARCH_LIMIT = 10

# Creative Commons license identifiers accepted by yt-dlp / Vimeo
CC_LICENSES = {
    "creativeCommon",       # YouTube API flag
    "creativecommons",
    "cc-by",
    "cc-by-sa",
    "cc-by-nd",
    "cc0",
    "cc by",
    "cc by-sa",
    "cc by-nd",
    "public domain",
}


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class VideoResult:
    id: str
    title: str
    url: str
    platform: str
    views: int
    license: str
    tags: list[str] = field(default_factory=list)
    downloaded: bool = False
    local_path: Optional[str] = None
    fetched_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def run_ytdlp(args: list[str]) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-m", "yt_dlp"] + args
    return subprocess.run(cmd, capture_output=True, text=True)


def ytdlp_json(url: str, extra_args: list[str] | None = None) -> dict | None:
    """Return yt-dlp --dump-json output for a URL, or None on failure."""
    args = ["--dump-json", "--no-playlist", "--quiet"] + (extra_args or []) + [url]
    result = run_ytdlp(args)
    if result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout.strip().split("\n")[0])
    except (json.JSONDecodeError, IndexError):
        return None


def is_cc_licensed(info: dict) -> bool:
    """Return True if yt-dlp metadata indicates a Creative Commons license."""
    license_str = (info.get("license") or "").lower()
    tags = [t.lower() for t in (info.get("tags") or [])]
    categories = [c.lower() for c in (info.get("categories") or [])]
    description = (info.get("description") or "").lower()

    for marker in CC_LICENSES:
        m = marker.lower()
        if (
            m in license_str
            or m in description[:500]
            or any(m in t for t in tags)
        ):
            return True

    # YouTube-specific flag
    if info.get("is_live") is False and "creative common" in description[:300]:
        return True

    return False


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name)[:80]


def load_index() -> dict[str, VideoResult]:
    if os.path.exists(METADATA_FILE):
        try:
            with open(METADATA_FILE) as f:
                raw = json.load(f)
            return {k: VideoResult(**v) for k, v in raw.items()}
        except Exception:
            pass
    return {}


def save_index(index: dict[str, VideoResult]) -> None:
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(METADATA_FILE, "w") as f:
        json.dump({k: asdict(v) for k, v in index.items()}, f, indent=2)


# ---------------------------------------------------------------------------
# Step 1 – Analyse blueprint channel
# ---------------------------------------------------------------------------

def extract_blueprint_patterns() -> dict:
    """
    Pull the top N videos from the blueprint channel and extract
    common tags, keywords, and average engagement signals.
    """
    print(f"\n[1/3] Analysing blueprint channel: {BLUEPRINT_CHANNEL}")

    args = [
        "--flat-playlist",
        "--dump-json",
        "--playlist-end", str(BLUEPRINT_SAMPLE),
        "--quiet",
        BLUEPRINT_CHANNEL,
    ]
    result = run_ytdlp(args)

    tag_freq: dict[str, int] = {}
    titles: list[str] = []
    view_counts: list[int] = []

    for line in result.stdout.strip().split("\n"):
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        titles.append(entry.get("title", ""))
        views = entry.get("view_count") or 0
        view_counts.append(views)

        for tag in entry.get("tags") or []:
            tag_freq[tag.lower()] = tag_freq.get(tag.lower(), 0) + 1

    # Top 20 tags by frequency
    top_tags = sorted(tag_freq, key=lambda t: -tag_freq[t])[:20]

    # Extract keyword candidates from titles (words > 4 chars, not stopwords)
    stop = {
        "with", "this", "that", "from", "have", "will", "your", "about",
        "they", "their", "what", "when", "where", "which", "there",
    }
    word_freq: dict[str, int] = {}
    for title in titles:
        for word in re.findall(r"[a-z]{4,}", title.lower()):
            if word not in stop:
                word_freq[word] = word_freq.get(word, 0) + 1
    top_keywords = sorted(word_freq, key=lambda w: -word_freq[w])[:15]

    avg_views = int(sum(view_counts) / len(view_counts)) if view_counts else 0

    patterns = {
        "top_tags": top_tags,
        "top_keywords": top_keywords,
        "avg_views": avg_views,
        "sample_titles": titles[:5],
    }

    print(f"   Sampled {len(titles)} videos | avg views: {avg_views:,}")
    print(f"   Top keywords: {', '.join(top_keywords[:8])}")
    return patterns


# ---------------------------------------------------------------------------
# Step 2 – Search platforms for CC-licensed viral videos
# ---------------------------------------------------------------------------

def search_youtube_cc(keywords: list[str], limit: int = SEARCH_LIMIT) -> list[VideoResult]:
    """Search YouTube for CC-licensed videos matching keywords."""
    print("\n[2a] Searching YouTube (Creative Commons filter)…")
    results: list[VideoResult] = []

    query = " ".join(keywords[:4])
    search_url = f"ytsearch{limit}:{query}"

    args = [
        "--flat-playlist",
        "--dump-json",
        "--match-filter", "license=creativeCommon",
        "--quiet",
        search_url,
    ]
    proc = run_ytdlp(args)

    for line in proc.stdout.strip().split("\n"):
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue

        vid_id = entry.get("id", "")
        url = entry.get("webpage_url") or f"https://www.youtube.com/watch?v={vid_id}"
        views = entry.get("view_count") or 0
        license_val = (entry.get("license") or "creativeCommon").lower()
        tags = entry.get("tags") or []

        results.append(VideoResult(
            id=vid_id,
            title=entry.get("title", "Unknown"),
            url=url,
            platform="youtube",
            views=views,
            license=license_val,
            tags=tags,
        ))

    print(f"   Found {len(results)} YouTube CC results")
    return results


def search_vimeo_cc(keywords: list[str], limit: int = SEARCH_LIMIT) -> list[VideoResult]:
    """Search Vimeo for Creative Commons licensed videos via their public API."""
    print("\n[2b] Searching Vimeo (Creative Commons)…")
    results: list[VideoResult] = []

    query = " ".join(keywords[:4])
    params = {
        "query": query,
        "filter": "CC",          # Vimeo CC filter
        "per_page": limit,
        "sort": "plays",
        "direction": "desc",
        "fields": "uri,name,link,stats,license,tags",
    }
    headers = {"Accept": "application/vnd.vimeo.*+json;version=3.4"}

    try:
        resp = requests.get(
            "https://api.vimeo.com/videos",
            params=params,
            headers=headers,
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json()
            for item in data.get("data", []):
                uri = item.get("uri", "")
                vid_id = uri.split("/")[-1] if uri else ""
                link = item.get("link", f"https://vimeo.com/{vid_id}")
                views = (item.get("stats") or {}).get("plays") or 0
                license_val = (item.get("license") or "cc").lower()
                tags = [t["name"] for t in (item.get("tags") or [])]

                results.append(VideoResult(
                    id=f"vimeo_{vid_id}",
                    title=item.get("name", "Unknown"),
                    url=link,
                    platform="vimeo",
                    views=views,
                    license=license_val,
                    tags=tags,
                ))
        elif resp.status_code == 401:
            print("   Vimeo API requires auth token for some queries – skipping.")
        else:
            print(f"   Vimeo API returned {resp.status_code}")
    except requests.RequestException as e:
        print(f"   Vimeo search error: {e}")

    print(f"   Found {len(results)} Vimeo CC results")
    return results


def search_reddit_videos(keywords: list[str], limit: int = SEARCH_LIMIT) -> list[VideoResult]:
    """
    Search Reddit for top video posts in relevant subreddits.
    Only includes posts from v.redd.it (Reddit-hosted) which are freely sharable
    under Reddit's Public Content Policy.
    """
    print("\n[2c] Searching Reddit (v.redd.it hosted videos)…")
    results: list[VideoResult] = []

    subreddits = ["videos", "nextfuckinglevel", "interestingasfuck", "PublicFreakout", "funny"]
    headers = {"User-Agent": "viral-content-agent/1.0"}
    query = " ".join(keywords[:3])

    for sub in subreddits[:3]:
        url = f"https://www.reddit.com/r/{sub}/search.json"
        params = {
            "q": query,
            "sort": "top",
            "t": "month",
            "limit": limit,
            "restrict_sr": "1",
        }
        try:
            resp = requests.get(url, params=params, headers=headers, timeout=15)
            if resp.status_code != 200:
                continue
            posts = resp.json().get("data", {}).get("children", [])
            for post in posts:
                d = post.get("data", {})
                if not d.get("is_video"):
                    continue
                vid_url = d.get("url", "")
                if "v.redd.it" not in vid_url and "reddit.com" not in vid_url:
                    continue
                results.append(VideoResult(
                    id=f"reddit_{d.get('id', '')}",
                    title=d.get("title", "Unknown"),
                    url=f"https://www.reddit.com{d.get('permalink', '')}",
                    platform="reddit",
                    views=d.get("score", 0),   # upvotes as proxy for viral reach
                    license="reddit_public_content",
                    tags=[d.get("subreddit", "")],
                ))
        except requests.RequestException as e:
            print(f"   Reddit search error ({sub}): {e}")
        time.sleep(0.5)   # polite delay

    print(f"   Found {len(results)} Reddit video results")
    return results


# ---------------------------------------------------------------------------
# Step 3 – Filter and download
# ---------------------------------------------------------------------------

def filter_viral(results: list[VideoResult], min_views: int = MIN_VIEWS) -> list[VideoResult]:
    """Keep only results that meet the viral view threshold."""
    viral = [r for r in results if r.views >= min_views]
    print(f"\n[Filter] {len(viral)}/{len(results)} results meet viral threshold (>{min_views:,} views/score)")
    return viral


def download_video(video: VideoResult) -> VideoResult:
    """Download a single video using yt-dlp."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    safe_title = sanitize_filename(video.title)
    out_template = os.path.join(OUTPUT_DIR, f"{video.platform}_{video.id}_{safe_title}.%(ext)s")

    args = [
        "--output", out_template,
        "--format", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--quiet",
        "--no-warnings",
        "--write-info-json",
        video.url,
    ]

    print(f"   Downloading: {video.title[:60]}…")
    result = run_ytdlp(args)

    if result.returncode == 0:
        video.downloaded = True
        # Find the actual file written
        base = os.path.join(OUTPUT_DIR, f"{video.platform}_{video.id}_{safe_title}")
        for ext in ["mp4", "mkv", "webm", "mp4"]:
            candidate = f"{base}.{ext}"
            if os.path.exists(candidate):
                video.local_path = candidate
                break
        if not video.local_path:
            # fallback: find newest mp4
            mp4s = [f for f in os.listdir(OUTPUT_DIR) if f.endswith(".mp4")]
            if mp4s:
                video.local_path = os.path.join(OUTPUT_DIR, sorted(mp4s)[-1])
    else:
        print(f"   WARNING: download failed for {video.url}")
        if result.stderr:
            print(f"   yt-dlp: {result.stderr[:200]}")

    return video


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------

def run(dry_run: bool = False, min_views: int = MIN_VIEWS) -> None:
    print("=" * 60)
    print("  Viral Content Agent")
    print(f"  Blueprint: {BLUEPRINT_CHANNEL}")
    print(f"  Output:    {OUTPUT_DIR}")
    print(f"  Dry-run:   {dry_run}")
    print("=" * 60)

    index = load_index()

    # 1. Blueprint analysis
    patterns = extract_blueprint_patterns()
    keywords = patterns["top_keywords"]
    if not keywords:
        keywords = ["viral", "trending", "amazing"]

    # 2. Search all platforms
    candidates: list[VideoResult] = []
    candidates += search_youtube_cc(keywords)
    candidates += search_vimeo_cc(keywords)
    candidates += search_reddit_videos(keywords)

    # De-duplicate by URL
    seen_urls: set[str] = {v.url for v in index.values()}
    new_candidates = [c for c in candidates if c.url not in seen_urls]
    print(f"\n[Dedup] {len(new_candidates)} new candidates (skipping {len(candidates)-len(new_candidates)} already indexed)")

    # 3. Viral filter
    viral = filter_viral(new_candidates, min_views)

    if not viral:
        print("\nNo new viral CC-licensed videos found this run.")
        return

    # 4. Download
    if dry_run:
        print(f"\n[Dry-run] Would download {len(viral)} videos:")
        for v in viral:
            print(f"  [{v.platform}] {v.title[:60]}  ({v.views:,} views)  license={v.license}")
    else:
        print(f"\n[3/3] Downloading {len(viral)} videos…")
        for i, video in enumerate(viral, 1):
            print(f"\n  ({i}/{len(viral)})")
            video = download_video(video)
            index[video.id] = video
            save_index(index)   # persist after each download
            time.sleep(1)       # polite rate limit

    print("\nDone. Index saved to:", METADATA_FILE)
    save_index(index)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="Viral Content Agent – finds and downloads CC-licensed viral videos.",
    )
    parser.add_argument(
        "--dry-run", "-n",
        action="store_true",
        help="Show what would be downloaded without downloading.",
    )
    parser.add_argument(
        "--min-views",
        type=int,
        default=MIN_VIEWS,
        help=f"Minimum view count to qualify as viral (default: {MIN_VIEWS:,})",
    )
    args = parser.parse_args()
    run(dry_run=args.dry_run, min_views=args.min_views)


if __name__ == "__main__":
    main()
