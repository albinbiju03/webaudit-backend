import copy
import json
import logging
import os
import uuid
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from openai import OpenAI  # <-- OPENAI SDK FOR GROQ

from .dsa_engine import AuditLRUCache
from .models import WebsiteAudit
from .scoring import (
    analyze_advanced_seo,
    analyze_broken_links,
    analyze_heading_structure,
    analyze_images,
    analyze_language,
    analyze_links,
    analyze_mobile_readiness,
    analyze_nofollow_links,
    analyze_page_size,
    analyze_performance_details,
    analyze_robots_meta,
    analyze_score_categories,
    analyze_security_headers,
    analyze_structured_data,
    analyze_text_ratio,
    calculate_accessibility_score,
    calculate_enhanced_security_score,
    calculate_performance_score,
    calculate_seo_score,
    calculate_technical_seo_score,
    calculate_weighted_overall_score,
    check_favicon,
    check_robots_txt,
    check_sitemap,
    create_audit_summary,
    get_score_grade,
    get_score_status,
    rank_recommendations,
    run_dsa_site_analysis,
)

logger = logging.getLogger(__name__)

# ============================================================
# CONFIGURATION & LRU CACHE
# ============================================================

SCORE_WEIGHTS = {
    "seo": 30,
    "technical_seo": 20,
    "accessibility": 15,
    "performance": 20,
    "security": 15,
}

REQUEST_TIMEOUT = 10
USER_AGENT = "AI-Website-Auditor/4.2"

REQUEST_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,"
        "application/xml;q=0.9,*/*;q=0.8"
    ),
}

AUDIT_LRU_CACHE = AuditLRUCache(max_size=64, ttl_seconds=300)


# ============================================================
# BASIC VIEWS
# ============================================================

def backend_home(request):
    return render(request, "index.html")


def health_check(request):
    return JsonResponse({
        "status": "success",
        "message": "AI Website Auditor API is running.",
        "version": "4.2.0",
        "ai_enabled": True,
        "ai_provider": "groq",
        "cache": AUDIT_LRU_CACHE.stats(),
    })


# ============================================================
# URL & SAFE EXECUTION HELPERS
# ============================================================

def normalize_url(value):
    value = (value or "").strip()
    if not value:
        return None
    if not value.startswith(("http://", "https://")):
        value = "https://" + value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https"):
        return None
    if not parsed.netloc:
        return None
    return value


def request_payload(request):
    if request.method == "GET":
        return request.GET.get("url") or request.GET.get("website")
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None
    return body.get("website") or body.get("url")


def safe_call(fn, fallback, *args, **kwargs):
    try:
        result = fn(*args, **kwargs)
        return result if result is not None else fallback
    except Exception as exc:
        logger.warning("Sub-check %s failed: %s",
                       getattr(fn, "__name__", fn), exc)
        return fallback


# ============================================================
# RECOMMENDATION HELPERS
# ============================================================

def unique_recommendations(items):
    output = []
    seen = set()
    for item in items:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            output.append(cleaned)
    return output


def infer_priority_rank(message):
    text = (message or "").lower()
    high_keywords = (
        "https", "page title", "h1 heading", "no h1", "noindex",
        "robots.txt", "sitemap.xml", "broken link", "very slow",
    )
    if any(word in text for word in high_keywords):
        return 1
    medium_keywords = (
        "meta description", "canonical", "viewport", "alt text",
        "slow", "hsts", "content-security-policy", "x-content-type-options",
        "skipped levels", "dom nesting",
    )
    if any(word in text for word in medium_keywords):
        return 2
    return 3


# ============================================================
# WEBSITE AUDIT
# ============================================================

