"""Admin commands, run where the database is reachable.

    lineage-store serve
    lineage-store token create backport --pipeline backport@742973e --assert-for-others
    lineage-store token revoke <token-id>
    lineage-store agent add --github jdoe --name "Jane Doe" --email jane@example.org
    lineage-store role map jdoe --github jdoe        # a QGIS database role -> that person's agent
    lineage-store qgis install --host db.example --port 5432   # the ready-made QGIS project
    lineage-store attributes rebuild                # store.section_attribute, from the claims
"""

from __future__ import annotations

import argparse
import sys

from .auth import new_token
from .config import Settings
from .db import STORE_AGENT, Database

REBUILD_AT_ONCE = 500


def rebuild_attributes(db: Database) -> int:
    with db.read() as conn:
        ids = [r["id"] for r in conn.execute(
            "SELECT feature_id AS id FROM store.section UNION SELECT section_id FROM store.section_attribute "
            "ORDER BY 1").fetchall()]
    rows = 0
    for start in range(0, len(ids), REBUILD_AT_ONCE):
        with db.write(STORE_AGENT) as conn:
            rows += conn.execute("SELECT store.section_attribute_rebuild(%s) AS n",
                                 (ids[start:start + REBUILD_AT_ONCE],)).fetchone()["n"]
    return rows


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="lineage-store", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the API")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)

    tok = sub.add_parser("token", help="pipeline tokens").add_subparsers(dest="tcmd", required=True)
    c = tok.add_parser("create", help="make a pipeline agent (if new) and a token for it")
    c.add_argument("name")
    c.add_argument("--pipeline", help="name and version, e.g. backport@742973e")
    c.add_argument("--assert-for-others", action="store_true",
                   help="may write claims asserted by other agents (importers)")
    r = tok.add_parser("revoke")
    r.add_argument("token_id")

    ag = sub.add_parser("agent", help="people").add_subparsers(dest="acmd", required=True)
    aa = ag.add_parser("add", help="add a person by GitHub login, or update the one already there")
    aa.add_argument("--github", required=True, help="their GitHub login")
    aa.add_argument("--name", help="their name (default: the login)")
    aa.add_argument("--email", help="their email")

    role = sub.add_parser("role", help="database roles for direct QGIS access").add_subparsers(dest="rcmd", required=True)
    m = role.add_parser("map", help="attribute a database role's writes to a person")
    m.add_argument("role")
    m.add_argument("--github", required=True, help="the person's GitHub login")
    m.add_argument("--name", help="their name")
    m.add_argument("--email", help="their email")

    q = sub.add_parser("qgis", help="QGIS project and style in the database").add_subparsers(dest="qcmd", required=True)
    qi = q.add_parser("install", help="install or replace the Lineage project and the default sections style")
    qi.add_argument("--host", required=True, help="the database host as QGIS users reach it")
    qi.add_argument("--port", type=int, default=5432)
    qi.add_argument("--dbname", default="lineage")
    qi.add_argument("--user", help="put a user in the project (local development only)")
    qi.add_argument("--password", help="put a password in the project (local development only)")

    at = sub.add_parser("attributes", help="the section attributes store keeps").add_subparsers(
        dest="atcmd", required=True)
    at.add_parser("rebuild", help="work out every section's attribute rows again from the claims and links")

    args = ap.parse_args(argv)
    if args.cmd == "serve":
        import uvicorn

        from .app import create_app
        uvicorn.run(create_app(), host=args.host, port=args.port)
        return

    db = Database(Settings().database_url)
    try:
        if args.cmd == "attributes":
            print(f"rebuilt {rebuild_attributes(db)} section attribute rows")
            return
        with db.write(STORE_AGENT) as conn:
            if args.cmd == "token" and args.tcmd == "create":
                row = conn.execute("SELECT id, kind FROM store.agent WHERE kind = 'pipeline' AND name = %s",
                                   (args.name,)).fetchone()
                if row:
                    agent_id = row["id"]
                    if args.pipeline:
                        conn.execute("UPDATE store.agent SET pipeline = %s WHERE id = %s", (args.pipeline, agent_id))
                else:
                    agent_id = conn.execute(
                        "INSERT INTO store.agent (kind, name, pipeline) VALUES ('pipeline', %s, %s) RETURNING id",
                        (args.name, args.pipeline or args.name)).fetchone()["id"]
                token, digest = new_token()
                tid = conn.execute(
                    "INSERT INTO store.agent_token (agent_id, token_sha256, may_assert_for_others) "
                    "VALUES (%s, %s, %s) RETURNING id", (agent_id, digest, args.assert_for_others)).fetchone()["id"]
                print(f"agent {agent_id}\ntoken id {tid}\n{token}")
                print("The token is shown once; only its hash is stored.", file=sys.stderr)
            elif args.cmd == "token" and args.tcmd == "revoke":
                n = conn.execute("UPDATE store.agent_token SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
                                 (args.token_id,)).rowcount
                print("revoked" if n else "no live token with that id")
            elif args.cmd == "qgis":
                from . import qgis
                cs = qgis.connection_string(args.host, args.port, args.dbname, args.user, args.password)
                qgis.install(conn, cs, args.dbname)
                print(f"installed QGIS project {qgis.PROJECT_NAME!r} in qgis.qgis_projects for {args.host}:{args.port}")
            elif args.cmd == "agent":
                agent_id, created = person(conn, args.github, args.name, args.email)
                print(f"{'added' if created else 'updated'} @{args.github} -> agent {agent_id}")
            elif args.cmd == "role":
                agent_id, _ = person(conn, args.github, args.name, args.email)
                conn.execute("INSERT INTO store.agent_role (role, agent_id) VALUES (%s, %s) "
                             "ON CONFLICT (role) DO UPDATE SET agent_id = EXCLUDED.agent_id", (args.role, agent_id))
                print(f"role {args.role} -> agent {agent_id}")
    finally:
        db.close()


def person(conn, github: str, name: str | None, email: str | None):
    """The person with this GitHub login, made if new. A name or email given replaces the
    one stored; one left out keeps it."""
    row = conn.execute("SELECT id FROM store.agent WHERE github_login = %s", (github,)).fetchone()
    if not row:
        new = conn.execute("INSERT INTO store.agent (kind, name, github_login, email) VALUES ('person', %s, %s, %s) "
                           "RETURNING id", (name or github, github, email)).fetchone()
        return new["id"], True
    conn.execute("""UPDATE store.agent SET name = coalesce(%s, name), email = coalesce(%s, email)
                    WHERE id = %s AND (name IS DISTINCT FROM coalesce(%s, name) OR email IS DISTINCT FROM coalesce(%s, email))""",
                 (name, email, row["id"], name, email))
    return row["id"], False


if __name__ == "__main__":
    main()
