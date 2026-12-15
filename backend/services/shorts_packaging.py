"""Evidence-backed Shorts packaging: Analytics, competitor signals, hooks and SEO.

All research is best-effort. Missing OAuth scopes, disabled comments, API quota and
network failures are recorded as unavailable and never stop clip generation.
No search volume or trend claim is fabricated.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

YT = "https://www.googleapis.com/youtube/v3/"
ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"
REPORTING = "https://youtubereporting.googleapis.com/v1/"
_WORDS = re.compile(r"[^\W_]+", re.UNICODE)
_PROPER = re.compile(r"(?<![\w])(?:[A-ZÇĞİÖŞÜ][a-zçğıöşü]+(?:['’][A-ZÇĞİÖŞÜa-zçğıöşü]+)?(?:\s+[A-ZÇĞİÖŞÜ][a-zçğıöşü]+){1,3})(?![\w])")
_FILLERS = {"eee", "ee", "yani", "belki", "şey", "hani", "işte", "falan", "filan", "dedi", "diyor"}
_GENERIC = {"bir", "bu", "şu", "ve", "ile", "ama", "çok", "daha", "için", "neden", "nasıl", "kim", "olay", "program", "bölüm", "video", "bugün", "son"}


def _account():
    from backend.services import replay_channels
    account = replay_channels.credentials("youtube")
    if not account:
        return None
    if float(account.get("expires") or 0) <= time.time() + 60:
        replay_channels.refresh("youtube", account)
    return account


def _yt_get(url: str, params: dict[str, Any]) -> dict[str, Any]:
    account = _account()
    if not account:
        raise RuntimeError("youtube_channel_not_connected")
    headers = {"Authorization": "Bearer " + str(account["access"])}
    response = requests.get(url, params=params, headers=headers, timeout=8)
    if response.status_code == 401:
        from backend.services import replay_channels
        replay_channels.refresh("youtube", account)
        headers["Authorization"] = "Bearer " + str(account["access"])
        response = requests.get(url, params=params, headers=headers, timeout=15)
    if response.status_code >= 400:
        raise RuntimeError(f"youtube_api_{response.status_code}")
    data = response.json()
    return data if isinstance(data, dict) else {}


def _clean(value: Any) -> str:
    return " ".join(str(value or "").replace("\u200b", "").split()).strip(" ,;|.-")


def _grounded(value: str, source: str) -> bool:
    normalized = re.sub(r"(?<=[a-zçğıöşü])(?=[A-ZÇĞİÖŞÜ])", " ", _clean(value))
    words = [w.casefold() for w in _WORDS.findall(normalized)]
    words = [w for w in words if len(w) >= 3 and w not in _GENERIC]
    source_words = {w.casefold() for w in _WORDS.findall(_clean(source))}
    if not words:
        return False
    if any(w in _FILLERS for w in words):
        return False
    unique = set(words)
    return bool(unique & source_words) and len(unique & source_words) / len(unique) >= 0.6


def _dedupe(values, limit):
    out, seen = [], set()
    for value in values or []:
        item = _clean(value)
        key = item.casefold()
        if item and key not in seen:
            seen.add(key)
            out.append(item)
            if len(out) >= limit:
                break
    return out


def _clip_transcript(clip, doc) -> str:
    start = max(0, int(getattr(clip, "start_row", 0)))
    end = min(len(doc.rows) - 1, int(getattr(clip, "end_row", start)))
    return " ".join(str(doc.rows[i].text) for i in range(start, end + 1) if doc.rows[i].text)[:9000]


def _clipsmith_uploaded_shorts_ids() -> list[str]:
    """Resolve Shorts video IDs from durable AutoClip publish records, not channel-wide guesses."""
    try:
        from backend.services import publish_records
        records = publish_records.list_global_records()
    except Exception:
        return []
    ids: list[str] = []
    for record in records:
        if str(record.get("status") or "").lower() not in {"completed", "published"}:
            continue
        if "youtube" not in (record.get("platforms") or []):
            continue
        content_type = str(record.get("content_type") or "").lower()
        aspect = str(record.get("aspect") or "")
        try:
            duration = float(record.get("duration_sec") or 0)
        except (TypeError, ValueError):
            duration = 0.0
        is_shorts = content_type == "shorts" or (aspect == "9:16" and 0 < duration <= 180)
        if not is_shorts:
            continue
        for result in record.get("results") or []:
            if str(result.get("platform") or "").lower() != "youtube":
                continue
            video_id = str(result.get("video_id") or "").strip()
            url = str(result.get("url") or "")
            if not video_id and url:
                from urllib.parse import parse_qs, urlparse
                parsed = urlparse(url)
                if parsed.hostname in {"youtu.be", "www.youtu.be"}:
                    video_id = parsed.path.strip("/").split("/")[0]
                elif parsed.hostname and parsed.hostname.endswith("youtube.com"):
                    query_id = parse_qs(parsed.query).get("v", [""])[0]
                    path_parts = [part for part in parsed.path.split("/") if part]
                    video_id = query_id or (path_parts[1] if len(path_parts) > 1 and path_parts[0] in {"shorts", "embed"} else "")
            if video_id and video_id not in ids:
                ids.append(video_id)
    return ids[:50]


def _collect_video_analytics() -> dict[str, Any]:
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=27)
    uploaded_ids = _clipsmith_uploaded_shorts_ids()
    query = {
        "ids": "channel==MINE", "startDate": start.isoformat(), "endDate": end.isoformat(),
        "metrics": "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,comments,shares,subscribersGained,subscribersLost",
        "dimensions": "video", "sort": "-views", "maxResults": 50 if uploaded_ids else 20,
    }
    analytics_source = "channel_top_videos_fallback" if not uploaded_ids else "autoclip_uploaded_shorts"
    if uploaded_ids:
        query["filters"] = f"video=={','.join(uploaded_ids)}"
    try:
        payload = _yt_get(ANALYTICS, query)
    except Exception:
        if not uploaded_ids:
            raise
        query.pop("filters", None)
        query["maxResults"] = 20
        payload = _yt_get(ANALYTICS, query)
        analytics_source = "channel_top_videos_fallback_api_error"
    headers = [item.get("name") for item in payload.get("columnHeaders", [])]
    rows = [dict(zip(headers, row)) for row in payload.get("rows", [])]
    if uploaded_ids and not rows:
        query.pop("filters", None)
        query["maxResults"] = 20
        payload = _yt_get(ANALYTICS, query)
        headers = [item.get("name") for item in payload.get("columnHeaders", [])]
        rows = [dict(zip(headers, row)) for row in payload.get("rows", [])]
        analytics_source = "channel_top_videos_fallback_no_uploaded_metrics"
    ids = [str(row.get("video") or "") for row in rows if row.get("video")]
    if ids:
        try:
            details = _yt_get(YT + "videos", {"part": "snippet", "id": ",".join(ids[:50])}).get("items", [])
            titles = {item.get("id"): (item.get("snippet") or {}).get("title", "") for item in details}
            for row in rows:
                row["video_title"] = titles.get(str(row.get("video") or ""), "")
                row["autoclip_uploaded_shorts"] = str(row.get("video") or "") in uploaded_ids
        except Exception:
            pass
    search_terms = _collect_search_terms(ids, start, end) if ids else {"available": False, "reason": "no_video_ids", "terms": []}
    return {"available": True, "start_date": start.isoformat(), "end_date": end.isoformat(),
            "source": analytics_source,
            "requested_uploaded_video_ids": uploaded_ids,
            "matched_uploaded_video_ids": [video_id for video_id in ids if video_id in uploaded_ids],
            "videos": rows[:50] if uploaded_ids else rows[:15], "youtube_search_terms": search_terms}


def _collect_search_terms(video_ids: list[str], start: date, end: date) -> dict[str, Any]:
    """Fetch real first-party YouTube search terms for recent channel videos (when disclosed)."""
    if not video_ids:
        return {"available": False, "reason": "no_video_ids", "terms": []}
    try:
        payload = _yt_get(ANALYTICS, {
            "ids": "channel==MINE", "startDate": start.isoformat(), "endDate": end.isoformat(),
            "dimensions": "insightTrafficSourceDetail", "metrics": "views",
            "filters": f"video=={','.join(video_ids[:50])};insightTrafficSourceType==YT_SEARCH",
            "sort": "-views", "maxResults": 100,
        })
        headers = [item.get("name") for item in payload.get("columnHeaders", [])]
        rows = [dict(zip(headers, row)) for row in payload.get("rows", [])]
        terms = [
            {"term": _clean(row.get("insightTrafficSourceDetail")), "views": int(row.get("views") or 0)}
            for row in rows if _clean(row.get("insightTrafficSourceDetail")) and int(row.get("views") or 0) > 0
        ]
        return {"available": True, "terms": terms[:100], "source": "owned_channel_youtube_search_analytics"}
    except Exception as error:
        return {"available": False, "reason": type(error).__name__, "terms": []}


def _reporting_request(method: str, url: str, *, params: dict | None = None, body: dict | None = None):
    account = _account()
    if not account:
        raise RuntimeError("youtube_channel_not_connected")
    headers = {"Authorization": "Bearer " + str(account["access"])}
    response = requests.request(method, url, params=params, json=body, headers=headers, timeout=25)
    if response.status_code == 401:
        from backend.services import replay_channels
        replay_channels.refresh("youtube", account)
        headers["Authorization"] = "Bearer " + str(account["access"])
        response = requests.request(method, url, params=params, json=body, headers=headers, timeout=35)
    if response.status_code >= 400:
        raise RuntimeError(f"youtube_reporting_api_{response.status_code}")
    return response


def _reporting_pages(url: str, key: str, params: dict | None = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    token = None
    for _ in range(10):
        query = dict(params or {})
        if token:
            query["pageToken"] = token
        payload = _reporting_request("GET", url, params=query).json()
        batch = payload.get(key) if isinstance(payload, dict) else []
        if isinstance(batch, list):
            items.extend(item for item in batch if isinstance(item, dict))
        token = payload.get("nextPageToken") if isinstance(payload, dict) else None
        if not token:
            break
    return items


def _sync_reporting_archive(storage_dir: Path) -> dict[str, Any]:
    """Create missing daily bulk-report jobs and archive newly available CSV reports."""
    storage_dir = Path(storage_dir)
    try:
        storage_dir.mkdir(parents=True, exist_ok=True)
        available_types = _reporting_pages(REPORTING + "reportTypes", "reportTypes", {"pageSize": 200})
        targets = {}
        for prefix in ("channel_basic_", "channel_traffic_source_"):
            candidates = [row.get("id", "") for row in available_types if str(row.get("id", "")).startswith(prefix)]
            if candidates:
                targets[prefix] = sorted(candidates)[-1]
        listed_jobs = _reporting_pages(REPORTING + "jobs", "jobs", {"pageSize": 200})
        # Reporting may return multiple historical jobs for one report type. Keep one
        # canonical (newest) job per requested type to avoid duplicate archive entries.
        jobs_by_type = {}
        for job in sorted(listed_jobs, key=lambda item: str(item.get("createTime") or ""), reverse=True):
            report_type = str(job.get("reportTypeId") or "")
            if report_type in set(targets.values()) and job.get("id") and report_type not in jobs_by_type:
                jobs_by_type[report_type] = job
        for prefix, report_type in targets.items():
            if report_type not in jobs_by_type:
                created = _reporting_request("POST", REPORTING + "jobs", body={
                    "reportTypeId": report_type, "name": "AutoClip Enhanced - " + report_type,
                }).json()
                if isinstance(created, dict) and created.get("id"):
                    jobs_by_type[report_type] = created
        jobs = list(jobs_by_type.values())
        recent = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat(timespec="seconds").replace("+00:00", "Z")
        downloaded = []
        for job in jobs:
            if job.get("reportTypeId") not in set(targets.values()) or not job.get("id"):
                continue
            reports = _reporting_pages(
                REPORTING + "jobs/" + str(job["id"]) + "/reports", "reports",
                {"pageSize": 200, "createdAfter": recent},
            )
            for report in reports:
                report_id = str(report.get("id") or "")
                download_url = str(report.get("downloadUrl") or "")
                if not report_id or not download_url or not download_url.startswith("https://"):
                    continue
                safe_job = re.sub(r"[^A-Za-z0-9_-]", "_", str(job["id"]))
                safe_report = re.sub(r"[^A-Za-z0-9_-]", "_", report_id)
                target = storage_dir / f"{safe_job}_{safe_report}.csv"
                if target.is_file() and target.stat().st_size:
                    continue
                response = _reporting_request("GET", download_url)
                temporary = target.with_suffix(".csv.part")
                temporary.write_bytes(response.content)
                temporary.replace(target)
                downloaded.append({
                    "job_id": str(job["id"]), "report_id": report_id,
                    "report_type": str(job.get("reportTypeId") or ""),
                    "start_time": report.get("startTime"), "end_time": report.get("endTime"),
                    "file": target.name, "bytes": target.stat().st_size,
                })
        manifest_path = storage_dir / "manifest.json"
        previous = {}
        try:
            previous = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            pass
        all_reports = {item.get("report_id"): item for item in previous.get("reports", []) if isinstance(item, dict)}
        for item in downloaded:
            all_reports[item["report_id"]] = item
        manifest = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "report_jobs": [{"id": str(job.get("id")), "report_type": job.get("reportTypeId")} for job in jobs
                            if job.get("reportTypeId") in set(targets.values())],
            "reports": list(all_reports.values())[-500:],
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"available": bool(manifest["report_jobs"]), "jobs": len(manifest["report_jobs"]), "downloaded": len(downloaded),
                "archived_reports": len(manifest["reports"])}
    except Exception as error:
        return {"available": False, "reason": type(error).__name__}


def _competitor_research(clips: list[dict[str, Any]]) -> dict[str, Any]:
    # Two-to-three focused queries per clip: title, then grounded person/program combinations.
    rows: list[dict[str, Any]] = []
    queries: list[str] = []
    recent_after = (date.today() - timedelta(days=30)).isoformat() + "T00:00:00Z"
    for clip in clips[:5]:
        title = _clean(clip.get("generated_title") or clip.get("outline"))
        transcript = _clean(clip.get("transcript") or "")
        if not title:
            continue
        program = _clean(title.split("|", 1)[0]) if "|" in title else ""
        people = _dedupe(_PROPER.findall(transcript + " " + title), 3)
        clip_queries = [title[:90]]
        for person in people:
            if program and person.casefold() not in program.casefold():
                clip_queries.append(f"{program} {person}"[:90])
            else:
                clip_queries.append(person[:90])
        clip_queries = _dedupe(clip_queries, 3)
        for query in clip_queries:
            queries.append(query)
            try:
                found = _yt_get(YT + "search", {
                    "part": "snippet", "type": "video", "q": query, "order": "viewCount",
                    "publishedAfter": recent_after, "regionCode": "TR", "relevanceLanguage": "tr", "maxResults": 4,
                }).get("items", [])
                ids = []
                for item in found:
                    vid = (item.get("id") or {}).get("videoId")
                    snippet = item.get("snippet") or {}
                    if not vid or _clean(snippet.get("title")).casefold() == title.casefold():
                        continue
                    ids.append(vid)
                    rows.append({
                        "video_id": vid, "title": snippet.get("title", ""), "channel": snippet.get("channelTitle", ""),
                        "published_at": snippet.get("publishedAt", ""), "query": query, "views": 0,
                        "likes": 0, "comments": 0, "top_comments": [],
                    })
                if ids:
                    stats = _yt_get(YT + "videos", {"part": "statistics", "id": ",".join(ids[:4])}).get("items", [])
                    stats_map = {x.get("id"): x.get("statistics") or {} for x in stats}
                    for row in rows:
                        if row["video_id"] in stats_map:
                            st = stats_map[row["video_id"]]
                            row["views"] = int(st.get("viewCount") or 0)
                            row["likes"] = int(st.get("likeCount") or 0)
                            row["comments"] = int(st.get("commentCount") or 0)
                    for vid in ids[:1]:
                        try:
                            comments = _yt_get(YT + "commentThreads", {
                                "part": "snippet", "videoId": vid, "maxResults": 3,
                                "order": "relevance", "textFormat": "plainText",
                            }).get("items", [])
                            target = next((x for x in rows if x["video_id"] == vid), None)
                            if target is not None:
                                target["top_comments"] = [
                                    _clean(((x.get("snippet") or {}).get("topLevelComment") or {}).get("snippet", {}).get("textDisplay", ""))[:220]
                                    for x in comments
                                ]
                        except Exception:
                            pass
            except Exception:
                continue
    unique = {}
    for row in rows:
        unique[row["video_id"]] = row
    rows = sorted(unique.values(), key=lambda x: x.get("views", 0), reverse=True)
    return {"available": bool(rows), "queries": _dedupe(queries, 15), "videos": rows[:20],
            "search_volume": "not_available_not_inferred"}


def _selection_analytics_cache_path(metadata_dir: Path | None) -> Path:
    if metadata_dir is not None:
        base = Path(metadata_dir)
    else:
        from backend.core.path_utils import get_data_directory
        base = get_data_directory()
    base.mkdir(parents=True, exist_ok=True)
    return base / "youtube-selection-analytics.json"


def _cached_video_analytics(metadata_dir: Path | None = None) -> dict[str, Any]:
    """Reuse a recent first-party Analytics snapshot across selection and packaging."""
    cache_path = _selection_analytics_cache_path(metadata_dir)
    now = time.time()
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        cached_at = float(cached.get("cached_at") or 0)
        payload = cached.get("analytics")
        if isinstance(payload, dict) and payload.get("available") and 0 <= now - cached_at < 6 * 60 * 60:
            return payload
    except (OSError, ValueError, TypeError):
        pass

    payload = _collect_video_analytics()
    if payload.get("available"):
        temporary = cache_path.with_suffix(".json.part")
        try:
            temporary.write_text(
                json.dumps({"cached_at": now, "analytics": payload}, ensure_ascii=False),
                encoding="utf-8",
            )
            temporary.replace(cache_path)
        except OSError:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
    return payload


def collect_selection_performance_context(metadata_dir: Path | None = None) -> dict[str, Any]:
    """Return a compact, privacy-safe channel-performance signal for Gemini clip ranking."""
    try:
        analytics = _cached_video_analytics(metadata_dir)
    except Exception as error:
        return {"available": False, "reason": type(error).__name__}
    if not analytics.get("available"):
        return {"available": False, "reason": analytics.get("reason", "analytics_unavailable")}

    videos = [row for row in (analytics.get("videos") or []) if isinstance(row, dict) and row.get("video_title")]

    def number(row: dict[str, Any], key: str) -> float:
        try:
            return float(row.get(key) or 0)
        except (TypeError, ValueError):
            return 0.0

    def compact(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "title": str(row.get("video_title") or "")[:180],
            "views": int(max(0, number(row, "views"))),
            "average_view_percentage": round(number(row, "averageViewPercentage"), 2),
            "average_view_duration_seconds": round(number(row, "averageViewDuration"), 2),
            "likes": int(max(0, number(row, "likes"))),
            "subscribers_gained": int(max(0, number(row, "subscribersGained"))),
        }

    top_by_retention = sorted(
        videos,
        key=lambda row: (number(row, "averageViewPercentage"), number(row, "views")),
        reverse=True,
    )[:5]
    top_by_views = sorted(videos, key=lambda row: number(row, "views"), reverse=True)[:5]
    search_terms = (analytics.get("youtube_search_terms") or {}).get("terms") or []
    return {
        "available": True,
        "window": {"start": analytics.get("start_date"), "end": analytics.get("end_date")},
        "source": analytics.get("source", "youtube_analytics"),
        "top_by_retention": [compact(row) for row in top_by_retention],
        "top_by_views": [compact(row) for row in top_by_views],
        "youtube_search_terms": [
            {"term": str(row.get("term") or "")[:120], "views": int(max(0, number(row, "views")))}
            for row in search_terms[:8]
            if isinstance(row, dict) and row.get("term")
        ],
        "ranking_rule": "Retention and average view duration are secondary ranking signals; preserve transcript truth and editorial quality.",
    }


def collect_channel_analytics(metadata_dir: Path | None = None) -> dict[str, Any]:
    """Fetch first-party Analytics, actual YouTube search terms and daily bulk archives."""
    try:
        analytics = _cached_video_analytics(metadata_dir)
    except Exception as error:
        analytics = {"available": False, "reason": type(error).__name__, "youtube_search_terms": {"available": False, "terms": []}}
    try:
        if metadata_dir is not None:
            archive_dir = Path(metadata_dir) / "youtube-reporting"
        else:
            from backend.core.path_utils import get_data_directory
            archive_dir = get_data_directory() / "youtube-reporting"
        analytics["reporting_archive"] = _sync_reporting_archive(archive_dir)
    except Exception as error:
        analytics["reporting_archive"] = {"available": False, "reason": type(error).__name__}
    return analytics


def collect_competitor_research(title: str, transcript: str = "") -> dict[str, Any]:
    """Fetch a bounded set of recent high-view public videos and sample comments for one clip."""
    try:
        return _competitor_research([{"generated_title": _clean(title), "transcript": _clean(transcript)}])
    except Exception as error:
        return {"available": False, "reason": type(error).__name__, "videos": []}


def _parse_response(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        from backend.pipeline.json_salvage import salvage_json_payload
        value = salvage_json_payload(raw)
        if isinstance(value, dict):
            return value
    raise ValueError("packaging_response_invalid")


def enrich_selected_clips(clips: list[dict[str, Any]], verified_clips: list[Any], doc: Any,
                          call, metadata_dir: Path | None = None) -> dict[str, Any]:
    """Add grounded hook/title/intro/SEO metadata to selected clip dicts in-place."""
    analytics: dict[str, Any] = {"available": False, "reason": "not_connected"}
    competitors: dict[str, Any] = {"available": False, "reason": "not_connected", "videos": []}
    try:
        analytics = collect_channel_analytics(metadata_dir)
    except Exception as error:
        analytics = {"available": False, "reason": type(error).__name__, "youtube_search_terms": {"available": False, "terms": []}}
    try:
        competitors = _competitor_research(clips)
    except Exception as error:
        competitors = {"available": False, "reason": type(error).__name__, "videos": []}

    by_id = {str(item.get("id")): item for item in clips}
    inputs = []
    for clip in verified_clips:
        cid = str(getattr(clip, "clip_id", ""))
        target = by_id.get(cid)
        if target is None:
            continue
        inputs.append({
            "clip_id": cid,
            "current_title": target.get("generated_title") or target.get("outline") or "",
            "thesis": getattr(clip, "thesis", ""),
            "payoff_quote": getattr(clip, "payoff_quote", ""),
            "transcript": _clip_transcript(clip, doc),
        })
    if not inputs:
        report = {"applied": False, "reason": "no_verified_clips", "llm_calls": 0,
                  "channel_analytics_available": analytics.get("available", False),
                  "competitor_research_available": competitors.get("available", False), "clips_enriched": 0}
        if metadata_dir is not None:
            Path(metadata_dir).mkdir(parents=True, exist_ok=True)
            (Path(metadata_dir) / "growth_packaging_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            (Path(metadata_dir) / "competitor_research.json").write_text(json.dumps(competitors, ensure_ascii=False, indent=2), encoding="utf-8")
            (Path(metadata_dir) / "video_audience_context.json").write_text(json.dumps(analytics, ensure_ascii=False, indent=2), encoding="utf-8")
        return report

    prompt = (
        "You are a Turkish YouTube Shorts growth editor. Use the supplied transcript as the factual source. "
        "Use channel Analytics, actual first-party YouTube search terms, and competitor/recent public-video evidence only when clearly relevant to THIS clip. "
        "Never transfer a person, program, team, date or event from another clip. Never invent search volume, trend status, facts or quotes. "
        "For every clip return: recommended_title (bold but accurate, max 70 chars), title_variants (3 distinct accurate options), "
        "hook (a punchy opening line, 3-8 Turkish words, factually grounded), intro_text (one short factual context sentence, 8-16 words; metadata only, NEVER a burned-in 'Giriş:' overlay), "
        "entities (only named people/programs/teams/events explicitly grounded in transcript), search_queries (up to 8 natural Turkish searches including person+program/event combinations when grounded), "
        "hashtags (up to 8: keep up to 3 transcript-grounded topical tags, then add the broad discovery tags youtube/keşfet/short/viral), tags (up to 15 YouTube tags), "
        "scores {title_strength, opening_retention, story_coherence, title_hook_alignment, competitor_pattern_fit} as 0-100 estimates, "
        "early_retention_risk (low/medium/high), retention_improvement (one concise actionable sentence). "
        "Do not claim guaranteed virality. Return strict JSON only: {clips:[{clip_id,...}]}."
    )
    payload = {
        "clips": inputs,
        "channel_analytics": analytics,
        "channel_youtube_search_terms": analytics.get("youtube_search_terms", {"available": False, "terms": []}),
        "daily_reporting_archive": analytics.get("reporting_archive", {"available": False}),
        "competitor_recent_video_research": competitors,
        "research_policy": "Public competitor views/likes/comments are observed signals; owned-channel YT_SEARCH terms are actual queries that drove views on this channel only. Neither is total market search volume.",
    }
    try:
        response = _parse_response(call(prompt, payload))
        result_rows = response.get("clips") if isinstance(response.get("clips"), list) else []
    except Exception as error:
        report = {
            "applied": False, "reason": type(error).__name__, "llm_calls": 1, "channel_analytics_available": analytics.get("available", False),
            "competitor_research_available": competitors.get("available", False), "clips_enriched": 0,
        }
        if metadata_dir is not None:
            Path(metadata_dir).mkdir(parents=True, exist_ok=True)
            (Path(metadata_dir) / "growth_packaging_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            (Path(metadata_dir) / "competitor_research.json").write_text(json.dumps(competitors, ensure_ascii=False, indent=2), encoding="utf-8")
            (Path(metadata_dir) / "video_audience_context.json").write_text(json.dumps(analytics, ensure_ascii=False, indent=2), encoding="utf-8")
        return report

    mapped = {str(row.get("clip_id")): row for row in result_rows if isinstance(row, dict)}
    enriched = 0
    for source in inputs:
        cid = source["clip_id"]
        target = by_id.get(cid)
        item = mapped.get(cid)
        if target is None or item is None:
            continue
        transcript = source["transcript"]
        original = _clean(source["current_title"])
        raw_variants = item.get("title_variants") if isinstance(item.get("title_variants"), list) else []
        variants = [x for x in raw_variants if isinstance(x, str) and _grounded(x, transcript)]
        recommended = _clean(item.get("recommended_title"))
        if recommended and _grounded(recommended, transcript):
            target["original_title"] = original
            target["generated_title"] = recommended[:70]
            target["outline"] = recommended[:70]
        elif original:
            variants = [x for x in variants if x.casefold() != original.casefold()]
        hook = _clean(item.get("hook"))
        intro = _clean(item.get("intro_text"))
        if hook and (len(hook.split()) > 8 or not _grounded(hook, transcript)):
            hook = ""
        if intro and (len(intro.split()) > 18 or not _grounded(intro, transcript)):
            intro = ""
        raw_entities = item.get("entities") if isinstance(item.get("entities"), list) else []
        raw_queries = item.get("search_queries") if isinstance(item.get("search_queries"), list) else []
        raw_hashtags = item.get("hashtags") if isinstance(item.get("hashtags"), list) else []
        raw_tags = item.get("tags") if isinstance(item.get("tags"), list) else []
        entities = _dedupe([x for x in raw_entities if isinstance(x, str) and _grounded(x, transcript)], 10)
        queries = _dedupe([x for x in raw_queries if isinstance(x, str) and _grounded(x, transcript)], 12)
        hashtags = _dedupe([str(x).lstrip("#") for x in raw_hashtags if isinstance(x, str) and _grounded(str(x).lstrip("#"), transcript)], 8)
        hashtags = _dedupe(hashtags[:4] + ["youtube", "keşfet", "short", "viral"], 8)
        tags = _dedupe([x for x in raw_tags if isinstance(x, str) and _grounded(x, transcript)], 15)
        bounded_tags = []
        tag_bytes = 0
        for tag in tags:
            cost = len(tag.encode("utf-8")) + (1 if bounded_tags else 0)
            if tag_bytes + cost <= 480:
                bounded_tags.append(tag)
                tag_bytes += cost
        tags = bounded_tags
        target["hook"] = hook
        target["intro_text"] = intro
        target["title_variants"] = _dedupe(variants, 3)
        target["seo_package"] = {
            "entities": entities, "search_queries": queries, "hashtags": hashtags, "tags": tags,
            "search_volume": "not_available_not_inferred",
        }
        scores = item.get("scores") if isinstance(item.get("scores"), dict) else {}
        target["growth_scores"] = {
            key: max(0, min(100, int(value))) for key, value in scores.items()
            if key in {"title_strength", "opening_retention", "story_coherence", "title_hook_alignment", "competitor_pattern_fit"}
            and isinstance(value, (int, float))
        }
        target["early_retention_risk"] = str(item.get("early_retention_risk") or "unknown")
        target["retention_improvement"] = _clean(item.get("retention_improvement"))[:240]
        target["seo_warnings"] = []
        enriched += 1

    report = {
        "applied": enriched > 0, "clips_enriched": enriched, "llm_calls": 1,
        "channel_analytics_available": analytics.get("available", False),
        "competitor_research_available": competitors.get("available", False),
        "competitor_video_count": len(competitors.get("videos") or []),
        "policy": "Evidence-grounded title/hook/SEO; observed competitor evidence only; no invented search volume or trend guarantees.",
    }
    if metadata_dir is not None:
        Path(metadata_dir).mkdir(parents=True, exist_ok=True)
        (Path(metadata_dir) / "growth_packaging_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        (Path(metadata_dir) / "competitor_research.json").write_text(json.dumps(competitors, ensure_ascii=False, indent=2), encoding="utf-8")
        (Path(metadata_dir) / "video_audience_context.json").write_text(json.dumps(analytics, ensure_ascii=False, indent=2), encoding="utf-8")
        (Path(metadata_dir) / "step4_titles.json").write_text(json.dumps(clips, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
