from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from urllib.parse import urlparse

import aiohttp


class CommonCrawlHarvester:
    COLLINDEX_URL = "https://index.commoncrawl.org/collinfo.json"
    MAX_RETRIES = 3
    RETRY_BACKOFF_SECONDS = 1.5
    PER_HOST_LIMIT = 3

    def __init__(self, logger: logging.Logger, concurrency: int, timeout: float) -> None:
        self.logger = logger
        self.concurrency = concurrency
        self.timeout = timeout

    async def harvest(self, domain: str, alive_endpoints: list[str]) -> list[str]:
        alive_hosts = {host for item in alive_endpoints if (host := self._extract_host(item))}
        if not alive_hosts:
            return []

        scopes = self._build_scope_patterns(domain)
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        connector = aiohttp.TCPConnector(
            limit=self.concurrency,
            limit_per_host=min(self.PER_HOST_LIMIT, self.concurrency),
            ttl_dns_cache=300,
        )
        semaphore = asyncio.Semaphore(self.concurrency)

        async with aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            headers={"User-Agent": "BBTrecon/0.1"},
        ) as session:
            indexes = await self._get_latest_indexes(session)
            tasks = [
                self._query_scope_index(session=session, semaphore=semaphore, scope=scope, index=index)
                for index in indexes
                for scope in scopes
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)

        harvested_urls: set[str] = set()
        for result in results:
            if isinstance(result, Exception):
                self.logger.warning("Common Crawl task failed: %s", self._format_exception(result))
                continue
            harvested_urls.update(result)

        filtered = sorted(
            url
            for url in harvested_urls
            if (host := self._extract_host(url)) and host in alive_hosts
        )
        self.logger.info(
            "Filtered %s archived URLs from %s raw Common Crawl matches across %s scopes",
            len(filtered),
            len(harvested_urls),
            len(scopes),
        )
        harvested = filtered
        self.logger.info("Harvested %s archived URLs", len(harvested))
        return harvested

    async def _get_latest_indexes(self, session: aiohttp.ClientSession) -> list[str]:
        try:
            payload = await self._request_json(
                session=session,
                url=self.COLLINDEX_URL,
                context="Common Crawl index catalog",
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, json.JSONDecodeError) as exc:
            self.logger.warning("Failed to fetch Common Crawl indexes: %s", self._format_exception(exc))
            return []

        indexes = [item["id"] for item in payload if isinstance(item, dict) and item.get("id")]
        latest = sorted(indexes, key=self._index_sort_key, reverse=True)[:3]
        self.logger.info("Using Common Crawl indexes: %s", ", ".join(latest) or "none")
        return latest

    async def _query_scope_index(
        self,
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
        scope: str,
        index: str,
    ) -> set[str]:
        endpoint = f"https://index.commoncrawl.org/{index}-index"
        params = {"url": scope, "output": "json"}

        async with semaphore:
            try:
                payload = await self._request_text(
                    session=session,
                    url=endpoint,
                    params=params,
                    context=f"Common Crawl query for {scope} on {index}",
                )
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                self.logger.debug(
                    "Common Crawl query failed for %s on %s: %s",
                    scope,
                    index,
                    self._format_exception(exc),
                )
                return set()

        urls: set[str] = set()
        for line in payload.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue

            url = record.get("url")
            if isinstance(url, str) and url:
                urls.add(url)

        return urls

    async def _request_json(
        self,
        session: aiohttp.ClientSession,
        url: str,
        context: str,
        params: dict[str, str] | None = None,
    ) -> Any:
        payload = await self._request_text(session=session, url=url, params=params, context=context)
        return json.loads(payload)

    async def _request_text(
        self,
        session: aiohttp.ClientSession,
        url: str,
        context: str,
        params: dict[str, str] | None = None,
    ) -> str:
        last_error: Exception | None = None

        for attempt in range(1, self.MAX_RETRIES + 1):
            try:
                async with session.get(url, params=params) as response:
                    if response.status == 404:
                        return ""
                    response.raise_for_status()
                    return await response.text()
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                last_error = exc
                if attempt == self.MAX_RETRIES:
                    break

                delay = self.RETRY_BACKOFF_SECONDS * attempt
                self.logger.debug(
                    "%s failed on attempt %s/%s: %s. Retrying in %.1fs",
                    context,
                    attempt,
                    self.MAX_RETRIES,
                    self._format_exception(exc),
                    delay,
                )
                await asyncio.sleep(delay)

        assert last_error is not None
        raise last_error

    @staticmethod
    def _format_exception(exc: BaseException) -> str:
        name = exc.__class__.__name__
        message = str(exc).strip()
        return f"{name}: {message}" if message else name

    @staticmethod
    def _build_scope_patterns(domain: str) -> list[str]:
        normalized = domain.strip().lower().rstrip(".")
        return [f"{normalized}/*", f"*.{normalized}/*"]

    @staticmethod
    def _extract_host(endpoint: str) -> str | None:
        parsed = urlparse(endpoint)
        if not parsed.hostname:
            return None
        return parsed.hostname.strip().lower().rstrip(".")

    @staticmethod
    def _index_sort_key(index_id: str) -> tuple[int, int]:
        try:
            _, _, year, crawl = index_id.split("-")
            return int(year), int(crawl)
        except ValueError:
            return 0, 0
