from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rich.console import Console
from rich.table import Table

from ultrecon import __version__
from ultrecon.modules.commoncrawl import CommonCrawlHarvester
from ultrecon.modules.resolver import HTTPResolver
from ultrecon.modules.subdomain import SubdomainEnumerator


@dataclass(slots=True)
class ReconConfig:
    domain: str
    output_dir: Path
    run_enum: bool
    run_resolve: bool
    run_crawl: bool
    use_external_tools: bool = True
    concurrency: int = 50
    timeout: float = 10.0


class ReconOrchestrator:
    def __init__(self, config: ReconConfig, console: Console, logger: logging.Logger) -> None:
        self.config = config
        self.console = console
        self.logger = logger
        self.output_dir = config.output_dir

        self.subdomains_file = self.output_dir / "subdomains.txt"
        self.alive_file = self.output_dir / "alive.txt"
        self.urls_file = self.output_dir / "urls.txt"
        self.report_file = self.output_dir / "report.json"

    async def run(self) -> dict[str, Any]:
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self.console.print(f"[bold cyan]ULTrecon[/bold cyan] scanning [bold]{self.config.domain}[/bold]")

        subdomains: list[str] = []
        alive_endpoints: list[str] = []
        archived_urls: list[str] = []

        if self.config.run_enum:
            self.console.print("[cyan][1/3][/cyan] Enumerating subdomains")
            enumerator = SubdomainEnumerator(
                logger=self.logger,
                timeout=self.config.timeout,
                use_external_tools=self.config.use_external_tools,
            )
            subdomains = await enumerator.enumerate(self.config.domain)
            self._write_lines(self.subdomains_file, subdomains)
            self.logger.info("Saved %s subdomains to %s", len(subdomains), self.subdomains_file)
        elif self.config.run_resolve or self.config.run_crawl:
            subdomains = self._read_lines_or_raise(
                self.subdomains_file,
                "Subdomain enumeration data is required. Run with --enum or --full first.",
            )

        if self.config.run_resolve:
            self.console.print("[cyan][2/3][/cyan] Resolving HTTP endpoints")
            resolver = HTTPResolver(
                logger=self.logger,
                concurrency=self.config.concurrency,
                timeout=self.config.timeout,
            )
            alive_endpoints = await resolver.resolve(subdomains)
            self._write_lines(self.alive_file, alive_endpoints)
            self.logger.info("Saved %s alive endpoints to %s", len(alive_endpoints), self.alive_file)
        elif self.config.run_crawl:
            alive_endpoints = self._read_lines_or_raise(
                self.alive_file,
                "Alive endpoint data is required. Run with --resolve or --full first.",
            )

        if self.config.run_crawl:
            self.console.print("[cyan][3/3][/cyan] Harvesting Common Crawl URLs")
            harvester = CommonCrawlHarvester(
                logger=self.logger,
                concurrency=self.config.concurrency,
                timeout=self.config.timeout,
            )
            archived_urls = await harvester.harvest(self.config.domain, alive_endpoints)
            self._write_lines(self.urls_file, archived_urls)
            self.logger.info("Saved %s archived URLs to %s", len(archived_urls), self.urls_file)

        report = self._build_report(
            subdomains=subdomains,
            alive_endpoints=alive_endpoints,
            archived_urls=archived_urls,
        )
        self._write_report(report)
        self._render_summary(report)
        return report

    def _build_report(
        self,
        subdomains: list[str],
        alive_endpoints: list[str],
        archived_urls: list[str],
    ) -> dict[str, Any]:
        return {
            "tool": "ULTrecon",
            "version": __version__,
            "domain": self.config.domain,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "configuration": {
                "run_enum": self.config.run_enum,
                "run_resolve": self.config.run_resolve,
                "run_crawl": self.config.run_crawl,
                "use_external_tools": self.config.use_external_tools,
                "concurrency": self.config.concurrency,
                "timeout": self.config.timeout,
                "output_dir": str(self.output_dir),
            },
            "results": {
                "subdomains": {
                    "count": len(subdomains),
                    "file": str(self.subdomains_file),
                },
                "alive_endpoints": {
                    "count": len(alive_endpoints),
                    "file": str(self.alive_file),
                },
                "archived_urls": {
                    "count": len(archived_urls),
                    "file": str(self.urls_file),
                },
            },
        }

    def _render_summary(self, report: dict[str, Any]) -> None:
        table = Table(title="Recon Summary")
        table.add_column("Artifact")
        table.add_column("Count", justify="right")
        table.add_column("Path")
        results = report["results"]

        table.add_row("Subdomains", str(results["subdomains"]["count"]), str(self.subdomains_file))
        table.add_row("Alive", str(results["alive_endpoints"]["count"]), str(self.alive_file))
        table.add_row("URLs", str(results["archived_urls"]["count"]), str(self.urls_file))
        self.console.print(table)
        self.console.print(f"[green]Report saved to[/green] {self.report_file}")

    def _write_lines(self, path: Path, items: list[str]) -> None:
        path.write_text("\n".join(items) + ("\n" if items else ""), encoding="utf-8")

    def _read_lines_or_raise(self, path: Path, message: str) -> list[str]:
        if not path.exists():
            raise FileNotFoundError(message)
        return [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def _write_report(self, report: dict[str, Any]) -> None:
        self.report_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
