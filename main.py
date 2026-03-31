from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from rich.console import Console

from bbtrecon.core.orchestrator import ReconConfig, ReconOrchestrator
from bbtrecon.utils.logger import setup_logging


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="BBTrecon",
        description="A modular reconnaissance framework for pentesting, bug bounty, and HTB targets.",
    )
    parser.add_argument("-d", "--domain", required=True, help="Target domain to enumerate.")
    parser.add_argument("--enum", action="store_true", help="Run subdomain enumeration phase.")
    parser.add_argument("--resolve", action="store_true", help="Run HTTP resolution phase.")
    parser.add_argument("--crawl", action="store_true", help="Run Common Crawl harvesting phase.")
    parser.add_argument("--full", action="store_true", help="Run all phases.")
    parser.add_argument(
        "--no-external",
        action="store_true",
        help="Disable optional external enumeration tools such as subfinder and amass.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=50,
        help="Maximum concurrent network tasks.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="HTTP timeout in seconds.",
    )
    parser.add_argument(
        "--output-root",
        default="output",
        help="Base directory for recon results.",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser


def resolve_phase_selection(args: argparse.Namespace) -> tuple[bool, bool, bool]:
    selected = (args.enum, args.resolve, args.crawl)
    if args.full or not any(selected):
        return True, True, True
    return selected


async def run() -> int:
    parser = build_parser()
    args = parser.parse_args()

    run_enum, run_resolve, run_crawl = resolve_phase_selection(args)
    console = Console()
    output_root = Path(args.output_root)
    target_output_dir = output_root / args.domain
    logger = setup_logging(verbose=args.verbose, log_file=target_output_dir / "bbtrecon.log")

    config = ReconConfig(
        domain=args.domain,
        output_dir=target_output_dir,
        run_enum=run_enum,
        run_resolve=run_resolve,
        run_crawl=run_crawl,
        use_external_tools=not args.no_external,
        concurrency=max(1, args.concurrency),
        timeout=max(1.0, args.timeout),
    )

    orchestrator = ReconOrchestrator(config=config, console=console, logger=logger)

    try:
        await orchestrator.run()
    except FileNotFoundError as exc:
        logger.error(str(exc))
        return 1
    except Exception:
        logger.exception("Recon run failed")
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run()))
