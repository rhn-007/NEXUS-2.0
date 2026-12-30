"""
NEXUS Internet Research Tool

Uses a visible Playwright-controlled Chromium browser to search the web,
extract readable page content, summarize sources with the configured
language model, and store source material as unverified knowledge.
"""

import ipaddress
import logging
import socket
import subprocess
import threading
import time
import re
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

from bs4 import BeautifulSoup
from playwright.sync_api import (
    Error as PlaywrightError,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)

from core.requirements import asks_for_current, needs_research
from research import ranking
from tools.base import BaseTool
from tools.response import ToolResponse
from research.pipeline import ResearchPipeline
from ui.status import activity


logger = logging.getLogger(__name__)


class ResearchTool(BaseTool):

    name = "research"

    description = (
        "Researches externally verifiable topics using a visible browser, "
        "extracts webpage evidence, summarizes sources, and stores findings. "
        "Use this capability for current, latest, recent, or otherwise "
        "web-dependent facts. For a legacy query argument, provide a canonical "
        "command such as 'research <topic>' and preserve the user's research goal."
    )
    category = "research"
    capabilities = ("web_research", "knowledge_write")
    timeout_seconds = 180.0
    parameters = {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "maxLength": 600},
            "query": {"type": "string"},
        },
        "additionalProperties": False,
    }
    # Reads the web and keeps an unverified note; safe to run again.
    metadata = {"read_only": True, "structured": True, "external_content": True}

    def __init__(self, knowledge_engine, llm, interactive_verification=True):
        self.knowledge = knowledge_engine
        self.llm = llm
        self.interactive_verification = interactive_verification
        self.research_pipeline = ResearchPipeline(llm)
        # Pages that could not be read, per thread, for the current lookup.
        self._unread = threading.local()
        self.max_results = 8
        self.max_page_chars = 6000
        self.navigation_timeout = 30000

        # Research runs in Opera with its own profile, keeping the user's
        # normal Opera profile and personal tabs separate.
        self.browser_path = (
            Path.home()
            / "AppData"
            / "Local"
            / "Programs"
            / "Opera"
            / "opera.exe"
        )
        self.browser_profile = (
            Path.home()
            / "AppData"
            / "Local"
            / "NEXUS"
            / "research-opera-profile"
        )
        self.cdp_endpoint = "http://127.0.0.1:9223"

    def can_handle(self, query):
        """Accept natural research requests, not only 'research ...' commands."""
        text = " ".join(str(query or "").casefold().split())
        if not text:
            return False

        # Explicit research/search verbs are unambiguous. Questions about
        # changing facts use the same test as routing, so personal and PC
        # questions are never sent to the web.
        explicit = re.match(
            r"^(?:(?:please|can you|could you|would you)\s+)?"
            r"(?:research|investigate|look up|lookup|search(?: the web)? for|"
            r"find(?: out)?(?:\s+\w+){0,3}\s+about)\b",
            text,
        )
        return bool(explicit) or needs_research(text)

    def _extract_topic(self, query):
        text = str(query or "").strip()

        prefixes = (
            "research about ",
            "research ",
            "investigate ",
            "learn about ",
            "find information about ",
            "find out about ",
            "look up ",
            "lookup ",
            "search for ",
            "search the web for ",
            "find the current ",
            "find current ",
            "find the latest ",
            "find latest ",
            "get the current ",
            "get current ",
            "get the latest ",
            "get latest ",
        )

        lowered = text.lower()

        for prefix in prefixes:
            if lowered.startswith(prefix):
                text = text[len(prefix):].strip()
                break
        else:
            return ""

        # Separate the research subject from instructions about what to do
        # with the results. Without this, phrases such as "save the findings
        # and give me a summary" become part of the search topic itself.
        instruction = re.compile(
            r"\s*(?:,?\s+and\s+)?"
            r"(?:save\s+(?:the\s+)?(?:important\s+)?"
            r"(?:findings|results|information|research|notes)\b"
            r"|store\s+(?:the\s+)?(?:findings|results|information|research|notes)\b"
            r"|(?:give|provide|write|create)\s+(?:me\s+)?"
            r"(?:a\s+)?(?:short\s+|brief\s+|quick\s+)?"
            r"(?:summary|overview|report)\b"
            r"|summari[sz]e\b)",
            re.IGNORECASE
        )
        match = instruction.search(text)
        if match:
            text = text[:match.start()]

        # Keep the searchable subject separate from follow-on reasoning tasks.
        follow_on = re.search(
            r"(?:[.;:]\s*|\s+(?:and then|then|and)\s+)"
            r"(?:calculate|compute|work out|compare|explain|determine|"
            r"estimate|summarize|summarise|write|show)\b.*$",
            text,
            re.IGNORECASE,
        )
        if follow_on:
            text = text[:follow_on.start()]

        return text.strip(" ,.;:!?")

    def _topic_from_question(self, query):
        """Search subject for a plain question that has no 'research' prefix."""
        text = " ".join(str(query or "").split())
        text = re.sub(
            r"^(?:(?:ok|okay|hey|nexus|please|so)[, ]+)*"
            r"(?:(?:can|could|would|will) (?:you|u) (?:please )?)?"
            r"(?:(?:tell|give|show) me (?:about )?|find(?: out)? |get |look up |"
            r"what(?:'s| is| are) )?",
            "", text, flags=re.IGNORECASE
        )
        text = re.split(
            r"(?:[.;?]\s+|,?\s+(?:and then|then|and)\s+)"
            r"(?=(?:calculate|compute|work out|compare|explain|determine|"
            r"find|provide|cite|include|list|"
            r"estimate|summari[sz]e|write|show|tell|what|how)\b)",
            text, maxsplit=1, flags=re.IGNORECASE
        )[0]
        return text.strip(" ,.;:!?")

    def _is_public_http_url(self, url):
        try:
            parsed = urlparse(url)

            if parsed.scheme not in ("http", "https"):
                return False

            if not parsed.hostname:
                return False

            host = parsed.hostname.lower()

            if host in ("localhost", "localhost.localdomain"):
                return False

            try:
                address = ipaddress.ip_address(host)
                return address.is_global
            except ValueError:
                pass

            addresses = socket.getaddrinfo(
                host,
                None,
                type=socket.SOCK_STREAM
            )

            return bool(addresses) and all(
                ipaddress.ip_address(item[4][0]).is_global
                for item in addresses
            )

        except (ValueError, OSError):
            return False

    def _guard_browser_request(self, route):
        """Prevent browser requests to local or non-public network addresses."""
        url = route.request.url
        scheme = urlparse(url).scheme.lower()

        if scheme in ("data", "blob", "about"):
            route.continue_()
            return

        if scheme not in ("http", "https"):
            route.abort()
            return

        if not self._is_public_http_url(url):
            logger.warning("Blocked non-public browser request: %s", url)
            route.abort()
            return

        route.continue_()

    def _looks_like_challenge(self, page):
        try:
            title = page.title().lower()
            body = page.locator("body").inner_text(timeout=5000).lower()
            sample = f"{title} {body[:5000]}"
        except PlaywrightError:
            return False

        indicators = (
            "captcha",
            "verify you are human",
            "unusual traffic",
            "automated queries",
            "security check",
            "are you a robot",
            "access denied"
        )

        return any(indicator in sample for indicator in indicators)

    def _wait_for_manual_verification(self, page):
        if not self.interactive_verification:
            logger.warning(
                "A browser verification challenge appeared during a scheduled "
                "research session. Skipping it because no interactive CLI is available."
            )
            return False

        # Hide the animation while the terminal is used for this prompt.
        with activity(None):
            print(
                "\nNEXUS research browser needs manual verification. "
                "Complete the check in the Chromium window, then press "
                "Enter here to continue."
            )

            try:
                input("Press Enter after completing verification...")
            except (EOFError, KeyboardInterrupt):
                return False

        try:
            page.wait_for_load_state(
                "domcontentloaded",
                timeout=10000
            )
            page.wait_for_timeout(1000)
        except PlaywrightError:
            pass

        return not self._looks_like_challenge(page)

    def _normalize_result_url(self, url, base_url):
        url = urljoin(base_url, url)
        parsed = urlparse(url)

        if "duckduckgo.com" in (parsed.hostname or ""):
            target = parse_qs(parsed.query).get("uddg")

            if target:
                url = unquote(target[0])

        return url

    def _search_web(self, page, topic):
        search_url = (
            "https://html.duckduckgo.com/html/?q="
            + quote_plus(topic)
        )

        page.goto(
            search_url,
            wait_until="domcontentloaded",
            timeout=self.navigation_timeout
        )
        page.wait_for_timeout(1200)

        if self._looks_like_challenge(page):
            if not self._wait_for_manual_verification(page):
                return []

        results = []
        seen_urls = set()
        links = page.locator("a.result__a")

        try:
            links.first.wait_for(
                state="attached",
                timeout=10000
            )
        except PlaywrightTimeoutError:
            return results

        for index in range(min(links.count(), 30)):
            link = links.nth(index)

            href = link.get_attribute("href")
            title = link.inner_text().strip()

            if not href or not title:
                continue

            url = self._normalize_result_url(href, page.url)

            if (
                not self._is_public_http_url(url)
                or url in seen_urls
            ):
                continue

            results.append({
                "title": title,
                "url": url
            })
            seen_urls.add(url)

            if len(results) >= self.max_results:
                break

        return results

    def _search_results(self, page, topic):
        """Search, make sure a primary source is looked for, and put it first."""
        results = self._search_web(page, topic)
        if results and asks_for_current(topic) and not any(
            ranking.authority(item["url"], topic) == 2 for item in results
        ):
            seen = {item["url"] for item in results}
            results += [
                item for item in self._search_web(page, topic + " official")
                if item["url"] not in seen
                and ranking.authority(item["url"], topic) == 2
            ]
        results.sort(key=lambda item: ranking.authority(item["url"], topic),
                     reverse=True)
        return results[:self.max_results]

    # One version or figure needs far fewer pages than a written brief.
    FACT_PAGE_LIMIT = 4

    @staticmethod
    def _clean_page_text(text, keep_short=False):
        """Remove common boilerplate and normalize extracted article text."""
        lines = []
        seen = set()
        boilerplate = (
            "subscribe to our newsletter", "sign up for our newsletter",
            "accept all cookies", "cookie policy", "privacy policy",
            "terms of service", "all rights reserved", "share this article",
            "read more:", "related articles", "you may also like",
            "advertisement", "skip to content", "skip to main content",
        )
        for raw_line in str(text or "").splitlines():
            line = " ".join(raw_line.split()).strip()
            # Official pages list versions and figures on short lines.
            short = len(line) < 35 and not (
                keep_short and re.search(r"\d|[A-Z][a-z]+", line))
            if short or line.casefold() in seen:
                continue
            lowered = line.casefold()
            if any(marker in lowered for marker in boilerplate):
                continue
            seen.add(lowered)
            lines.append(line)
        return " ".join(lines)

    @staticmethod
    def _looks_like_listing_page(title, text):
        sample = (str(title or "") + " " + str(text or "")[:1800]).casefold()
        markers = (
            "news archive", "latest news", "all articles", "topic:",
            "search results", "category:", "tag archive", "press releases",
        )
        return any(marker in sample for marker in markers)

    @staticmethod
    def _publication_date(soup):
        """The date a page states for itself as YYYY-MM-DD, or ""."""
        candidates = []
        for key in ("article:modified_time", "article:published_time",
                    "dateModified", "datePublished"):
            for attribute in ("property", "name", "itemprop"):
                node = soup.find(attrs={attribute: key})
                if node:
                    candidates.append(node.get("content") or node.get("datetime"))
        for script in soup.find_all("script", type="application/ld+json"):
            candidates.extend(re.findall(
                r'"date(?:Modified|Published)"\s*:\s*"([^"]+)"',
                script.get_text()))
        for value in candidates:
            match = re.match(r"\s*((?:19|20)\d\d-\d\d-\d\d)", str(value or ""))
            if match:
                return match.group(1)
        return ""

    def _extract_page(self, page, url, topic=""):
        if not self._is_public_http_url(url):
            return None

        page.goto(url, wait_until="domcontentloaded",
                  timeout=self.navigation_timeout)
        page.wait_for_timeout(700)

        if self._looks_like_challenge(page):
            if not self._wait_for_manual_verification(page):
                return None

        final_url = page.url
        if not self._is_public_http_url(final_url):
            return None

        soup = BeautifulSoup(page.content(), "html.parser")
        # Read before scripts and headers, which carry it, are removed.
        published_at = self._publication_date(soup)
        for element in soup.select(
            "script, style, nav, footer, header, form, noscript, svg, "
            "iframe, aside, [role='navigation'], [role='banner'], "
            "[role='contentinfo'], .advertisement, .ads, .cookie, "
            ".newsletter, .social-share, .related-articles"
        ):
            element.decompose()

        title_node = soup.find("h1") or (soup.title if soup.title else None)
        title = (title_node.get_text(" ", strip=True) if title_node
                 else urlparse(final_url).netloc)

        # Prefer semantic article containers; fall back to the largest
        # content-like block instead of blindly storing the whole body.
        candidates = soup.select("article, main, [itemprop='articleBody']")
        if candidates:
            main = max(candidates, key=lambda node: len(node.get_text(" ", strip=True)))
        else:
            main = soup.body
        if not main:
            return None

        official = bool(topic) and ranking.authority(final_url, topic) == 2
        text = self._clean_page_text(main.get_text("\n", strip=True),
                                     keep_short=official)
        if len(text) < 350 or (
                not official and self._looks_like_listing_page(title, text)):
            return None

        # Reject pages dominated by short link-like fragments or repeated
        # headings; these are usually indexes rather than substantive articles.
        words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", text)
        if len(words) < 65 or len(set(w.casefold() for w in words)) < 25:
            return None

        return {
            "title": title[:250],
            "published_at": published_at,
            "url": final_url,
            "source": urlparse(final_url).netloc,
            "publisher": urlparse(final_url).netloc,
            "content": text[:self.max_page_chars],
            "full_text": text[:40000],
            "extraction_type": "article" if candidates else "main_content",
        }

    def _connect_to_opera(self, playwright):
        """Connect to the dedicated Opera research instance over CDP."""
        try:
            return playwright.chromium.connect_over_cdp(
                self.cdp_endpoint,
                timeout=3000
            )
        except PlaywrightError:
            pass

        if not self.browser_path.exists():
            raise FileNotFoundError(
                f"Opera was not found at: {self.browser_path}"
            )

        self.browser_profile.mkdir(
            parents=True,
            exist_ok=True
        )

        command = [
            str(self.browser_path),
            "--remote-debugging-port=9223",
            "--remote-allow-origins=*",
            f"--user-data-dir={self.browser_profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "about:blank"
        ]

        subprocess.Popen(command, shell=False)

        last_error = None

        for _ in range(20):
            try:
                return playwright.chromium.connect_over_cdp(
                    self.cdp_endpoint,
                    timeout=3000
                )
            except PlaywrightError as error:
                last_error = error
                time.sleep(0.5)

        raise PlaywrightError(
            f"Could not connect to Opera's debugging endpoint: {last_error}"
        )

    def _note_unread(self, url):
        store = getattr(self, "_unread", None)
        if store is not None:
            store.urls = getattr(store, "urls", []) + [url]

    def _unread_pages(self):
        return list(getattr(getattr(self, "_unread", None), "urls", []))

    def _collect_pages(self, topic):
        with sync_playwright() as playwright:
            browser = self._connect_to_opera(playwright)

            try:
                if not browser.contexts:
                    raise PlaywrightError(
                        "Opera did not provide a browser context."
                    )

                context = browser.contexts[0]

                # Remove the startup blank tab from NEXUS's dedicated
                # research profile before opening the research tab.
                for existing_page in context.pages:
                    if not existing_page.is_closed():
                        existing_page.close()

                page = context.new_page()

                try:
                    # Apply the request guard only to NEXUS's research tab,
                    # not to the user's other tabs in the same Opera instance.
                    page.route(
                        "**/*",
                        self._guard_browser_request
                    )

                    search_results = self._search_results(page, topic)

                    if not search_results:
                        return []

                    pages = []

                    for result in search_results:
                        if (ranking.is_fact_lookup(topic)
                                and len(pages) >= self.FACT_PAGE_LIMIT):
                            break
                        try:
                            extracted = self._extract_page(
                                page,
                                result["url"],
                                topic
                            )

                            if extracted:
                                pages.append(extracted)
                            else:
                                self._note_unread(result["url"])

                        except PlaywrightError as error:
                            self._note_unread(result["url"])
                            logger.warning(
                                "Could not retrieve research page %s: %s",
                                result["url"],
                                error
                            )

                    return pages

                finally:
                    if not page.is_closed():
                        page.close()

            finally:
                # This is NEXUS's dedicated Opera profile and debugging
                # endpoint, so close that browser instance when research ends.
                try:
                    cdp_session = browser.new_browser_cdp_session()
                    cdp_session.send("Browser.close")
                except PlaywrightError as error:
                    logger.warning(
                        "Could not explicitly close the research browser: %s",
                        error
                    )
                finally:
                    # Ensure Playwright also releases its CDP connection.
                    browser.close()

    def execute(self, query=None, topic=None):
        subject = " ".join(str(topic or "").split())
        if not subject:
            subject = self._extract_topic(query)
        if not subject and self.can_handle(query):
            subject = self._topic_from_question(query)
        return self.research_topic(subject, research_question=query or subject)

    def research_topic(self, topic, research_question=None):
        topic = (topic or "").strip()
        query = research_question or f"Research about {topic}"

        if not topic:
            return ToolResponse.failure(
                "Please provide a research topic."
            )

        if getattr(self, "_unread", None) is not None:
            self._unread.urls = []

        try:
            pages = self._collect_pages(topic)
            unread = self._unread_pages()

            if not pages:
                tried = ("\nPages I tried but could not read:\n"
                         + "\n".join(f"- {url}" for url in unread[:5])
                         if unread else "")
                return ToolResponse.failure(
                    "I couldn't extract usable research pages. "
                    "A search challenge may need to be completed, or "
                    "the search engine may not have returned results." + tried
                )

            summary, session_id, accepted_count = (
                self.research_pipeline.analyse_and_store(
                    topic=topic,
                    query=query,
                    pages=pages,
                    depth="adaptive"
                )
            )

            if not summary:
                return ToolResponse.failure(
                    f"I extracted and preserved {accepted_count} relevant "
                    "source(s) in the research database, but could not produce "
                    "a sufficiently supported research summary. This can happen "
                    "when the sources do not cover all requested aspects, when "
                    "there are too few independent publishers, or when model "
                    "analysis fails. No incomplete summary was added to general "
                    "knowledge; the source records remain available for follow-up."
                )

            # Keep raw source material and provenance in ResearchStore.
            # The general knowledge table receives one concise synthesis,
            # not a separate copy of every noisy webpage extraction.
            accepted_pages = [
                page for page in pages
                if page.get("relevance_score", 0.0) >= 0.25
                and len(page.get("content", "")) >= 350
            ]
            saved_count = 0
            if accepted_pages and summary.strip():
                primary_source = accepted_pages[0]
                knowledge_id = self.knowledge.save_knowledge(
                    topic=topic,
                    title=f"Research brief: {topic}",
                    content=summary.strip(),
                    source_url=primary_source.get("url", ""),
                    source_name="NEXUS research synthesis; source records retained separately",
                    confidence=0.0,
                    verification_status="unverified",
                    tags="web research, synthesized findings"
                )
                if knowledge_id is not None:
                    saved_count = 1

            # Same order as the SOURCE numbers in the brief.
            ranked = ranking.rank(accepted_pages or pages, topic)
            found = ranking.findings(topic, query, ranked)
            stated = ranking.describe(found)
            if found and ranking.conflicting(found):
                stated += "\n" + ranking.conflict_note(found)

            direct = ranking.direct_answer(query, found)
            # Stated facts come first so a shortened view still has them.
            result_message = (
                f"Research results for: {topic}\n\n"
                + (f"Stated by the sources:\n{stated}\n\n" if stated else "")
                + ("" if direct else f"{summary}\n\n")
                + ("" if direct else
                   f"Sources extracted: {len(pages)}\n"
                   f"New knowledge entries saved: {saved_count}\n"
                   "Saved entries remain UNVERIFIED until reviewed.")
            ).rstrip()

            self.knowledge.record_activity(
                activity="web_research_completed",
                topic=topic,
                details=(
                    f"Extracted {len(pages)} sources; "
                    f"saved {saved_count} new entries."
                ),
                status="completed"
            )

            sources = [
                {
                    "title": str(page.get("title") or "")[:200],
                    "url": str(page.get("url") or ""),
                    "publisher": str(page.get("publisher") or ""),
                    "published_at": str(page.get("published_at") or ""),
                    "number": number,
                    "official": ranking.authority(page.get("url"), topic) == 2,
                    "tier": ranking.tier_label(page.get("url"), topic),
                }
                for number, page in enumerate(ranked[:5], 1)
                if page.get("url")
            ]
            if direct:
                # The link list and date caveats the agent would have added.
                result_message += f"\n\nSources (retrieved {time.strftime('%Y-%m-%d')}), not independently verified:\n" + "\n".join(
                    f"[{item['number']}] {item['title']} ({item['tier']}, "
                    + (f"page dated {item['published_at'][:10]}" if item["published_at"]
                       else "no publication date found")
                    + f"): {item['url']}" for item in sources)
                first = found[0]
                if first["kind"] == "figure":
                    if (first["year"] < time.localtime().tm_year - 1
                            or first["projection"]):
                        result_message += (
                            "\nThe sources do not establish a current figure: the "
                            "best one found is old, undated or a projection.")
                    else:
                        result_message += (
                            f"\nThis is the figure for {first['period']}, the latest "
                            "these sources state, not a real-time count.")
                    if not first["official"]:
                        missed = [item["url"] for item in sources if item["official"]]
                        missed += [url for url in unread
                                   if ranking.authority(url, topic) == 2]
                        result_message += (
                            "\nNo official source gave me this figure."
                            + (" I could not get it from: " + ", ".join(missed[:3])
                               if missed else ""))
                when = first.get("date") or first.get("period") or "no date stated"
                spoken = (f"The sources give {first['value'].split(' (')[0]}, "
                          f"{when}. Not independently verified.")
            else:
                spoken = f"Here is what I found about {topic}."

            return ToolResponse.success(
                result_message,
                {"summary": summary.strip(), "sources": sources,
                 "spoken": spoken,
                 "brief": (f"Research results for: {topic}" if direct
                           else summary.strip()),
                 "findings": found, "stated": stated, "unread": unread[:5],
                 "retrieved_at": time.strftime("%Y-%m-%d")},
            )

        except PlaywrightError as error:
            logger.error("Internet research browser failed: %s", error)
            self.knowledge.record_activity(
                activity="web_research_failed",
                topic=topic,
                details=str(error),
                status="failed"
            )
            return ToolResponse.failure(
                "Internet research could not complete in Opera. "
                "Check your internet connection and browser installation."
            )

        except Exception as error:
            logger.exception("Internet research failed.")
            self.knowledge.record_activity(
                activity="web_research_failed",
                topic=topic,
                details=str(error),
                status="failed"
            )
            return ToolResponse.failure(
                "I encountered an error while researching that topic."
            )
