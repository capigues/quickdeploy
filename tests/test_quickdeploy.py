"""End-to-end tests for quickdeploy using local mock Railway GraphQL v2 & Cloudflare HTTP servers."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from quickdeploy.cli import main as cli_main
from quickdeploy.validator import validate_manifest

REPO_ROOT = Path(__file__).resolve().parent.parent


class MockState:
    def __init__(self) -> None:
        self.projects: dict[str, dict[str, Any]] = {}
        self.services: dict[str, dict[str, Any]] = {}
        self.variables: dict[str, dict[str, str]] = {}
        self.instance_settings: dict[str, dict[str, Any]] = {}
        self.custom_domains: dict[str, list[dict[str, Any]]] = {}
        self.volumes: dict[str, list[dict[str, Any]]] = {}
        self.deploy_calls: list[str] = []
        self.dns_records: dict[str, dict[str, Any]] = {}
        self.requests: list[tuple[str, str]] = []
        self._seq = 0

    def next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"


def make_handler(state: MockState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, body: Any) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            return json.loads(raw)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            state.requests.append(("GET", parsed.path))

            if parsed.path.startswith("/cf/zones/") and parsed.path.endswith("/dns_records"):
                if self.headers.get("Authorization") != "Bearer test-cf-token":
                    self._send_json(401, {"success": False})
                    return
                name = qs.get("name", [""])[0]
                rtype = qs.get("type", [""])[0]
                matches = [
                    r
                    for r in state.dns_records.values()
                    if r["name"] == name and (not rtype or r["type"] == rtype)
                ]
                self._send_json(200, {"success": True, "result": matches})
                return

            if parsed.path.startswith("/cf/zones/"):
                if self.headers.get("Authorization") != "Bearer test-cf-token":
                    self._send_json(401, {"success": False})
                    return
                self._send_json(200, {"success": True, "result": {"id": "zone-123", "name": "test.dev", "status": "active"}})
                return

            self._send_json(404, {"error": f"unhandled GET {parsed.path}"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            body = self._read_json()
            state.requests.append(("POST", parsed.path))

            # Cloudflare POST dns_records
            if parsed.path.startswith("/cf/zones/") and parsed.path.endswith("/dns_records"):
                rid = state.next_id("dns")
                rec = {"id": rid, **body}
                state.dns_records[rid] = rec
                self._send_json(200, {"success": True, "result": rec})
                return

            # Railway GraphQL v2
            if parsed.path == "/graphql/v2":
                ua = self.headers.get("User-Agent", "")
                if not ua.startswith("quickdeploy/"):
                    self._send_json(403, {"error_code": 1010, "error_name": "browser_signature_banned"})
                    return
                if self.headers.get("Authorization") != "Bearer test-railway-token":
                    self._send_json(200, {"errors": [{"message": "Not Authorized"}]})
                    return

                query = body.get("query", "")
                variables = body.get("variables") or {}

                if "query GithubRepos" in query:
                    self._send_json(
                        200,
                        {"data": {"githubRepos": [{"fullName": "YOUR_GITHUB_USER/sample-app"}]}},
                    )
                    return

                if "query MeWorkspaces" in query:
                    self._send_json(
                        200,
                        {
                            "data": {
                                "me": {
                                    "id": "user-1",
                                    "email": "dev@example.com",
                                    "workspaces": [{"id": "ws-1", "name": "Personal"}],
                                }
                            }
                        },
                    )
                    return

                if "query Projects" in query:
                    if not variables.get("workspaceId"):
                        self._send_json(200, {"data": {"projects": {"edges": []}}})
                        return
                    edges = []
                    for proj in state.projects.values():
                        svc_edges = [
                            {"node": {"id": s["id"], "name": s["name"]}}
                            for s in state.services.values()
                            if s["projectId"] == proj["id"]
                        ]
                        edges.append(
                            {
                                "node": {
                                    "id": proj["id"],
                                    "name": proj["name"],
                                    "environments": {
                                        "edges": [{"node": {"id": proj["envId"], "name": "production"}}]
                                    },
                                    "services": {"edges": svc_edges},
                                }
                            }
                        )
                    self._send_json(200, {"data": {"projects": {"edges": edges}}})
                    return

                if "mutation ProjectCreate" in query:
                    inp = variables["input"]
                    if not inp.get("workspaceId"):
                        self._send_json(
                            200,
                            {"errors": [{"message": "You must specify a workspaceId to create a project"}]},
                        )
                        return
                    pid = state.next_id("proj")
                    eid = state.next_id("env")
                    state.projects[pid] = {"id": pid, "name": inp["name"], "envId": eid}
                    self._send_json(
                        200,
                        {
                            "data": {
                                "projectCreate": {
                                    "id": pid,
                                    "name": inp["name"],
                                    "environments": {
                                        "edges": [{"node": {"id": eid, "name": "production"}}]
                                    },
                                }
                            }
                        },
                    )
                    return

                if "mutation ProjectDelete" in query:
                    pid = variables["id"]
                    state.projects.pop(pid, None)
                    for sid in [k for k, v in state.services.items() if v["projectId"] == pid]:
                        state.services.pop(sid, None)
                    self._send_json(200, {"data": {"projectDelete": True}})
                    return

                if "mutation ServiceCreate" in query:
                    inp = variables["input"]
                    sid = state.next_id("svc")
                    state.services[sid] = {
                        "id": sid,
                        "projectId": inp["projectId"],
                        "name": inp["name"],
                        "source": inp["source"],
                    }
                    self._send_json(200, {"data": {"serviceCreate": {"id": sid, "name": inp["name"]}}})
                    return

                if "mutation ServiceInstanceUpdate" in query:
                    sid = variables["serviceId"]
                    state.instance_settings[sid] = variables["input"]
                    self._send_json(200, {"data": {"serviceInstanceUpdate": True}})
                    return

                if "mutation VariableCollectionUpsert" in query:
                    inp = variables["input"]
                    sid = inp["serviceId"]
                    state.variables.setdefault(sid, {}).update(inp["variables"])
                    self._send_json(200, {"data": {"variableCollectionUpsert": True}})
                    return

                if "query Domains" in query:
                    sid = variables["serviceId"]
                    self._send_json(
                        200,
                        {
                            "data": {
                                "domains": {
                                    "customDomains": state.custom_domains.get(sid, []),
                                    "serviceDomains": [],
                                }
                            }
                        },
                    )
                    return

                if "mutation CustomDomainCreate" in query:
                    inp = variables["input"]
                    sid = inp["serviceId"]
                    dom = {
                        "id": state.next_id("dom"),
                        "domain": inp["domain"],
                        "status": {
                            "certificateStatus": "CERTIFICATE_STATUS_TYPE_VALID",
                            "verificationToken": f"railway-verify={sid}-token",
                            "dnsRecords": [
                                {
                                    "hostlabel": inp["domain"].split(".")[0],
                                    "requiredValue": f"{sid}.up.railway.app",
                                    "status": "DNS_RECORD_STATUS_PROPAGATED",
                                }
                            ],
                        },
                    }
                    state.custom_domains.setdefault(sid, []).append(dom)
                    self._send_json(200, {"data": {"customDomainCreate": dom}})
                    return

                if "query ProjectVolumes" in query:
                    pid = variables["id"]
                    edges = [{"node": v} for v in state.volumes.get(pid, [])]
                    self._send_json(200, {"data": {"project": {"volumes": {"edges": edges}}}})
                    return

                if "mutation VolumeCreate" in query:
                    inp = variables["input"]
                    vid = state.next_id("vol")
                    vol = {
                        "id": vid,
                        "name": f"vol-{inp['serviceId']}",
                        "volumeInstances": {
                            "edges": [
                                {
                                    "node": {
                                        "serviceId": inp["serviceId"],
                                        "environmentId": inp["environmentId"],
                                        "mountPath": inp["mountPath"],
                                    }
                                }
                            ]
                        },
                    }
                    state.volumes.setdefault(inp["projectId"], []).append(vol)
                    self._send_json(200, {"data": {"volumeCreate": {"id": vid, "name": vol["name"]}}})
                    return

                if "mutation ServiceInstanceDeploy" in query:
                    if variables.get("latestCommit") is not True:
                        self._send_json(200, {"errors": [{"message": "latestCommit must be true"}]})
                        return
                    sid = variables["serviceId"]
                    state.deploy_calls.append(sid)
                    self._send_json(200, {"data": {"serviceInstanceDeploy": True}})
                    return

                if "query Deployments" in query:
                    sid = variables["input"]["serviceId"]
                    edges = (
                        [{"node": {"id": f"dep-{sid}", "status": "SUCCESS", "createdAt": "2026-12-10T20:00:00Z"}}]
                        if sid in state.deploy_calls
                        else []
                    )
                    self._send_json(200, {"data": {"deployments": {"edges": edges}}})
                    return

                self._send_json(200, {"errors": [{"message": f"Unhandled GraphQL query: {query}"}]})
                return

            self._send_json(404, {"error": f"unhandled POST {parsed.path}"})

        def do_PUT(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            body = self._read_json()
            state.requests.append(("PUT", parsed.path))
            if "/dns_records/" in parsed.path:
                rid = parsed.path.rsplit("/", 1)[-1]
                state.dns_records[rid] = {"id": rid, **body}
                self._send_json(200, {"success": True, "result": state.dns_records[rid]})
                return
            self._send_json(404, {"error": f"unhandled PUT {parsed.path}"})

        def do_DELETE(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            state.requests.append(("DELETE", parsed.path))
            if "/dns_records/" in parsed.path:
                rid = parsed.path.rsplit("/", 1)[-1]
                state.dns_records.pop(rid, None)
                self._send_json(200, {"success": True})
                return
            self._send_json(404, {"error": f"unhandled DELETE {parsed.path}"})

    return Handler


class QuickdeployRailwayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.state = MockState()
        self.server = HTTPServer(("127.0.0.1", 0), make_handler(self.state))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        self._orig_env = os.environ.copy()
        os.environ["RAILWAY_API_URL"] = f"http://127.0.0.1:{self.port}/graphql/v2"
        os.environ["RAILWAY_API_TOKEN"] = "test-railway-token"
        os.environ["CLOUDFLARE_API_BASE_URL"] = f"http://127.0.0.1:{self.port}/cf"
        os.environ["CLOUDFLARE_API_TOKEN"] = "test-cf-token"
        os.environ["CLOUDFLARE_ZONE_ID"] = "zone-123"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        os.environ.clear()
        os.environ.update(self._orig_env)

    def test_validate_built_in_templates(self) -> None:
        for tpl in ("monolith", "microservices"):
            cfg = REPO_ROOT / "templates" / tpl / "ship.json"
            self.assertEqual(validate_manifest(cfg), [], f"Template {tpl} should validate cleanly")

    def test_validator_rejects_invalid_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "ship.json"
            cfg.write_text(
                json.dumps(
                    {
                        "project": "Bad_Project",
                        "services": [
                            {
                                "name": "app",
                                "source": {"repo": "a/b", "image": "nginx:alpine"},
                                "healthcheckPath": "no-slash",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            errors = validate_manifest(cfg)
            self.assertTrue(any("project" in e for e in errors))
            self.assertTrue(any("both" in e for e in errors))
            self.assertTrue(any("healthcheckPath" in e for e in errors))

    def test_init_and_end_to_end_idempotent_deploy_and_destroy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sample-app"
            # 1. Scaffold
            rc = cli_main(
                ["init", "monolith", "--dir", str(target), "--name", "sample-app", "--domain", "demos.test.dev"]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((target / "ship.json").exists())
            self.assertTrue((target / ".env.prod.example").exists())
            self.assertIn(".env.prod", (target / ".gitignore").read_text(encoding="utf-8").splitlines())

            # Running init again without --force should preserve existing ship.json and not duplicate .gitignore entry
            custom_marker = (target / "ship.json").read_text(encoding="utf-8") + "\n"
            (target / "ship.json").write_text(custom_marker, encoding="utf-8")
            self.assertEqual(
                cli_main(
                    ["init", "monolith", "--dir", str(target), "--name", "other-name", "--domain", "demos.test.dev"]
                ),
                0,
            )
            self.assertEqual((target / "ship.json").read_text(encoding="utf-8"), custom_marker)
            self.assertEqual(
                (target / ".gitignore").read_text(encoding="utf-8").splitlines().count(".env.prod"),
                1,
            )

            # 2. Validate & doctor preflight (init a local git repo + bare origin remote)
            self.assertEqual(cli_main(["validate", "--config", str(target / "ship.json")]), 0)
            # Before git init/push, doctor should fail on git_remote_branch
            self.assertEqual(cli_main(["doctor", "--config", str(target / "ship.json")]), 1)

            bare_origin = Path(tmp) / "origin.git"
            (target / "Dockerfile").write_text("FROM python:3.12-slim\n", encoding="utf-8")
            subprocess.run(["git", "init", "--bare", str(bare_origin)], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(target), "init", "-b", "main"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(target), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(target), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(target), "add", "."], check=True)
            subprocess.run(["git", "-C", str(target), "commit", "-m", "init"], check=True, capture_output=True)
            subprocess.run(["git", "-C", str(target), "remote", "add", "origin", str(bare_origin)], check=True)
            subprocess.run(["git", "-C", str(target), "push", "-u", "origin", "main"], check=True, capture_output=True)

            self.assertEqual(cli_main(["doctor", "--config", str(target / "ship.json")]), 0)
            self.state.requests.clear()

            # 3. Dry-run makes zero network requests
            self.assertEqual(cli_main(["deploy", "--config", str(target / "ship.json"), "--dry-run"]), 0)
            self.assertEqual(self.state.requests, [])

            # 4. First live deploy creates project, 2 services (postgres + app), CNAME in Cloudflare, and deploys
            env_file = target / ".env.prod"
            env_file.write_text("POSTGRES_PASSWORD=supersecret\n", encoding="utf-8")

            rc = cli_main(["deploy", "--config", str(target / "ship.json"), "--env-file", str(env_file)])
            self.assertEqual(rc, 0)
            self.assertEqual(len(self.state.projects), 1)
            self.assertEqual(len(self.state.services), 2)
            # Persistent volume created once for postgres
            proj_id = next(iter(self.state.projects))
            self.assertEqual(len(self.state.volumes.get(proj_id, [])), 1)
            # Both CNAME and _railway-verify TXT record created
            self.assertEqual(len(self.state.dns_records), 2)
            self.assertEqual(len(self.state.deploy_calls), 2)

            cname_rec = next(r for r in self.state.dns_records.values() if r["type"] == "CNAME")
            txt_rec = next(r for r in self.state.dns_records.values() if r["type"] == "TXT")
            self.assertEqual(cname_rec["name"], "sample-app.demos.test.dev")
            self.assertTrue(cname_rec["content"].endswith(".up.railway.app"))
            self.assertEqual(txt_rec["name"], "_railway-verify.sample-app.demos.test.dev")
            self.assertTrue(txt_rec["content"].startswith("railway-verify="))

            # 5. Second live deploy is idempotent (reuses project/services/volume/DNS and skips already-SUCCESS postgres)
            rc = cli_main(["deploy", "--config", str(target / "ship.json")])
            self.assertEqual(rc, 0)
            self.assertEqual(len(self.state.projects), 1)
            self.assertEqual(len(self.state.services), 2)
            self.assertEqual(len(self.state.volumes.get(proj_id, [])), 1)
            self.assertEqual(len(self.state.dns_records), 2)
            # postgres was skipped (already SUCCESS), only app redeployed -> 2 + 1 = 3 total deploys
            self.assertEqual(len(self.state.deploy_calls), 3)

            # 6. Status
            self.assertEqual(cli_main(["status", "--config", str(target / "ship.json")]), 0)

            # 7. Env-sync targeting a single service
            env_file.write_text("POSTGRES_PASSWORD=rotatedsecret\n", encoding="utf-8")
            self.assertEqual(
                cli_main(
                    [
                        "env-sync",
                        "--config",
                        str(target / "ship.json"),
                        "--env-file",
                        str(env_file),
                        "--service",
                        "app",
                    ]
                ),
                0,
            )
            app_id = next(sid for sid, s in self.state.services.items() if s["name"] == "app")
            self.assertEqual(self.state.variables[app_id]["POSTGRES_PASSWORD"], "rotatedsecret")

            # 8. Destroy without --confirm fails safely
            self.assertEqual(cli_main(["destroy", "--config", str(target / "ship.json")]), 1)
            self.assertEqual(len(self.state.projects), 1)

            # 9. Destroy with --confirm --delete-dns deletes Railway project + Cloudflare CNAME
            self.assertEqual(
                cli_main(["destroy", "--config", str(target / "ship.json"), "--confirm", "--delete-dns"]),
                0,
            )
            self.assertEqual(len(self.state.projects), 0)
            self.assertEqual(len(self.state.dns_records), 0)

    def test_microservices_deploy_creates_all_five_services(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sample-stack"
            self.assertEqual(
                cli_main(
                    ["init", "microservices", "--dir", str(target), "--name", "sample-stack", "--domain", "demos.test.dev"]
                ),
                0,
            )
            self.assertEqual(cli_main(["deploy", "--config", str(target / "ship.json")]), 0)
            self.assertEqual(len(self.state.services), 5)
            # 2 domains x (CNAME + TXT) = 4 DNS records
            self.assertEqual(len(self.state.dns_records), 4)


if __name__ == "__main__":
    unittest.main()
