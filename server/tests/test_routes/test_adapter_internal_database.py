"""Regression tests for GHSA-v8m8-2f8v-rcqg.

An operator pointed an adapter at ORBIT's own SQLite file and read an admin's
session token from it. Each layer of the fix is tested on its own.
"""

import os
import sqlite3
from types import SimpleNamespace

import pytest
from datasources.implementations.relational.duckdb_datasource import DuckDBDatasource
from datasources.implementations.relational.sqlite_datasource import SQLiteDatasource
from fastapi.testclient import TestClient
from retrievers.implementations.intent.intent_duckdb_retriever import IntentDuckDBRetriever
from retrievers.implementations.intent.intent_sqlite_retriever import IntentSQLiteRetriever
from retrievers.implementations.qa.qa_sql_retriever import QASSQLRetriever
from services.auth_service import AuthService
from services.loader.adapter_loader import AdapterLoader
from services.sqlite_service import SQLiteService
from tests.test_routes.test_admin_adapter_secret_guards import PLAIN, _build_app, _put_file
from utils.internal_files import refuse_internal_database, refuse_uploaded_templates

POC_TABLE = (
    "(select json_extract('{}', 'LEAK<' || (select token from sessions limit 1) || '>') as question, "
    "1 as id, 1 as answer, 1 as content, 1 as title)"
)


@pytest.fixture
def orbit_db(tmp_path):
    path = tmp_path / "orbit.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sessions (token TEXT)")
    conn.commit()
    conn.close()
    return path


def _config(orbit_db, database=None, datasource="sqlite", **adapter_config):
    return {
        "internal_services": {
            "backend": {"type": "sqlite", "sqlite": {"database_path": str(orbit_db)}},
            "sqlite_cache": {"database_path": str(orbit_db.parent / "cache.db")},
        },
        "datasources": {datasource: {"database": str(database or orbit_db)}},
        "adapter_config": adapter_config,
    }


# --- admin routes ---------------------------------------------------------------

ADAPTER = """adapters:
  - name: a1
    enabled: true
    type: retriever
    datasource: sqlite
    adapter: qa
    implementation: retrievers.implementations.qa.QASSQLRetriever
    database: /data/faq.db
    config:
      confidence_threshold: 0.4
      table: city
"""


@pytest.mark.parametrize("roles,expected", [(["operator"], 403), (["admin"], 200)])
def test_import_with_database_is_admin_only(tmp_path, roles, expected):
    app, adapters_dir = _build_app(tmp_path, roles)
    with TestClient(app) as client:
        resp = client.post("/admin/adapters/import", json={"content": ADAPTER, "register": False})
    assert resp.status_code == expected, resp.text
    assert (adapters_dir / "a1.yaml").exists() is (expected == 200)


@pytest.mark.parametrize("line", ["    database: orbit.db\n", "    config:\n      database: orbit\n"])
def test_operator_cannot_add_database(tmp_path, line):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    base = PLAIN.split("    config:\n")[0]
    (adapters_dir / "http-plain.yaml").write_text(base, encoding="utf-8")
    with TestClient(app) as client:
        resp = _put_file(client, "http-plain.yaml", base + line)
    assert resp.status_code == 403, resp.text
    assert "database" in resp.json()["detail"]


def test_operator_can_edit_other_fields_but_not_change_database(tmp_path):
    app, adapters_dir = _build_app(tmp_path, ["operator"])
    (adapters_dir / "http-plain.yaml").write_text(ADAPTER, encoding="utf-8")
    with TestClient(app) as client:
        assert _put_file(client, "http-plain.yaml", ADAPTER.replace("0.4", "0.6")).status_code == 200
        assert _put_file(client, "http-plain.yaml", ADAPTER.replace("faq.db", "orbit.db")).status_code == 403


@pytest.mark.parametrize("replacement", ["", "    database: null\n", "    database: {}\n"])
@pytest.mark.parametrize("roles,expected", [(["operator"], 403), (["admin"], 200)])
def test_removing_database_is_admin_only(tmp_path, roles, expected, replacement):
    app, adapters_dir = _build_app(tmp_path, roles)
    (adapters_dir / "http-plain.yaml").write_text(ADAPTER, encoding="utf-8")
    with TestClient(app) as client:
        resp = _put_file(client, "http-plain.yaml", ADAPTER.replace("    database: /data/faq.db\n", replacement))
    assert resp.status_code == expected, resp.text


# --- ORBIT's own files ------------------------------------------------------------

@pytest.mark.parametrize("spell", [
    lambda p: str(p),
    lambda p: f"{p.parent}/x/../{p.name}",
    lambda p: f"file:{p}",
    lambda p: f"file:{str(p).replace('orbit', '%6frbit')}",
    lambda p: f"sqlite:{p}",
    lambda p: str(p.parent / "cache.db"),
    lambda p: os.path.relpath(p),
])
def test_internal_files_are_refused(orbit_db, spell):
    with pytest.raises(ValueError):
        refuse_internal_database(spell(orbit_db), _config(orbit_db))


@pytest.mark.parametrize("link", [os.symlink, os.link])
def test_links_to_internal_database_are_refused(orbit_db, tmp_path, link):
    link(orbit_db, tmp_path / "other.db")
    with pytest.raises(ValueError):
        refuse_internal_database(tmp_path / "other.db", _config(orbit_db))


