"""Create a new install's database login and database, and write its connection to the
install's .env (docs/separate_installs_plan.md, step 4).

Run it yourself, from the repository, without SUNSTONE_INSTALL_DIR set:

    .venv\\Scripts\\python.exe scripts\\create_install_database.py C:\\SunstoneTenants\\demo sunstone_demo

It asks for the new login's password, which goes only to PostgreSQL and the install's .env. It
connects with the repository install's DATABASE_URL, whose role must be able to create roles
and databases, and runs:

    CREATE ROLE <name> LOGIN PASSWORD '...'
    CREATE DATABASE <name> OWNER <name>
    REVOKE CONNECT ON DATABASE <name> FROM PUBLIC
    REVOKE CONNECT ON DATABASE <repository install's database> FROM PUBLIC

The login is not a superuser, so it reaches only databases open to every login. The last
statement closes the repository install's database to other logins; a superuser still
connects. It refuses to run if the login or the database already exists.
"""

from __future__ import annotations

import argparse
import getpass
import logging
import re
import sys
from pathlib import Path
from urllib.parse import quote

import psycopg
from dotenv import set_key
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from sunstone.config import INSTALL_DIR, Settings

logger = logging.getLogger("create_install_database")

# A plain PostgreSQL name: no quoting needed, and safe in a URL.
NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,62}$")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("install_dir", type=Path, help="The install folder, holding .env.")
    parser.add_argument("name", help="The login and database name, such as sunstone_demo.")
    arguments = parser.parse_args()

    if INSTALL_DIR is not None:
        parser.error("Unset SUNSTONE_INSTALL_DIR: this uses the repository install's database.")
    if not NAME_PATTERN.match(arguments.name):
        parser.error("The name must be lower case letters, digits and _, starting with a letter.")
    env_path = arguments.install_dir.resolve() / ".env"
    if not env_path.exists():
        parser.error(f"{env_path} does not exist. Copy install_template\\.env.example there.")

    admin_url = Settings.from_env().require_database_url()
    admin = conninfo_to_dict(admin_url)
    repository_database = admin.get("dbname")
    if not repository_database:
        parser.error("The repository's DATABASE_URL names no database.")

    password = getpass.getpass(f"Password for the new login {arguments.name}: ")
    if not password or password != getpass.getpass("The same password again: "):
        logger.error("The passwords were empty or did not match. Nothing was created.")
        return 1

    name = sql.Identifier(arguments.name)
    with psycopg.connect(admin_url, autocommit=True) as conn:
        for kind, query in (
            ("login", "SELECT 1 FROM pg_roles WHERE rolname = %s"),
            ("database", "SELECT 1 FROM pg_database WHERE datname = %s"),
        ):
            if conn.execute(query, (arguments.name,)).fetchone():
                logger.error("A %s named %s already exists. Nothing was created.", kind, name)
                return 1
        conn.execute(
            sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(name, sql.Literal(password))
        )
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(name, name))
        conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(name))
        conn.execute(
            sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(
                sql.Identifier(repository_database)
            )
        )
    logger.info("Created the login and database %s.", arguments.name)
    logger.info(
        "Closed the databases %s and %s to other logins.", arguments.name, repository_database
    )

    install_url = (
        f"postgresql://{arguments.name}:{quote(password, safe='')}@"
        f"{admin.get('host', 'localhost')}:{admin.get('port', '5432')}/{arguments.name}"
    )
    set_key(env_path, "DATABASE_URL", install_url, quote_mode="never")
    logger.info("Wrote DATABASE_URL for %s to %s.", arguments.name, env_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
