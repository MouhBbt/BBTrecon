from __future__ import annotations

import asyncio
import json
import logging
import shutil
from typing import Any
from urllib.parse import urlparse

import aiohttp


class SubdomainEnumerator:
    CRTSH_URL = "https://crt.sh/"
    WAYBACK_URL = "https://web.archive.org/cdx/search/cdx"
    EXTERNAL_TOOLS = ("subfinder", "amass")

    def __init__(self, logger: logging.Logger, timeout: float, use_external_tools: bool = True) -> None:
        self.logger = logger
        self.timeout = timeout
        self.use_external_tools = use_external_tools

    async def enumerate(self, domain: str) -> list[str]:
        timeout = aiohttp.ClientTimeout(total=self.timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            tasks = [
                self._query_crtsh(session=session, domain=domain),
                self._query_wayback(session=session, domain=domain),
            ]
            sources = await asyncio.gather(*tasks, return_exceptions=True)

        results: set[str] = set()
        for source in sources:
            if isinstance(source, Exception):
                self.logger.warning("Enumeration source failed: %s", source)
                continue
            results.update(source)

        if self.use_external_tools:
            external_results = await self._run_external_tools(domain)
            results.update(external_results)

        normalized_domain = domain.lower().strip().rstrip(".")
        filtered = sorted(
            item for item in results if item == normalized_domain or item.endswith(f".{normalized_domain}")
        )
        self.logger.info("Collected %s unique subdomains", len(filtered))
        return filtered

    async def _query_crtsh(self, session: aiohttp.ClientSession, domain: str) -> set[str]:
        params = {"q": f"%.{domain}", "output": "json"}
        try:
            async with session.get(self.CRTSH_URL, params=params, ssl=False) as response:
                response.raise_for_status()
                payload = await response.text()
        except aiohttp.ClientError as exc:
            self.logger.warning("crt.sh lookup failed: %s", exc)
            return set()

        try:
            entries: list[dict[str, Any]] = json.loads(payload)
        except json.JSONDecodeError as exc:
            self.logger.warning("Unable to decode crt.sh response: %s", exc)
            return set()

        results: set[str] = set()
        for entry in entries:
            name_value = entry.get("name_value", "")
            for candidate in str(name_value).splitlines():
                normalized = candidate.strip().lower().lstrip("*.").rstrip(".")
                if normalized:
                    results.add(normalized)
        return results

    async def _query_wayback(self, session: aiohttp.ClientSession, domain: str) -> set[str]:
        params = {
            "url": f"*.{domain}/*",
            "output": "json",
            "fl": "original",
            "collapse": "urlkey",
        }
        try:
            async with session.get(self.WAYBACK_URL, params=params, ssl=False) as response:
                response.raise_for_status()
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, json.JSONDecodeError) as exc:
            self.logger.warning("Wayback lookup failed: %s", exc)
            return set()

        results: set[str] = set()
        rows = payload[1:] if payload and isinstance(payload[0], list) else payload
        for row in rows:
            if isinstance(row, list) and row:
                value = row[0]
            else:
                value = row
            hostname = self._extract_hostname(str(value))
            if hostname:
                results.add(hostname)
        return results

    async def _run_external_tools(self, domain: str) -> set[str]:
        tasks = []
        for tool in self.EXTERNAL_TOOLS:
            if shutil.which(tool):
                tasks.append(self._run_external_tool(tool=tool, domain=domain))
            else:
                self.logger.debug("Skipping missing tool: %s", tool)

        if not tasks:
            return set()

        results = await asyncio.gather(*tasks, return_exceptions=True)
        aggregated: set[str] = set()
        for result in results:
            if isinstance(result, Exception):
                self.logger.warning("External tool execution failed: %s", result)
                continue
            aggregated.update(result)
        return aggregated

    async def _run_external_tool(self, tool: str, domain: str) -> set[str]:
        command = [tool, "-d", domain]
        if tool == "amass":
            command = [tool, "enum", "-passive", "-d", domain]

        self.logger.info("Running external tool: %s", " ".join(command))
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()

        if process.returncode != 0:
            error = stderr.decode("utf-8", errors="ignore").strip()
            self.logger.warning("%s exited with %s: %s", tool, process.returncode, error)
            return set()

        results = {
            line.strip().lower()
            for line in stdout.decode("utf-8", errors="ignore").splitlines()
            if line.strip()
        }
        self.logger.info("%s returned %s candidates", tool, len(results))
        return results

    @staticmethod
    def _extract_hostname(value: str) -> str | None:
        parsed = urlparse(value if "://" in value else f"https://{value}")
        hostname = parsed.hostname
        if not hostname:
            return None
        return hostname.strip().lower().rstrip(".")
