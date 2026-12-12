"""Validation utilities for Railway ship.json manifests (stdlib only)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
HOST_RE = re.compile(r"^[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")


def load_manifest(config_path: Path) -> dict[str, Any]:
    if not config_path.exists():
        raise FileNotFoundError(f"Manifest not found: {config_path}")
    return json.loads(config_path.read_text(encoding="utf-8"))


def validate_manifest(config_path: Path) -> list[str]:
    """Validate a Railway ship.json manifest. Returns a list of error strings."""
    errors: list[str] = []
    try:
        config = load_manifest(config_path)
    except Exception as exc:
        return [f"Failed to read/parse {config_path}: {exc}"]

    if not isinstance(config, dict):
        return ["Manifest root must be a JSON object."]

    project = config.get("project")
    if not isinstance(project, str) or not NAME_RE.match(project):
        errors.append("Field 'project' must be lowercase alphanumeric/hyphens (1-63 chars).")

    env_name = config.get("environment", "production")
    if not isinstance(env_name, str) or not env_name.strip():
        errors.append("Field 'environment' must be a non-empty string.")

    services = config.get("services")
    if not isinstance(services, list) or not services:
        errors.append("Field 'services' must be a non-empty list.")
        return errors

    seen_names: set[str] = set()
    for idx, svc in enumerate(services):
        prefix = f"services[{idx}]"
        if not isinstance(svc, dict):
            errors.append(f"{prefix} must be an object.")
            continue

        name = svc.get("name")
        if not isinstance(name, str) or not NAME_RE.match(name):
            errors.append(f"{prefix}.name must be lowercase alphanumeric/hyphens (1-63 chars).")
        elif name in seen_names:
            errors.append(f"Duplicate service name '{name}'.")
        else:
            seen_names.add(name)

        source = svc.get("source")
        if not isinstance(source, dict) or (not source.get("repo") and not source.get("image")):
            errors.append(f"{prefix}.source must include either 'repo' (owner/repo) or 'image'.")
        elif source.get("repo") and source.get("image"):
            errors.append(f"{prefix}.source cannot set both 'repo' and 'image'.")

        hc = svc.get("healthcheckPath")
        if hc is not None and (not isinstance(hc, str) or not hc.startswith("/")):
            errors.append(f"{prefix}.healthcheckPath must start with '/' (e.g. '/health').")

        vol_mount = svc.get("volumeMountPath")
        if vol_mount is not None and (not isinstance(vol_mount, str) or not vol_mount.startswith("/")):
            errors.append(f"{prefix}.volumeMountPath must start with '/' (e.g. '/var/lib/postgresql/data').")

        replicas = svc.get("numReplicas")
        if replicas is not None and (not isinstance(replicas, int) or replicas < 1):
            errors.append(f"{prefix}.numReplicas must be an integer >= 1.")

        variables = svc.get("variables", {})
        if not isinstance(variables, dict):
            errors.append(f"{prefix}.variables must be an object of KEY: VALUE strings.")

        domains = svc.get("domains", [])
        if not isinstance(domains, list):
            errors.append(f"{prefix}.domains must be a list.")
        else:
            for d_idx, dom in enumerate(domains):
                if not isinstance(dom, dict):
                    errors.append(f"{prefix}.domains[{d_idx}] must be an object.")
                    continue
                host = dom.get("host")
                if not isinstance(host, str) or not HOST_RE.match(host):
                    errors.append(f"{prefix}.domains[{d_idx}].host '{host}' is not a valid hostname.")

    return errors