def test_default_internal_paths_are_refused_and_others_allowed(orbit_db):
    for name in ("orbit.db", "orbit_cache.db"):
        with pytest.raises(ValueError):
            refuse_internal_database(name, {})
    for name in (":memory:", "examples/sqlite/sqlite_db", "analytics.duckdb"):
        refuse_internal_database(name, _config(orbit_db))


@pytest.mark.asyncio
@pytest.mark.parametrize("cls,name", [(SQLiteDatasource, "sqlite"), (DuckDBDatasource, "duckdb")])
async def test_datasource_refuses_internal_database(orbit_db, cls, name):
    with pytest.raises(ValueError, match="own database"):
        await cls(_config(orbit_db, datasource=name)).initialize()


@pytest.mark.asyncio
@pytest.mark.parametrize("cls,name", [(IntentSQLiteRetriever, "sqlite"), (IntentDuckDBRetriever, "duckdb")])
async def test_intent_retriever_refuses_internal_database(orbit_db, cls, name):
    config = _config(orbit_db, datasource=name)
    retriever = SimpleNamespace(
        config=config, datasource_config=config["datasources"][name], connection_params={},
        resolve_file_database_path=lambda datasource_config, _params: datasource_config["database"],
        read_only=True, access_mode=None, threads=None,
    )
    with pytest.raises(ValueError, match="own database"):
        await cls.create_connection(retriever)


# --- table name -------------------------------------------------------------------

@pytest.fixture
def faq_db(tmp_path):
    path = tmp_path / "faq.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE city (id INTEGER, question TEXT, answer TEXT)")
    conn.execute("INSERT INTO city VALUES (1, 'parking permit', 'Ask city hall')")
    conn.execute("CREATE VIEW city_view AS SELECT * FROM city")
    conn.commit()
    conn.close()
    return path


def _qa(orbit_db, faq_db, table):
    config = _config(orbit_db, faq_db, table=table, confidence_threshold=0)
    return QASSQLRetriever(config=config, datasource=SQLiteDatasource(config))


@pytest.mark.asyncio
@pytest.mark.parametrize("table", [POC_TABLE, "missing", "city WHERE 1=1 --", "city\n"])
async def test_qa_retriever_does_not_load_with_bad_table(orbit_db, faq_db, table):
    retriever = _qa(orbit_db, faq_db, table)
    with pytest.raises(ValueError):
        await retriever.initialize()


@pytest.mark.asyncio
@pytest.mark.parametrize("table", ["city", "CITY", "city_view"])
async def test_qa_retriever_still_answers(orbit_db, faq_db, table):
    retriever = _qa(orbit_db, faq_db, table)
    await retriever.initialize()
    results = await retriever.get_relevant_context("parking permit")
    assert "Ask city hall" in str(results)


# --- uploaded template files --------------------------------------------------------

@pytest.mark.parametrize("build", [
    lambda p: {"template_library_path": p},
    lambda p: {"template_library_path": ["examples/ok.yaml", p]},
    lambda p: {"domain_config_path": p},
    lambda p: {"cross_adapter": {"template_library_path": [p]}},
])
def test_templates_in_upload_directory_are_refused(tmp_path, build):
    config = {"files": {"storage_root": str(tmp_path / "uploads")}}
    with pytest.raises(ValueError, match="upload directory"):
        refuse_uploaded_templates(build(str(tmp_path / "uploads" / "k" / "f" / "t.txt")), config)
    refuse_uploaded_templates(build("examples/templates.yaml"), config)


def test_loader_refuses_uploaded_templates(tmp_path):
    config = {"files": {"storage_root": str(tmp_path)}}
    loader = AdapterLoader(config, None, None, None, None)
    with pytest.raises(ValueError, match="upload directory"):
        loader._create_adapter_sync("a", {
            "implementation": "retrievers.implementations.intent.IntentDuckDBRetriever",
            "datasource": "duckdb", "adapter": "intent",
            "config": {"template_library_path": str(tmp_path / "t.txt")},
        })


# --- stored tokens --------------------------------------------------------------------

@pytest.mark.asyncio
async def test_stored_tokens_are_not_usable(tmp_path):
    config = {
        "general": {},
        "auth": {"default_admin_username": "admin", "default_admin_password": "admin12345"},
        "internal_services": {"backend": {"type": "sqlite", "sqlite": {"database_path": str(tmp_path / "auth.db")}}},
    }
    database = SQLiteService(config)
    auth = AuthService(config, database)
    await auth.initialize()
    try:
        user = await database.find_one("users", {"username": "admin"})
        token = await auth.create_session(user)
        pending = await auth._create_mfa_pending(user)
        stored = (await database.find_one("sessions", {"user_id": user["_id"]}))["token"]
        stored_pending = (await database.find_one("mfa_pending", {"user_id": user["_id"]}))["token"]

        assert stored != token and stored_pending != pending
        assert (await auth.validate_token(token))[0]
        assert not (await auth.validate_token(stored))[0]
        assert await auth.peek_mfa_pending_user_id(pending) == str(user["_id"])
        assert await auth.peek_mfa_pending_user_id(stored_pending) is None
        assert await auth.logout(token)
        assert not (await auth.validate_token(token))[0]
    finally:
        database.close()
