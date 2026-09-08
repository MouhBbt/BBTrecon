from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from rich.console import Console

from ultrecon import __version__
from ultrecon.core.orchestrator import ReconConfig, ReconOrchestrator
from ultrecon.utils.logger import setup_logging


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ultrecon",
        description="ULTrecon - a modular async reconnaissance framework for pentesting, bug bounty, and HTB targets.",
    )
    parser.add_argument(
        "domain",
        nargs="?",
        help="Target domain to enumerate (positional, e.g. `ultrecon example.com`).",
    )
    parser.add_argument(
        "-d",
        "--domain",
        dest="domain_opt",
        metavar="DOMAIN",
        help="Target domain (alternative to the positional form).",
    )
    parser.add_argument("--enum", action="store_true", help="Run subdomain enumeration phase.")
    parser.add_argument("--resolve", action="store_true", help="Run HTTP resolution phase.")
    parser.add_argument("--crawl", action="store_true", help="Run Common Crawl harvesting phase.")
    parser.add_argument("--full", action="store_true", help="Run all phases (default when no phase is chosen).")
    parser.add_argument(
        "--no-external",
        action="store_true",
        help="Disable optional external enumeration tools such as subfinder and amass.",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=50,
        help="Maximum concurrent network tasks (resolution and Common Crawl phases). Default: 50.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="HTTP timeout in seconds. Default: 10.",
    )
    parser.add_argument(
        "--output-root",
        default="output",
        help="Base directory for recon results. Default: output.",
    )
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    parser.add_argument(
        "--version",
        action="version",
        version=f"ULTrecon {__version__}",
    )
    return parser


def resolve_domain(parser: argparse.ArgumentParser, args: argparse.Namespace) -> str:
    domain = args.domain or args.domain_opt
    if not domain:
        parser.error("a target domain is required (pass it positionally or with -d/--domain)")
    if args.domain and args.domain_opt and args.domain != args.domain_opt:
        parser.error("conflicting domains given positionally and via -d/--domain; pass only one")
    return domain.strip()


def resolve_phase_selection(args: argparse.Namespace) -> tuple[bool, bool, bool]:
    selected = (args.enum, args.resolve, args.crawl)
    if args.full or not any(selected):
        return True, True, True
    return selected


async def run(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    domain = resolve_domain(parser, args)
    run_enum, run_resolve, run_crawl = resolve_phase_selection(args)
    console = Console()
    output_root = Path(args.output_root)
    target_output_dir = output_root / domain
    logger = setup_logging(verbose=args.verbose, log_file=target_output_dir / "ultrecon.log")

    config = ReconConfig(
        domain=domain,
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
    except KeyboardInterrupt:
        logger.warning("Interrupted by user")
        return 130
    except Exception:
        logger.exception("Recon run failed")
        return 1

    return 0


def main(argv: list[str] | None = None) -> None:
    """Console-script entry point (`ultrecon`)."""
    try:
        raise SystemExit(asyncio.run(run(argv)))
    except KeyboardInterrupt:
        raise SystemExit(130)


if __name__ == "__main__":
    main()