@csrf_exempt
def analyze_website(request):
    if request.method not in ("GET", "POST"):
        return JsonResponse({"status": "error", "message": "Only GET and POST requests are allowed."}, status=405)

    raw_url = request_payload(request)
    url = normalize_url(raw_url)

    if not url:
        return JsonResponse({"status": "error", "message": "Please provide a valid website URL."}, status=400)

    bypass_cache = str(request.GET.get("nocache", "")
                       ).lower() in ("1", "true", "yes")
    if not bypass_cache:
        cached_payload = AUDIT_LRU_CACHE.get(url)
        if cached_payload is not None:
            response_copy = copy.deepcopy(cached_payload)
            response_copy["cache_hit"] = True
            response_copy["cache_stats"] = AUDIT_LRU_CACHE.stats()
            return JsonResponse(response_copy, json_dumps_params={"indent": 2})

    scan_id = str(uuid.uuid4())
    session = requests.Session()
    session.headers.update(REQUEST_HEADERS)

    try:
        response = session.get(
            url, timeout=REQUEST_TIMEOUT, allow_redirects=True)
        final_url = response.url or url
        raw_html = response.text or ""
        soup = BeautifulSoup(raw_html, "html.parser")

        title_tag = soup.find("title")
        title = title_tag.get_text(" ", strip=True) if title_tag else ""

        description_tag = soup.find("meta", attrs={"name": "description"})
        description = (description_tag.get("content")
                       or "").strip() if description_tag else ""

        headings = soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"])
        h1_count = len(soup.find_all("h1"))
        images = soup.find_all("img")
        images_without_alt = [
            image for image in images
            if image.get("alt") is None or not str(image.get("alt") or "").strip()
        ]
        links = soup.find_all("a", href=True)
        paragraphs = soup.find_all("p")
        raw_text = " ".join([p.get_text(" ", strip=True)
                            for p in paragraphs if p.get_text(" ", strip=True)])
        words = raw_text.split()
        word_count = len(words)
        extracted_text = " ".join(words[:1000])

        advanced_seo = safe_call(analyze_advanced_seo, {
                                 "score": 0, "recommendations": []}, soup, final_url)
        robots_meta = safe_call(analyze_robots_meta, {
                                "exists": False, "indexable": True, "followable": True, "recommendations": []}, soup)
        robots = safe_call(check_robots_txt, {"exists": False, "sitemaps": [
        ], "recommendations": []}, final_url, session=session)
        sitemap = safe_call(check_sitemap, {"exists": False, "url_count": 0, "recommendations": [
        ]}, final_url, robots, session=session)
        link_analysis = safe_call(analyze_links, {"total": len(
            links), "internal": 0, "external": 0, "empty": 0, "internal_urls": [], "external_urls": []}, soup, final_url)
        broken_links = safe_call(analyze_broken_links, {
                                 "checked": 0, "broken": 0, "working": 0, "broken_urls": []}, link_analysis, max_links=8, timeout=2.5)
        nofollow_links = safe_call(analyze_nofollow_links, {
                                   "count": 0, "urls": []}, soup)

        dsa_metrics = safe_call(
            run_dsa_site_analysis,
            {"bfs_crawl": {"pages": []}, "route_prefixes": [], "dom_tree": {}},
            soup=soup, start_url=final_url, max_pages=3, max_depth=1, timeout=2.5, initial_html=raw_html, session=session,
        )
        bfs_crawl = dsa_metrics.get("bfs_crawl") or {}
        crawled_pages = bfs_crawl.get("pages") or []
        dom_tree = dsa_metrics.get("dom_tree") or {}

        favicon = safe_call(check_favicon, {"exists": False, "valid": False, "recommendations": [
        ]}, soup, final_url, session=session)
        language = safe_call(analyze_language, {
                             "exists": False, "language": None, "recommendations": []}, soup)
        structured_data = safe_call(analyze_structured_data, {
                                    "exists": False, "count": 0, "recommendations": []}, soup)
        mobile_readiness = safe_call(analyze_mobile_readiness, {
                                     "mobile_ready": False, "viewport": None, "recommendations": []}, soup)
        heading_structure = safe_call(analyze_heading_structure, {"counts": {
        }, "heading_levels": [], "skipped_levels": [], "recommendations": []}, soup)
        image_analysis = safe_call(
            analyze_images, {"total": len(images), "recommendations": []}, soup)
        page_size = safe_call(analyze_page_size, {
                              "bytes": 0, "kilobytes": 0, "recommendations": []}, response)
        text_ratio = safe_call(analyze_text_ratio, {
                               "text_bytes": 0, "html_bytes": 0, "ratio_percent": 0, "recommendations": []}, soup, response)
        security_headers = safe_call(analyze_security_headers, {
                                     "headers": {}, "recommendations": []}, response)
        performance_details = safe_call(analyze_performance_details, {
                                        "response_time_seconds": 0, "recommendations": []}, response)

        seo_score, seo_recommendations = calculate_seo_score(
            title, description, h1_count)
        accessibility_score, accessibility_recommendations = calculate_accessibility_score(
            len(images), len(images_without_alt))
        performance_score, performance_recommendations = calculate_performance_score(
            response)
        security_score, security_recommendations = calculate_enhanced_security_score(
            final_url, security_headers)
        technical_seo_score = calculate_technical_seo_score(
            advanced_seo, favicon, language, structured_data, mobile_readiness, robots, sitemap, robots_meta)

        sources = [
            seo_recommendations, accessibility_recommendations, performance_recommendations,
            security_recommendations, advanced_seo.get(
                "recommendations", []), robots_meta.get("recommendations", []),
            robots.get("recommendations", []), sitemap.get(
                "recommendations", []), favicon.get("recommendations", []),
            language.get("recommendations", []), structured_data.get(
                "recommendations", []),
            mobile_readiness.get("recommendations", []), page_size.get(
                "recommendations", []),
            text_ratio.get("recommendations", []), heading_structure.get(
                "recommendations", []),
            image_analysis.get("recommendations", []), security_headers.get(
                "recommendations", []),
            performance_details.get("recommendations", []),
        ]

        raw_recommendations = []
        for source in sources:
            if isinstance(source, list):
                raw_recommendations.extend(source)

        if broken_links.get("broken", 0) > 0:
            raw_recommendations.append(
                f"Fix {broken_links['broken']} broken link(s).")
        if dom_tree.get("deep_dom_warning"):
            raw_recommendations.append(
                f"Reduce deep DOM nesting (max depth: {dom_tree.get('max_dom_depth', '?')}).")

        recommendations = unique_recommendations(raw_recommendations)
        prioritized_tuples = [(infer_priority_rank(msg), msg)
                              for msg in recommendations]
        ranked_recommendations = rank_recommendations(prioritized_tuples)

        overall_score = calculate_weighted_overall_score(
            seo_score=seo_score, technical_seo_score=technical_seo_score,
            accessibility_score=accessibility_score, performance_score=performance_score,
            security_score=security_score,
        )
        score_grade = get_score_grade(overall_score)
        category_scores = analyze_score_categories(
            seo_score=seo_score, technical_seo_score=technical_seo_score,
            accessibility_score=accessibility_score, performance_score=performance_score,
            security_score=security_score,
        )
        audit_summary = create_audit_summary(
            overall_score=overall_score, score_grade=score_grade,
            category_scores=category_scores, recommendations=recommendations,
        )

        audit_id = None
        try:
            audit_record = WebsiteAudit.objects.create(
                url=url, website=final_url, http_status=response.status_code,
                page_title=title, meta_description=description, heading_count=len(
                    headings),
                h1_count=h1_count, image_count=len(images), images_without_alt=len(images_without_alt),
                link_count=len(links), seo_score=seo_score, technical_seo_score=technical_seo_score,
                accessibility_score=accessibility_score, security_score=security_score,
                performance_score=performance_score, overall_score=overall_score,
                title_length=len(title), description_length=len(description),
                recommendations=recommendations, ai_insights={},
            )
            audit_id = audit_record.id
        except Exception as db_err:
            logger.warning("Failed to persist WebsiteAudit record: %s", db_err)

        payload = {
            "status": "success", "audit_id": audit_id, "scan_id": scan_id,
            "cache_hit": False, "cache_stats": AUDIT_LRU_CACHE.stats(),
            "analyzed_at": datetime.now(timezone.utc).isoformat(),
            "website": url, "final_url": final_url, "http_status": response.status_code,
            "page_title": title, "meta_description": description, "heading_count": len(headings),
            "h1_count": h1_count, "image_count": len(images), "images_without_alt": len(images_without_alt),
            "link_count": len(links), "word_count": word_count, "extracted_text": extracted_text,
            "seo_score": seo_score, "technical_seo_score": technical_seo_score,
            "accessibility_score": accessibility_score, "security_score": security_score,
            "performance_score": performance_score, "overall_score": overall_score,
            "score_grade": score_grade, "overall_status": get_score_status(overall_score),
            "category_scores": category_scores, "audit_summary": audit_summary,
            "score_weights": SCORE_WEIGHTS, "advanced_seo": advanced_seo,
            "robots_meta": robots_meta, "link_analysis": link_analysis,
            "broken_links": broken_links, "nofollow_links": nofollow_links,
            "crawled_pages": crawled_pages, "dsa_metrics": dsa_metrics,
            "robots_txt": robots, "sitemap": sitemap, "favicon": favicon,
            "language": language, "structured_data": structured_data,
            "mobile_readiness": mobile_readiness, "page_size": page_size,
            "text_ratio": text_ratio, "heading_structure": heading_structure,
            "image_analysis": image_analysis, "security_headers": security_headers,
            "performance_details": performance_details, "recommendations": recommendations,
            "ranked_recommendations": ranked_recommendations,
        }

        AUDIT_LRU_CACHE.put(url, copy.deepcopy(payload))
        AUDIT_LRU_CACHE.put(final_url, copy.deepcopy(payload))

        return JsonResponse(payload, json_dumps_params={"indent": 2})

    except requests.exceptions.Timeout:
        return JsonResponse({"status": "error", "website": url, "message": "The website took too long to respond."}, status=408)
    except requests.exceptions.SSLError:
        return JsonResponse({"status": "error", "website": url, "message": "SSL certificate verification failed."}, status=502)
    except requests.exceptions.ConnectionError:
        return JsonResponse({"status": "error", "website": url, "message": "Could not connect to the website."}, status=502)
    except requests.exceptions.RequestException as error:
        return JsonResponse({"status": "error", "website": url, "message": "Unable to access the website.", "details": str(error)}, status=502)
    except Exception as error:
        logger.exception("Unexpected error in analyze_website for %s", url)
        return JsonResponse({"status": "error", "website": url, "message": "An unexpected error occurred while analyzing the website.", "details": str(error)}, status=500)
    finally:
        session.close()


