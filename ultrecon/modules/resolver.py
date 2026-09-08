from __future__ import annotations

import asyncio
import logging

import aiohttp


class HTTPResolver:
    def __init__(self, logger: logging.Logger, concurrency: int, timeout: float) -> None:
        self.logger = logger
        self.concurrency = concurrency
        self.timeout = timeout

    async def resolve(self, subdomains: list[str]) -> list[str]:
        semaphore = asyncio.Semaphore(self.concurrency)
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        connector = aiohttp.TCPConnector(limit=0, ssl=False)

        async with aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            headers={"User-Agent": "ULTrecon/0.1"},
        ) as session:
            tasks = [self._probe_host(session, semaphore, host) for host in subdomains]
            results = await asyncio.gather(*tasks, return_exceptions=True)

        endpoints: set[str] = set()
        for result in results:
            if isinstance(result, Exception):
                self.logger.warning("Resolver task failed: %s", result)
                continue
            endpoints.update(result)

        resolved = sorted(endpoints)
        self.logger.info("Resolved %s alive endpoints", len(resolved))
        return resolved

    async def _probe_host(
        self,
        session: aiohttp.ClientSession,
        semaphore: asyncio.Semaphore,
        host: str,
    ) -> set[str]:
        alive: set[str] = set()

        async with semaphore:
            for scheme in ("https", "http"):
                url = f"{scheme}://{host}"
                if await self._is_alive(session, url):
                    alive.add(url)

        return alive

    async def _is_alive(self, session: aiohttp.ClientSession, url: str) -> bool:
        try:
            async with session.get(url, allow_redirects=True, ssl=False) as response:
                await response.read()
                self.logger.debug("Resolved %s with status %s", url, response.status)
                return True
        except asyncio.TimeoutError:
            self.logger.debug("Timeout while probing %s", url)
            return False
        except aiohttp.ClientError as exc:
            self.logger.debug("Probe failed for %s: %s", url, exc)
            return False
