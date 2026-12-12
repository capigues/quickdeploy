"""Core Railway GraphQL v2 + Cloudflare DNS deployment, env-sync, status, and teardown operations."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Optional

from .clients import CloudflareClient, RailwayClient
from .validator import load_manifest, validate_manifest

REPO_ROOT = Path(__file__).resolve().parent.parent

Q_ME_WORKSPACES = """
query MeWorkspaces {
  me {
    id
    email
    workspaces {
      id
      name
    }
  }
}
"""

Q_GITHUB_REPOS = """
query GithubRepos {
  githubRepos {
    fullName
  }
}
"""

Q_PROJECTS = """
query Projects($workspaceId: String!) {
  projects(workspaceId: $workspaceId) {
    edges {
      node {
        id
        name
        environments {
          edges {
            node {
              id
              name
            }
          }
        }
        services {
          edges {
            node {
              id
              name
            }
          }
        }
      }
    }
  }
}
"""

M_PROJECT_CREATE = """
mutation ProjectCreate($input: ProjectCreateInput!) {
  projectCreate(input: $input) {
    id
    name
    environments {
      edges {
        node {
          id
          name
        }
      }
    }
  }
}
"""

M_PROJECT_DELETE = """
mutation ProjectDelete($id: String!) {
  projectDelete(id: $id)
}
"""

M_SERVICE_CREATE = """
mutation ServiceCreate($input: ServiceCreateInput!) {
  serviceCreate(input: $input) {
    id
    name
  }
}
"""

M_SERVICE_INSTANCE_UPDATE = """
mutation ServiceInstanceUpdate($serviceId: String!, $environmentId: String!, $input: ServiceInstanceUpdateInput!) {
  serviceInstanceUpdate(serviceId: $serviceId, environmentId: $environmentId, input: $input)
}
"""

M_VARIABLE_COLLECTION_UPSERT = """
mutation VariableCollectionUpsert($input: VariableCollectionUpsertInput!) {
  variableCollectionUpsert(input: $input)
}
"""

Q_DOMAINS = """
query Domains($projectId: String!, $environmentId: String!, $serviceId: String!) {
  domains(projectId: $projectId, environmentId: $environmentId, serviceId: $serviceId) {
    customDomains {
      id
      domain
      status {
        certificateStatus
        verificationToken
        dnsRecords {
          hostlabel
          requiredValue
          status
        }
      }
    }
    serviceDomains {
      id
      domain
    }
  }
}
"""

M_CUSTOM_DOMAIN_CREATE = """
mutation CustomDomainCreate($input: CustomDomainCreateInput!) {
  customDomainCreate(input: $input) {
    id
    domain
    status {
      certificateStatus
      verificationToken
      dnsRecords {
        hostlabel
        requiredValue
        status
      }
    }
  }
}
"""

M_VOLUME_CREATE = """
mutation VolumeCreate($input: VolumeCreateInput!) {
  volumeCreate(input: $input) {
    id
    name
  }
}
"""

Q_PROJECT_VOLUMES = """
query ProjectVolumes($id: String!) {
  project(id: $id) {
    volumes {
      edges {
        node {
          id
          name
          volumeInstances {
            edges {
              node {
                serviceId
                environmentId
                mountPath
              }
            }
          }
        }
      }
    }
  }
}
"""

M_SERVICE_INSTANCE_DEPLOY = """
mutation ServiceInstanceDeploy($serviceId: String!, $environmentId: String!, $latestCommit: Boolean) {
  serviceInstanceDeploy(serviceId: $serviceId, environmentId: $environmentId, latestCommit: $latestCommit)
}
"""

Q_DEPLOYMENTS = """
query Deployments($input: DeploymentListInput!) {
  deployments(input: $input, first: 1) {
    edges {
      node {
        id
        status
        createdAt
      }
    }
  }
}
"""


def get_railway_client(dry_run: bool = False) -> RailwayClient:
    token = os.environ.get("RAILWAY_API_TOKEN", "").strip()
    endpoint = os.environ.get("RAILWAY_API_URL", "https://backboard.railway.com/graphql/v2").strip()
    if not dry_run and not token:
        raise ValueError("RAILWAY_API_TOKEN environment variable is required.")
    return RailwayClient(api_token=token or "dry-run-token", endpoint=endpoint, dry_run=dry_run)


def get_cloudflare_client(dry_run: bool = False) -> Optional[CloudflareClient]:
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    zone_id = os.environ.get("CLOUDFLARE_ZONE_ID", "").strip()
    cf_base = os.environ.get("CLOUDFLARE_API_BASE_URL", "https://api.cloudflare.com/client/v4").strip()
    if not (token and zone_id):
        return None
    return CloudflareClient(token, zone_id, base_url=cf_base, dry_run=dry_run)


def parse_env_file(env_file: Optional[Path]) -> dict[str, str]:
    """Parse KEY=VALUE pairs from a .env file."""
    result: dict[str, str] = {}
    if not env_file:
        return result
    if not env_file.exists():
        raise FileNotFoundError(f"Env file not found: {env_file}")
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            result[key] = val
    return result


def _edges_nodes(container: Optional[dict[str, Any]]) -> list[dict[str, Any]]:
    if not container:
        return []
    return [edge["node"] for edge in container.get("edges", []) if edge and edge.get("node")]


def list_projects(client: RailwayClient, workspace_id: Optional[str] = None) -> list[dict[str, Any]]:
    if client.dry_run:
        return []
    ws_id = workspace_id or resolve_workspace_id(client)
    data = client.gql(Q_PROJECTS, {"workspaceId": ws_id}, mutating=False)
    return _edges_nodes(data.get("projects"))


def find_project(
    client: RailwayClient,
    project_name: str,
    env_name: str,
    workspace_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    if client.dry_run:
        return None
    matches = [p for p in list_projects(client, workspace_id=workspace_id) if p.get("name") == project_name]
    if not matches:
        return None

    # Prefer the matching project that already has services (handles leftover empty duplicates)
    matches.sort(key=lambda p: len(_edges_nodes(p.get("services"))), reverse=True)
    if len(matches) > 1:
        extra_ids = [p["id"] for p in matches[1:]]
        print(
            f"Warning: {len(matches)} Railway projects named '{project_name}' exist. "
            f"Using {matches[0]['id']}; delete extras with: "
            + " ; ".join(f"quickdeploy destroy --project-id {pid} --confirm" for pid in extra_ids)
        )

    proj = matches[0]
    envs = _edges_nodes(proj.get("environments"))
    env_id = next((e["id"] for e in envs if e.get("name") == env_name), None)
    if not env_id and envs:
        env_id = envs[0]["id"]
    services = {s["name"]: s["id"] for s in _edges_nodes(proj.get("services"))}
    return {
        "projectId": proj["id"],
        "environmentId": env_id,
        "services": services,
    }


def resolve_workspace_id(client: RailwayClient) -> Optional[str]:
    env_ws = os.environ.get("RAILWAY_WORKSPACE_ID", "").strip()
    if env_ws:
        return env_ws
    if client.dry_run:
        return "dry-run-workspace-id"

    data = client.gql(Q_ME_WORKSPACES, mutating=False)
    workspaces = (data.get("me") or {}).get("workspaces") or []
    if not workspaces:
        raise ValueError(
            "No Railway workspaces found for this token. Set RAILWAY_WORKSPACE_ID explicitly."
        )
    chosen = workspaces[0]
    if len(workspaces) > 1:
        names = ", ".join(f"{w['name']} ({w['id']})" for w in workspaces)
        print(
            f"Multiple Railway workspaces found ({names}); defaulting to '{chosen['name']}'. "
            "Set RAILWAY_WORKSPACE_ID to pick a different one."
        )
    else:
        print(f"Using Railway workspace '{chosen['name']}' ({chosen['id']})")
    return chosen["id"]


def find_or_create_project(
    client: RailwayClient,
    project_name: str,
    env_name: str,
    description: str,
) -> dict[str, Any]:
    workspace_id = resolve_workspace_id(client)
    found = find_project(client, project_name, env_name, workspace_id=workspace_id)
    if found:
        print(f"Found existing Railway project '{project_name}' ({found['projectId']})")
        return found

    print(f"Creating Railway project '{project_name}'...")
    create_input: dict[str, Any] = {"name": project_name, "description": description}
    if workspace_id:
        create_input["workspaceId"] = workspace_id
    data = client.gql(
        M_PROJECT_CREATE,
        {"input": create_input},
        mutating=True,
    )
    if client.dry_run:
        return {"projectId": "dry-run-project-id", "environmentId": "dry-run-env-id", "services": {}}

    proj = data["projectCreate"]
    envs = _edges_nodes(proj.get("environments"))
    env_id = next((e["id"] for e in envs if e.get("name") == env_name), envs[0]["id"] if envs else "")
    return {"projectId": proj["id"], "environmentId": env_id, "services": {}}


def detect_local_git_branch(repo_dir: Path) -> Optional[str]:
    """Return the current local git branch name, or None if not a git repo."""
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "symbolic-ref", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return None


def check_git_remote_branch(repo_dir: Path, branch: str) -> tuple[bool, str, Optional[str]]:
    """
    Check if repo_dir has commits and whether `branch` exists on `origin`.
    Returns (ok, detail, fix).
    """
    try:
        inside = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if inside.returncode != 0:
            return (
                False,
                f"{repo_dir} is not a git repository.",
                f"Run: git -C {repo_dir} init && git -C {repo_dir} add . && git -C {repo_dir} commit -m 'Initial commit'",
            )

        has_commit = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if has_commit.returncode != 0:
            return (
                False,
                "Local git repository has no commits yet.",
                f"Run: git -C {repo_dir} add . && git -C {repo_dir} commit -m 'Initial commit' && git -C {repo_dir} push -u origin {branch}",
            )

        remote_heads = subprocess.run(
            ["git", "-C", str(repo_dir), "ls-remote", "--heads", "origin"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if remote_heads.returncode != 0:
            return (
                False,
                "Could not query git remote 'origin'.",
                f"Ensure remote 'origin' is configured and push: git -C {repo_dir} push -u origin {branch}",
            )

        remote_branches = [
            line.split("refs/heads/", 1)[1].strip()
            for line in remote_heads.stdout.splitlines()
            if "refs/heads/" in line
        ]
        if not remote_branches:
            local_branch = detect_local_git_branch(repo_dir) or branch
            return (
                False,
                "GitHub remote 'origin' is empty (no branches pushed yet).",
                f"Run: git -C {repo_dir} push -u origin {local_branch}",
            )
        if branch and branch not in remote_branches:
            return (
                False,
                f"Branch '{branch}' not found on remote 'origin' (available: {', '.join(remote_branches)}).",
                f"Update \"branch\": \"{remote_branches[0]}\" in ship.json, or run: git -C {repo_dir} push -u origin {branch}",
            )
        return True, f"Remote branch '{branch or remote_branches[0]}' exists on origin.", None
    except Exception as exc:
        return True, f"Skipped local git check ({exc}).", None


def ensure_service(
    client: RailwayClient,
    project_id: str,
    existing_services: dict[str, str],
    svc_cfg: dict[str, Any],
) -> str:
    name = svc_cfg["name"]
    if name in existing_services:
        print(f"Found existing Railway service '{name}' ({existing_services[name]})")
        return existing_services[name]

    source = svc_cfg["source"]
    svc_input: dict[str, Any] = {"projectId": project_id, "name": name, "source": source}
    requested_branch = svc_cfg.get("branch")
    if requested_branch:
        svc_input["branch"] = requested_branch

    print(f"Creating Railway service '{name}'...")
    try:
        data = client.gql(M_SERVICE_CREATE, {"input": svc_input}, mutating=True)
    except Exception as exc:
        # If explicit branch wasn't found (e.g. repo uses 'master' instead of 'main'),
        # retry once letting Railway use the repo's default branch.
        if requested_branch and "not found" in str(exc).lower() and "branch" in str(exc).lower():
            print(
                f"Branch '{requested_branch}' not found on remote; retrying with repository's default branch..."
            )
            fallback_input = {k: v for k, v in svc_input.items() if k != "branch"}
            try:
                data = client.gql(M_SERVICE_CREATE, {"input": fallback_input}, mutating=True)
            except Exception as exc2:
                raise RuntimeError(
                    f"{exc2} — Hint: make sure the GitHub repo has at least one commit pushed "
                    f"(e.g. `git push -u origin {requested_branch}`)."
                ) from exc2
        else:
            raise
    if client.dry_run:
        return f"dry-run-service-{name}"
    return data["serviceCreate"]["id"]


def ensure_service_volume(
    client: RailwayClient,
    project_id: str,
    environment_id: str,
    service_id: str,
    svc_cfg: dict[str, Any],
) -> Optional[str]:
    mount_path = svc_cfg.get("volumeMountPath")
    if not mount_path:
        return None

    if not client.dry_run:
        try:
            vdata = client.gql(Q_PROJECT_VOLUMES, {"id": project_id}, mutating=False)
            for vol in _edges_nodes((vdata.get("project") or {}).get("volumes")):
                for inst in _edges_nodes(vol.get("volumeInstances")):
                    if (
                        inst.get("serviceId") == service_id
                        and inst.get("environmentId") == environment_id
                        and inst.get("mountPath") == mount_path
                    ):
                        print(f"Persistent volume already mounted on '{svc_cfg['name']}' at {mount_path} ({vol['id']})")
                        return vol["id"]
        except Exception as exc:
            print(f"Warning: could not inspect existing volumes ({exc}); attempting volumeCreate...")

    print(f"Creating persistent volume for '{svc_cfg['name']}' at {mount_path}...")
    try:
        res = client.gql(
            M_VOLUME_CREATE,
            {
                "input": {
                    "projectId": project_id,
                    "environmentId": environment_id,
                    "serviceId": service_id,
                    "mountPath": mount_path,
                }
            },
            mutating=True,
        )
        if client.dry_run:
            return f"dry-run-volume-{svc_cfg['name']}"
        return (res.get("volumeCreate") or {}).get("id")
    except Exception as exc:
        print(f"Warning: volumeCreate failed for '{svc_cfg['name']}' ({exc}); continuing.")
        return None


def configure_service_instance(
    client: RailwayClient,
    service_id: str,
    environment_id: str,
    svc_cfg: dict[str, Any],
) -> None:
    inst_input: dict[str, Any] = {}
    if "rootDirectory" in svc_cfg:
        inst_input["rootDirectory"] = svc_cfg["rootDirectory"]
    if "startCommand" in svc_cfg:
        inst_input["startCommand"] = svc_cfg["startCommand"]
    if "healthcheckPath" in svc_cfg:
        inst_input["healthcheckPath"] = svc_cfg["healthcheckPath"]
    if "sleepApplication" in svc_cfg:
        inst_input["sleepApplication"] = bool(svc_cfg["sleepApplication"])
    if "numReplicas" in svc_cfg:
        inst_input["numReplicas"] = int(svc_cfg["numReplicas"])

    if not inst_input:
        return

    print(f"Updating instance settings for '{svc_cfg['name']}'...")
    client.gql(
        M_SERVICE_INSTANCE_UPDATE,
        {"serviceId": service_id, "environmentId": environment_id, "input": inst_input},
        mutating=True,
    )


def sync_service_domains(
    client: RailwayClient,
    cf_client: Optional[CloudflareClient],
    project_id: str,
    environment_id: str,
    service_id: str,
    domains: list[dict[str, Any]],
) -> list[dict[str, str]]:
    if not domains:
        return []

    existing_map: dict[str, tuple[Optional[str], Optional[str]]] = {}
    if not client.dry_run:
        data = client.gql(
            Q_DOMAINS,
            {"projectId": project_id, "environmentId": environment_id, "serviceId": service_id},
            mutating=False,
        )
        for dom in data.get("domains", {}).get("customDomains", []):
            st = dom.get("status") or {}
            recs = st.get("dnsRecords") or []
            cname_target = recs[0].get("requiredValue") if recs else None
            verify_token = st.get("verificationToken")
            existing_map[dom["domain"].lower()] = (cname_target, verify_token)

    synced: list[dict[str, str]] = []
    for dom in domains:
        host = dom["host"]
        proxied = bool(dom.get("cloudflareProxied", False))

        if host.lower() in existing_map:
            cname_target, verify_token = existing_map[host.lower()]
            print(f"Custom domain already attached in Railway: https://{host}")
        else:
            print(f"Attaching custom domain in Railway: https://{host}")
            res: dict[str, Any] = {}
            domain_err: Optional[str] = None
            for attempt in (1, 2):
                try:
                    res = client.gql(
                        M_CUSTOM_DOMAIN_CREATE,
                        {
                            "input": {
                                "projectId": project_id,
                                "environmentId": environment_id,
                                "serviceId": service_id,
                                "domain": host,
                            }
                        },
                        mutating=True,
                    )
                    domain_err = None
                    break
                except Exception as exc:
                    domain_err = str(exc)
                    if attempt == 1 and "failed to create custom domain" in domain_err.lower():
                        print(f"Transient Railway domain error for '{host}', retrying in 2s...")
                        time.sleep(2)
                        continue
                    break

            if domain_err:
                print(
                    f"Warning: could not attach custom domain '{host}' ({domain_err}). "
                    "Continuing so deployment can still progress. "
                    "Check if another project owns this domain (`quickdeploy projects`) or if your plan's custom domain limit was reached."
                )
                synced.append({"host": host, "cnameTarget": "", "dns": "skipped", "error": domain_err})
                continue

            st = (res.get("customDomainCreate") or {}).get("status") or {}
            recs = st.get("dnsRecords") or []
            cname_target = recs[0].get("requiredValue") if recs else f"{host}.up.railway.app"
            verify_token = st.get("verificationToken")

        dns_status = "skipped"
        txt_status = "skipped"
        verify_host = f"_railway-verify.{host}"
        if cf_client:
            if cname_target:
                dns_status = cf_client.upsert_cname_record(host, cname_target, proxied=proxied)
                print(f"Cloudflare CNAME {dns_status}: {host} -> {cname_target} (proxied={proxied})")
            if verify_token:
                txt_status = cf_client.upsert_txt_record(verify_host, verify_token)
                print(f"Cloudflare TXT {txt_status}: {verify_host} -> {verify_token}")
        else:
            if cname_target:
                print(
                    f"Cloudflare env vars not set. Point CNAME '{host}' -> '{cname_target}' (DNS only) in your DNS provider."
                )
            if verify_token:
                print(
                    f"Cloudflare env vars not set. Add TXT '{verify_host}' -> '{verify_token}' in your DNS provider."
                )

        synced.append({"host": host, "cnameTarget": cname_target or "", "dns": dns_status, "txt": txt_status})
    return synced


def wait_for_ready(
    client: RailwayClient,
    project_id: str,
    environment_id: str,
    deployed_services: list[dict[str, Any]],
    svc_configs: dict[str, dict[str, Any]],
    timeout_s: int = 600,
) -> bool:
    """
    Continuously poll Railway deployment status, custom domain DNS/TLS cert status,
    and HTTPS health endpoints until everything is live (or a deployment fails).
    Set timeout_s <= 0 to poll indefinitely.
    """
    if not deployed_services:
        return True

    deadline = (time.monotonic() + timeout_s) if timeout_s > 0 else None
    last_summary = ""
    print(
        f"Waiting for services, TLS certificates, and health checks"
        + (f" (timeout {timeout_s}s)..." if timeout_s > 0 else " (continuous)...")
    )

    while True:
        all_ready = True
        parts: list[str] = []

        for ds in deployed_services:
            svc_name = ds["name"]
            svc_id = ds["serviceId"]
            cfg = svc_configs.get(svc_name, {})

            # 1. Deployment status
            dep_status = get_latest_deployment_status(client, project_id, environment_id, svc_id) or "PENDING"
            if dep_status in ("FAILED", "CRASHED", "REMOVED"):
                print(f"[FAIL] Service '{svc_name}' deployment ended with status: {dep_status}")
                return False
            if dep_status not in ("SUCCESS", "SLEEPING"):
                all_ready = False

            # 2. Custom domain DNS + TLS cert status
            dom_data = client.gql(
                Q_DOMAINS,
                {"projectId": project_id, "environmentId": environment_id, "serviceId": svc_id},
                mutating=False,
            )
            custom_doms = {
                d["domain"].lower(): d.get("status") or {}
                for d in (dom_data.get("domains") or {}).get("customDomains") or []
                if d.get("domain")
            }

            hc_path = cfg.get("healthcheckPath") or "/"
            dom_parts: list[str] = []
            for dr in ds.get("domains") or []:
                if dr.get("error"):
                    continue
                host = dr["host"]
                st = custom_doms.get(host.lower(), {})
                cert_st = st.get("certificateStatus", "UNKNOWN")
                dns_recs = st.get("dnsRecords") or []
                dns_st = dns_recs[0].get("status", "UNKNOWN") if dns_recs else "UNKNOWN"

                cert_ok = cert_st in ("CERTIFICATE_STATUS_TYPE_VALID", "VALID")
                if not cert_ok:
                    all_ready = False
                    dom_parts.append(f"{host}: dns={dns_st}, cert={cert_st}")
                    continue

                # 3. Live HTTPS health check once cert is valid
                url = f"https://{host}{hc_path}"
                http_ok = False
                http_code = "err"
                try:
                    req = urllib.request.Request(url, method="GET", headers={"User-Agent": "quickdeploy"})
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        http_code = str(resp.status)
                        http_ok = 200 <= resp.status < 400
                except Exception:
                    http_ok = False
                if not http_ok:
                    all_ready = False
                dom_parts.append(f"{host}: cert=VALID, http={http_code}")

            detail = f"{svc_name}={dep_status}"
            if dom_parts:
                detail += " (" + "; ".join(dom_parts) + ")"
            parts.append(detail)

        summary = " | ".join(parts)
        if summary != last_summary:
            print(f"  -> {summary}")
            last_summary = summary

        if all_ready:
            print("All services, TLS certificates, and health checks are UP!")
            return True

        if deadline is not None and time.monotonic() >= deadline:
            print("Timed out waiting for services/TLS/health checks.")
            return False

        time.sleep(5)


def get_latest_deployment_status(
    client: RailwayClient,
    project_id: str,
    environment_id: str,
    service_id: str,
) -> Optional[str]:
    if client.dry_run:
        return None
    dep_data = client.gql(
        Q_DEPLOYMENTS,
        {
            "input": {
                "projectId": project_id,
                "environmentId": environment_id,
                "serviceId": service_id,
            }
        },
        mutating=False,
    )
    deps = _edges_nodes(dep_data.get("deployments"))
    return deps[0].get("status") if deps else None


def deploy_stack(
    config_path: Path,
    env_file: Optional[Path] = None,
    dry_run: bool = False,
    wait: bool = False,
    wait_timeout: int = 600,
    redeploy_all: bool = False,
) -> dict[str, Any]:
    errors = validate_manifest(config_path)
    if errors:
        raise ValueError("Manifest validation failed:\n  - " + "\n  - ".join(errors))

    config = load_manifest(config_path)
    shared_secrets = parse_env_file(env_file)

    client = get_railway_client(dry_run=dry_run)
    cf_client = get_cloudflare_client(dry_run=dry_run)

    project_name = config["project"]
    env_name = config.get("environment", "production")
    description = config.get("description", f"Managed by quickdeploy ({project_name})")

    proj = find_or_create_project(client, project_name, env_name, description)
    project_id = proj["projectId"]
    environment_id = proj["environmentId"]
    existing_services = proj["services"]

    deployed_services: list[dict[str, Any]] = []
    health_urls: list[str] = []

    for svc_cfg in config["services"]:
        was_existing = svc_cfg["name"] in existing_services
        svc_id = ensure_service(client, project_id, existing_services, svc_cfg)
        ensure_service_volume(client, project_id, environment_id, svc_id, svc_cfg)
        configure_service_instance(client, svc_id, environment_id, svc_cfg)

        merged_vars: dict[str, str] = {}
        merged_vars.update(shared_secrets)
        for k, v in (svc_cfg.get("variables") or {}).items():
            merged_vars[str(k)] = str(v)

        if merged_vars:
            print(f"Syncing {len(merged_vars)} env var(s) to '{svc_cfg['name']}'...")
            client.gql(
                M_VARIABLE_COLLECTION_UPSERT,
                {
                    "input": {
                        "projectId": project_id,
                        "environmentId": environment_id,
                        "serviceId": svc_id,
                        "variables": merged_vars,
                    }
                },
                mutating=True,
            )

        # 1. Trigger deploy BEFORE custom domain binding so code always progresses even if domain/DNS hits a limit
        # Skip redundant redeploys for already-running Docker image services (e.g. postgres, redis)
        is_image_service = bool((svc_cfg.get("source") or {}).get("image"))
        skip_deploy = False
        if was_existing and is_image_service and not redeploy_all and not dry_run:
            latest_status = get_latest_deployment_status(client, project_id, environment_id, svc_id)
            if latest_status in ("SUCCESS", "SLEEPING", "DEPLOYING", "BUILDING"):
                print(
                    f"Skipping deploy for existing image service '{svc_cfg['name']}' "
                    f"(status={latest_status}; pass --redeploy-all to force)."
                )
                skip_deploy = True

        if not skip_deploy:
            print(f"Triggering deploy for '{svc_cfg['name']}' (latestCommit=True)...")
            client.gql(
                M_SERVICE_INSTANCE_DEPLOY,
                {"serviceId": svc_id, "environmentId": environment_id, "latestCommit": True},
                mutating=True,
            )

        # 2. Sync custom domains + Cloudflare CNAMEs (non-fatal so deploy already progressed)
        domain_results = sync_service_domains(
            client,
            cf_client,
            project_id,
            environment_id,
            svc_id,
            svc_cfg.get("domains", []),
        )

        hc_path = svc_cfg.get("healthcheckPath") or "/"
        for dr in domain_results:
            if not dr.get("error"):
                health_urls.append(f"https://{dr['host']}{hc_path}")

        deployed_services.append(
            {
                "name": svc_cfg["name"],
                "serviceId": svc_id,
                "domains": domain_results,
            }
        )

    healthy = True
    if wait and not dry_run:
        svc_cfg_map = {s["name"]: s for s in config["services"]}
        healthy = wait_for_ready(
            client,
            project_id,
            environment_id,
            deployed_services,
            svc_cfg_map,
            timeout_s=wait_timeout,
        )

    return {
        "project": project_name,
        "projectId": project_id,
        "environmentId": environment_id,
        "services": deployed_services,
        "healthy": healthy,
    }


def sync_env_only(
    config_path: Path,
    env_file: Path,
    service_name: Optional[str] = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    config = load_manifest(config_path)
    secrets = parse_env_file(env_file)
    client = get_railway_client(dry_run=dry_run)

    project_name = config["project"]
    env_name = config.get("environment", "production")

    if dry_run:
        project_id = "dry-run-project-id"
        environment_id = "dry-run-env-id"
        services = {s["name"]: f"dry-run-service-{s['name']}" for s in config["services"]}
    else:
        found = find_project(client, project_name, env_name)
        if not found:
            raise ValueError(f"Railway project '{project_name}' not found.")
        project_id = found["projectId"]
        environment_id = found["environmentId"]
        services = found["services"]

    targets = [service_name] if service_name else list(services.keys())
    updated: list[str] = []
    for name in targets:
        if name not in services:
            raise ValueError(f"Service '{name}' not found in Railway project '{project_name}'.")
        client.gql(
            M_VARIABLE_COLLECTION_UPSERT,
            {
                "input": {
                    "projectId": project_id,
                    "environmentId": environment_id,
                    "serviceId": services[name],
                    "variables": secrets,
                }
            },
            mutating=True,
        )
        updated.append(name)

    return {"project": project_name, "updatedServices": updated, "variableCount": len(secrets)}


def check_status(config_path: Path) -> dict[str, Any]:
    config = load_manifest(config_path)
    client = get_railway_client(dry_run=False)
    project_name = config["project"]
    env_name = config.get("environment", "production")

    found = find_project(client, project_name, env_name)
    if not found:
        return {"project": project_name, "exists": False}

    svc_statuses: list[dict[str, Any]] = []
    for svc_name, svc_id in found["services"].items():
        dep_data = client.gql(
            Q_DEPLOYMENTS,
            {
                "input": {
                    "projectId": found["projectId"],
                    "environmentId": found["environmentId"],
                    "serviceId": svc_id,
                }
            },
            mutating=False,
        )
        deps = _edges_nodes(dep_data.get("deployments"))
        latest = deps[0] if deps else {}
        dom_data = client.gql(
            Q_DOMAINS,
            {
                "projectId": found["projectId"],
                "environmentId": found["environmentId"],
                "serviceId": svc_id,
            },
            mutating=False,
        )
        doms = dom_data.get("domains") or {}
        svc_statuses.append(
            {
                "name": svc_name,
                "serviceId": svc_id,
                "latestDeploymentStatus": latest.get("status", "NONE"),
                "latestDeploymentId": latest.get("id"),
                "customDomains": doms.get("customDomains") or [],
                "serviceDomains": [d.get("domain") for d in (doms.get("serviceDomains") or [])],
            }
        )

    return {
        "project": project_name,
        "exists": True,
        "projectId": found["projectId"],
        "environmentId": found["environmentId"],
        "services": svc_statuses,
    }


def destroy_stack(
    config_path: Optional[Path] = None,
    delete_dns: bool = False,
    dry_run: bool = False,
    project_id_override: Optional[str] = None,
) -> dict[str, Any]:
    client = get_railway_client(dry_run=dry_run)
    config = load_manifest(config_path) if config_path else {}

    deleted_project = False
    if project_id_override:
        client.gql(M_PROJECT_DELETE, {"id": project_id_override}, mutating=True)
        deleted_project = True
        print(f"Deleted Railway project ({project_id_override}).")
    elif dry_run:
        client.gql(M_PROJECT_DELETE, {"id": "dry-run-project-id"}, mutating=True)
        deleted_project = True
    else:
        project_name = config["project"]
        env_name = config.get("environment", "production")
        found = find_project(client, project_name, env_name)
        if found:
            client.gql(M_PROJECT_DELETE, {"id": found["projectId"]}, mutating=True)
            deleted_project = True
            print(f"Deleted Railway project '{project_name}' ({found['projectId']}).")
        else:
            print(f"Railway project '{project_name}' not found; nothing to delete.")

    dns_results: list[dict[str, str]] = []
    if delete_dns and config:
        cf = get_cloudflare_client(dry_run=dry_run)
        if cf:
            for svc in config.get("services", []):
                for dom in svc.get("domains", []):
                    action = cf.delete_cname_record(dom["host"])
                    print(f"Cloudflare CNAME {action}: {dom['host']}")
                    txt_action = cf.delete_txt_record(f"_railway-verify.{dom['host']}")
                    print(f"Cloudflare TXT {txt_action}: _railway-verify.{dom['host']}")
                    dns_results.append({"host": dom["host"], "action": action, "txtAction": txt_action})
        else:
            print("Skipping DNS deletion (Cloudflare env vars not set).")

    return {"deletedProject": deleted_project, "dns": dns_results}


BUILD_MARKERS = (
    "Dockerfile",
    "package.json",
    "requirements.txt",
    "pyproject.toml",
    "Pipfile",
    "go.mod",
    "Cargo.toml",
    "Gemfile",
    "pom.xml",
    "build.gradle",
    "composer.json",
    "index.html",
)


def check_buildable_service(base_dir: Path, svc_cfg: dict[str, Any]) -> tuple[bool, str, Optional[str]]:
    root_rel = (svc_cfg.get("rootDirectory") or "/").lstrip("/")
    svc_dir = (base_dir / root_rel).resolve() if root_rel else base_dir.resolve()
    if not svc_dir.exists():
        return (
            False,
            f"Service '{svc_cfg['name']}' rootDirectory '{svc_dir}' does not exist.",
            "Fix rootDirectory in ship.json.",
        )
    found = [m for m in BUILD_MARKERS if (svc_dir / m).exists()]
    if found:
        return True, f"Service '{svc_cfg['name']}' buildable ({', '.join(found)} in {svc_dir.name}/).", None
    return (
        False,
        f"Service '{svc_cfg['name']}' has no Dockerfile or recognized manifest ({', '.join(BUILD_MARKERS[:5])}, ...) in {svc_dir}.",
        "Add a Dockerfile (or requirements.txt / pyproject.toml / package.json) and a web server listening on 0.0.0.0:$PORT.",
    )


def run_doctor(config_path: Optional[Path] = None) -> dict[str, Any]:
    """Run read-only live API and configuration preflight checks."""
    checks: list[dict[str, Any]] = []

    use_color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")

    def record(name: str, ok: bool, detail: str, fix: Optional[str] = None) -> None:
        item: dict[str, Any] = {"check": name, "ok": ok, "detail": detail}
        if fix:
            item["fix"] = fix
        checks.append(item)
        if use_color:
            badge = "\033[32m[PASS]\033[0m" if ok else "\033[31m[FAIL]\033[0m"
        else:
            badge = "[PASS]" if ok else "[FAIL]"
        print(f"{badge} {name}: {detail}")
        if not ok and fix:
            fix_label = "\033[33mFix:\033[0m" if use_color else "Fix:"
            print(f"       {fix_label} {fix}")

    # 1. Railway API token & workspace check
    railway_client: Optional[RailwayClient] = None
    if not os.environ.get("RAILWAY_API_TOKEN", "").strip():
        record(
            "railway_token",
            False,
            "RAILWAY_API_TOKEN is not set.",
            "Run `source ~/.quickdeploy.env` or export RAILWAY_API_TOKEN from https://railway.com/account/tokens (No workspace).",
        )
    else:
        try:
            railway_client = get_railway_client(dry_run=False)
            me_data = railway_client.gql(Q_ME_WORKSPACES, mutating=False)
            me = me_data.get("me") or {}
            workspaces = me.get("workspaces") or []
            if workspaces:
                ws_summary = ", ".join(f"{w['name']} ({w['id']})" for w in workspaces)
                record(
                    "railway_auth",
                    True,
                    f"Authenticated as {me.get('email') or me.get('id')}; workspaces: {ws_summary}",
                )
            else:
                record(
                    "railway_auth",
                    False,
                    "Authenticated, but no Railway workspaces found.",
                    "Create a workspace in Railway or set RAILWAY_WORKSPACE_ID explicitly.",
                )
        except Exception as exc:
            record(
                "railway_auth",
                False,
                str(exc),
                "Verify RAILWAY_API_TOKEN is a valid Account Token ('No workspace') at https://railway.com/account/tokens.",
            )
            railway_client = None

    # 2. Cloudflare DNS API check (optional)
    cf_zone_name: Optional[str] = None
    cf_client = get_cloudflare_client(dry_run=False)
    if not cf_client:
        record(
            "cloudflare_dns",
            True,
            "Skipped (CLOUDFLARE_API_TOKEN / CLOUDFLARE_ZONE_ID not set; custom domains will require manual CNAME setup).",
        )
    else:
        try:
            zone = cf_client.get_zone()
            cf_zone_name = zone.get("name")
            z_status = zone.get("status", "unknown")
            if z_status == "active":
                record("cloudflare_dns", True, f"Zone '{cf_zone_name}' is active and API token is valid.")
            else:
                record(
                    "cloudflare_dns",
                    False,
                    f"Zone '{cf_zone_name}' status is '{z_status}' (expected 'active').",
                    "Wait for nameserver propagation or verify nameservers in Cloudflare.",
                )
        except Exception as exc:
            record(
                "cloudflare_dns",
                False,
                str(exc),
                "Check CLOUDFLARE_ZONE_ID and ensure CLOUDFLARE_API_TOKEN has Zone:DNS:Edit (and Zone:Read) permission.",
            )

    # 3. Manifest, GitHub App repo access, domain alignment, and .gitignore checks
    if config_path:
        errors = validate_manifest(config_path)
        if errors:
            record("manifest_valid", False, "; ".join(errors), f"Fix {config_path} and re-run validate.")
        else:
            record("manifest_valid", True, f"{config_path} is valid.")
            config = load_manifest(config_path)

            # Check .gitignore protects .env.prod
            gitignore_path = config_path.parent / ".gitignore"
            gi_lines = (
                [ln.strip() for ln in gitignore_path.read_text(encoding="utf-8").splitlines()]
                if gitignore_path.exists()
                else []
            )
            if ".env.prod" in gi_lines:
                record("gitignore_secrets", True, ".env.prod is listed in .gitignore.")
            else:
                record(
                    "gitignore_secrets",
                    False,
                    ".env.prod is not listed in .gitignore.",
                    f"Add '.env.prod' to {gitignore_path} (or re-run `quickdeploy init`).",
                )

            # Check GitHub App access to every repo source in ship.json
            repos = sorted(
                {
                    svc["source"]["repo"]
                    for svc in config.get("services", [])
                    if isinstance(svc.get("source"), dict) and svc["source"].get("repo")
                }
            )
            if repos and railway_client:
                try:
                    gh_data = railway_client.gql(Q_GITHUB_REPOS, mutating=False)
                    accessible = {r["fullName"].lower() for r in (gh_data.get("githubRepos") or []) if r.get("fullName")}
                    for repo in repos:
                        if repo.lower() in accessible:
                            record("github_repo_access", True, f"Railway GitHub App can read '{repo}'.")
                        else:
                            record(
                                "github_repo_access",
                                False,
                                f"Railway GitHub App cannot read '{repo}'.",
                                "Install or update repo access at https://github.com/apps/railway-app/installations/new (select your account -> All repositories or pick this repo -> Install & Authorize).",
                            )
                except Exception as exc:
                    record(
                        "github_repo_access",
                        False,
                        f"Could not verify GitHub repos via Railway API ({exc}).",
                        "Ensure GitHub is connected in Railway Account Settings -> Integrations and the Railway GitHub App is installed on your repos.",
                    )

            # Check local git repo & remote branch if any service uses a git repo
            if repos:
                first_branch = next(
                    (
                        svc.get("branch", "main")
                        for svc in config.get("services", [])
                        if isinstance(svc.get("source"), dict) and svc["source"].get("repo")
                    ),
                    "main",
                )
                git_ok, git_detail, git_fix = check_git_remote_branch(config_path.parent, first_branch)
                record("git_remote_branch", git_ok, git_detail, git_fix)

            # Check each repo-based service has a Dockerfile or build manifest in its rootDirectory
            for svc in config.get("services", []):
                if isinstance(svc.get("source"), dict) and svc["source"].get("repo"):
                    b_ok, b_detail, b_fix = check_buildable_service(config_path.parent, svc)
                    record("buildable_project", b_ok, b_detail, b_fix)

            # Check custom domains match Cloudflare zone if configured
            if cf_zone_name:
                for svc in config.get("services", []):
                    for dom in svc.get("domains", []):
                        host = dom["host"]
                        if host == cf_zone_name or host.endswith(f".{cf_zone_name}"):
                            record("domain_zone_match", True, f"'{host}' matches Cloudflare zone '{cf_zone_name}'.")
                        else:
                            record(
                                "domain_zone_match",
                                False,
                                f"'{host}' does not belong to Cloudflare zone '{cf_zone_name}'.",
                                "Update the host in ship.json or set CLOUDFLARE_ZONE_ID for that domain's zone.",
                            )

    all_ok = all(c["ok"] for c in checks)
    return {"ok": all_ok, "checks": checks}


def scaffold_project(
    template: str,
    target_dir: Path,
    project_name: str,
    domain: str,
    force: bool = False,
) -> list[Path]:
    src = REPO_ROOT / "templates" / template
    if not src.exists():
        raise ValueError(f"Unknown template '{template}'. Choose 'monolith' or 'microservices'.")

    target_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    detected_branch = detect_local_git_branch(target_dir) or "main"

    for item in src.iterdir():
        if item.is_file():
            dest = target_dir / item.name
            if dest.exists() and not force:
                print(f"Skipping existing file (use --force to overwrite): {dest}")
                continue
            content = item.read_text(encoding="utf-8")
            content = content.replace("my-app", project_name)
            content = content.replace("demos.yourdomain.com", domain)
            if detected_branch != "main" and item.name == "ship.json":
                content = content.replace('"branch": "main"', f'"branch": "{detected_branch}"')
            dest.write_text(content, encoding="utf-8")
            written.append(dest)

    # Ensure .env.prod is gitignored so secrets are never accidentally committed
    gitignore_path = target_dir / ".gitignore"
    existing_lines = (
        gitignore_path.read_text(encoding="utf-8").splitlines() if gitignore_path.exists() else []
    )
    if ".env.prod" not in [ln.strip() for ln in existing_lines]:
        prefix = "\n" if existing_lines and existing_lines[-1].strip() != "" else ""
        with gitignore_path.open("a", encoding="utf-8") as fh:
            fh.write(f"{prefix}.env.prod\n")
        written.append(gitignore_path)

    return written