# ============================================================
# AI INSIGHTS — GROQ (FREE TIER)
# ============================================================

@csrf_exempt
def ai_insights(request):
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Only POST requests are allowed."}, status=405)

    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        return JsonResponse({
            "status": "unavailable",
            "provider": "groq",
            "message": "GROQ_API_KEY environment variable is not configured on the server.",
        }, status=503)

    try:
        body = request.body.decode("utf-8") or "{}"
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"status": "error", "message": "Invalid JSON body."}, status=400)

    audit = payload.get("audit")
    audit_id = payload.get("audit_id")

    if not isinstance(audit, dict):
        return JsonResponse({"status": "error", "message": "Provide an audit object."}, status=400)

    recommendations = audit.get("recommendations", [])
    if not isinstance(recommendations, list):
        recommendations = []

    ranked_recs = audit.get("ranked_recommendations", [])
    if not isinstance(ranked_recs, list):
        ranked_recs = []

    compact = {
        "website": audit.get("website"),
        "overall_score": audit.get("overall_score"),
        "score_grade": audit.get("score_grade"),
        "overall_status": audit.get("overall_status"),
        "seo_score": audit.get("seo_score"),
        "technical_seo_score": audit.get("technical_seo_score"),
        "accessibility_score": audit.get("accessibility_score"),
        "security_score": audit.get("security_score"),
        "performance_score": audit.get("performance_score"),
        "dom_tree": (audit.get("dsa_metrics") or {}).get("dom_tree", {}),
        "route_prefixes": (audit.get("dsa_metrics") or {}).get("route_prefixes", []),
        "ranked_recommendations": ranked_recs[:20],
        "recommendations": recommendations[:20],
    }

    prompt = f"""
You are a senior technical SEO, accessibility, security, and web-performance consultant.
Analyze the website audit data below and return ONLY valid JSON with these exact keys:
summary, priority_actions, seo_explanation, technical_explanation, performance_explanation, accessibility_explanation, security_explanation.
Priority actions must be an array of objects with keys: priority (high/medium/low), issue, why_it_matters, action.
Do not wrap the JSON in Markdown code blocks. Just return the raw JSON.

Audit data:
{json.dumps(compact, ensure_ascii=False, indent=2)}
""".strip()

    try:
        client = OpenAI(
            api_key=api_key,
            base_url="https://api.groq.com/openai/v1"
        )
        response = client.chat.completions.create(
            model="openai/gpt-oss-120b",  # <-- FIXED MODEL NAME
            messages=[{"role": "user", "content": prompt}],
            temperature=0.2,
        )
        raw_response = response.choices[0].message.content.strip()

    except Exception as error:
        return JsonResponse({
            "status": "unavailable",
            "provider": "groq",
            "message": f"Groq API Error: {str(error)}",
            "details": repr(error),
        }, status=503)

    # Clean up potential markdown blocks just in case
    if raw_response.startswith("```json"):
        raw_response = raw_response[7:]
    elif raw_response.startswith("```"):
        raw_response = raw_response[3:]
    if raw_response.endswith("```"):
        raw_response = raw_response[:-3]

    raw_response = raw_response.strip()

    try:
        insights = json.loads(raw_response)
    except json.JSONDecodeError as json_err:
        return JsonResponse({
            "status": "error",
            "provider": "groq",
            "message": f"JSON Decode Error: {str(json_err)}",
            "raw_response": raw_response[:5000],
        }, status=502)

    if audit_id:
        try:
            record = WebsiteAudit.objects.get(id=audit_id)
            record.ai_insights = insights
            record.save()
        except WebsiteAudit.DoesNotExist:
            pass

    return JsonResponse({
        "status": "success",
        "provider": "groq",
        "model": "openai/gpt-oss-120b",
        "insights": insights,
    })
