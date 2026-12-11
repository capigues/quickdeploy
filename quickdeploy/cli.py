"""Command-line entrypoint for quickdeploy (Railway + Cloudflare)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .core import (
    check_status,
    deploy_stack,
    destroy_stack,
    get_railway_client,
    list_projects,
    run_doctor,
    scaffold_project,
    sync_env_only,
)
from .validator import validate_manifest


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quickdeploy",
        description="Programmatic, codebase-agnostic deployment CLI for Railway + Cloudflare.",
    )
    parser.add_argument("--version", action="version", version=f"quickdeploy {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # init
    p_init = sub.add_parser("init", help="Scaffold ship.json and .env.prod.example into a repo.")
    p_init.add_argument("template", choices=["monolith", "microservices"])
    p_init.add_argument("--dir", required=True, help="Target project directory")
    p_init.add_argument("--name", required=True, help="Project name (lowercase alphanumeric/hyphens)")
    p_init.add_argument("--domain", default="demos.yourdomain.com", help="Base domain for subdomains")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing ship.json/.env.prod.example")

    # doctor
    p_doc = sub.add_parser("doctor", help="Run read-only live preflight checks (Railway, Cloudflare, GitHub App).")
    p_doc.add_argument("--config", default=None, help="Optional path to ship.json to also verify repo & domain readiness")

    # validate
    p_val = sub.add_parser("validate", help="Validate ship.json manifest.")
    p_val.add_argument("--config", default="ship.json", help="Path to ship.json")

    # projects
    sub.add_parser("projects", help="List all Railway projects in your workspace.")

    # deploy
    p_dep = sub.add_parser("deploy", help="Create/update Railway project & services, sync DNS, and deploy.")
    p_dep.add_argument("--config", default="ship.json", help="Path to ship.json")
    p_dep.add_argument("--env-file", default=None, help="Optional .env file with secrets to sync")
    p_dep.add_argument("--dry-run", action="store_true", help="Show API calls without mutating")
    p_dep.add_argument("--wait", action="store_true", help="Continuously poll deployment, TLS cert, and HTTPS health until live")
    p_dep.add_argument("--wait-timeout", type=int, default=600, help="Max wait seconds (0 = unlimited, default 600)")
    p_dep.add_argument("--redeploy-all", action="store_true", help="Also redeploy existing image services (e.g. postgres)")

    # env-sync
    p_env = sub.add_parser("env-sync", help="Sync environment variables to Railway service(s).")
    p_env.add_argument("--config", default="ship.json", help="Path to ship.json")
    p_env.add_argument("--env-file", required=True, help="Path to .env file")
    p_env.add_argument("--service", default=None, help="Optional single service name (defaults to all)")
    p_env.add_argument("--dry-run", action="store_true", help="Show API calls without mutating")

    # status
    p_st = sub.add_parser("status", help="Inspect current Railway project & deployment status.")
    p_st.add_argument("--config", default="ship.json", help="Path to ship.json")

    # destroy
    p_des = sub.add_parser("destroy", help="Delete a Railway project (and optionally Cloudflare CNAMEs).")
    p_des.add_argument("--config", default=None, help="Path to ship.json")
    p_des.add_argument("--project-id", default=None, help="Delete a specific Railway project by ID")
    p_des.add_argument("--confirm", action="store_true", help="Required safety flag to execute deletion")
    p_des.add_argument("--delete-dns", action="store_true", help="Also delete Cloudflare CNAME records")
    p_des.add_argument("--dry-run", action="store_true", help="Show API calls without mutating")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "init":
            target_dir = Path(args.dir).resolve()
            files = scaffold_project(
                args.template,
                target_dir,
                args.name,
                args.domain,
                force=args.force,
            )
            print(json.dumps({"scaffolded": [str(f) for f in files]}, indent=2))
            bin_path = Path(__file__).resolve().parent.parent / "bin" / "quickdeploy"
            ship_path = target_dir / "ship.json"
            env_path = target_dir / ".env.prod"
            print(
                f"\nNext steps:\n"
                f"  1. Edit {ship_path} (set your GitHub owner/repo and healthcheckPath)\n"
                f"  2. Copy {target_dir / '.env.prod.example'} -> {env_path} and fill in secrets\n"
                f"  3. Validate:\n"
                f"     python3 {bin_path} validate --config {ship_path}\n"
                f"  4. Dry-run deploy:\n"
                f"     python3 {bin_path} deploy --config {ship_path} --dry-run"
            )
            return 0

        if args.command == "doctor":
            cfg = Path(args.config).resolve() if args.config else None
            res = run_doctor(config_path=cfg)
            print(json.dumps(res, indent=2))
            return 0 if res["ok"] else 1

        if args.command == "validate":
            cfg_path = Path(args.config).resolve()
            errors = validate_manifest(cfg_path)
            if errors:
                print("Validation FAILED:", file=sys.stderr)
                for err in errors:
                    print(f"  - {err}", file=sys.stderr)
                return 1
            print(f"Validation OK: {cfg_path}")
            bin_path = Path(__file__).resolve().parent.parent / "bin" / "quickdeploy"
            print(
                f"\nNext step (dry-run):\n"
                f"  python3 {bin_path} deploy --config {cfg_path} --dry-run"
            )
            return 0

        if args.command == "projects":
            client = get_railway_client(dry_run=False)
            projs = list_projects(client)
            summary = [
                {
                    "id": p["id"],
                    "name": p["name"],
                    "services": [e["node"]["name"] for e in (p.get("services") or {}).get("edges", [])],
                }
                for p in projs
            ]
            print(json.dumps({"projects": summary}, indent=2))
            return 0

        if args.command == "deploy":
            cfg_path = Path(args.config).resolve()
            env_path = Path(args.env_file).resolve() if args.env_file else None
            res = deploy_stack(
                config_path=cfg_path,
                env_file=env_path,
                dry_run=args.dry_run,
                wait=args.wait,
                wait_timeout=args.wait_timeout,
                redeploy_all=args.redeploy_all,
            )
            print(json.dumps(res, indent=2))
            if args.dry_run:
                bin_path = Path(__file__).resolve().parent.parent / "bin" / "quickdeploy"
                env_flag = f" --env-file {env_path}" if env_path else f" --env-file {cfg_path.parent / '.env.prod'}"
                print(
                    f"\nNext step (live deploy):\n"
                    f"  source ~/.quickdeploy.env\n"
                    f"  python3 {bin_path} deploy --config {cfg_path}{env_flag} --wait"
                )
            return 0 if res.get("healthy", True) else 2

        if args.command == "env-sync":
            res = sync_env_only(
                config_path=Path(args.config).resolve(),
                env_file=Path(args.env_file).resolve(),
                service_name=args.service,
                dry_run=args.dry_run,
            )
            print(json.dumps(res, indent=2))
            return 0

        if args.command == "status":
            res = check_status(Path(args.config).resolve())
            print(json.dumps(res, indent=2))
            return 0

        if args.command == "destroy":
            if not args.confirm and not args.dry_run:
                print("Error: destroy requires --confirm (or --dry-run).", file=sys.stderr)
                return 1
            if not args.config and not args.project_id:
                print("Error: destroy requires --config or --project-id.", file=sys.stderr)
                return 1
            res = destroy_stack(
                config_path=Path(args.config).resolve() if args.config else None,
                delete_dns=args.delete_dns,
                dry_run=args.dry_run,
                project_id_override=args.project_id,
            )
            print(json.dumps(res, indent=2))
            return 0

    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
