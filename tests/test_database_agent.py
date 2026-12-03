"""
Unit Tests for S3-04: DatabaseAgent local Ollama SQL generation and schema validation.
Sorumlu: Mahmut Karaalioğlu (Database Agent — llama3.2:3b)
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.agents.database_agent import (
    DatabaseAgent,
    ModelOutputError,
    OllamaCallError,
    extract_sql,
    validate_sql_schema,
)

VALID_SQL_REPLY = """Here is the relational database schema for the project:

```sql
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL UNIQUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    content TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_documents_user ON documents(user_id);
```
Hope this helps!
"""

SAMPLE_DB_TASK = {
    "task_id": "task-db-1",
    "title": "Database Schema & Migration Definition",
    "category": "DATABASE",
    "description": "Design SQL schemas, tables, relationships, and indices for the system.",
    "dependencies": ["task-req-1"],
    "required_specialty": "database",
    "context_artifacts": {"project_title": "Document Manager"},
}


def fixed_llm_reply(text: str):
    calls = []

    def client(prompt: str) -> str:
        calls.append(prompt)
        return text

    client.calls = calls
    return client


def failing_llm_client(error_type: str):
    def client(prompt: str):
        raise OllamaCallError(f"Simulated {error_type}", error_type=error_type)

    return client


class TestSqlExtractionAndValidation(unittest.TestCase):

    def test_extract_sql_from_fenced_block(self):
        sql = extract_sql(VALID_SQL_REPLY)
        self.assertIn("CREATE TABLE IF NOT EXISTS users", sql)
        self.assertNotIn("```", sql)
        self.assertNotIn("Hope this helps!", sql)

    def test_extract_sql_without_fences(self):
        raw = "CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT);"
        self.assertEqual(extract_sql(raw), raw)

    def test_extract_sql_empty_raises(self):
        for empty in ("", "   \n\t", None):
            with self.assertRaises(ModelOutputError):
                extract_sql(empty)

    def test_validate_valid_sql_returns_objects(self):
        sql = extract_sql(VALID_SQL_REPLY)
        objs = validate_sql_schema(sql)
        self.assertIn("users", objs["tables"])
        self.assertIn("documents", objs["tables"])
        self.assertIn("idx_documents_user", objs["indexes"])

    def test_validate_syntax_error_raises(self):
        broken = "CREATE TABLE broken (id INTEGER PRIMARY"
        with self.assertRaises(ModelOutputError) as ctx:
            validate_sql_schema(broken)
        self.assertIn("geçerli SQLite SQL değil", str(ctx.exception))

    def test_validate_no_tables_created_raises(self):
        queries_only = "SELECT 1 + 1;"
        with self.assertRaises(ModelOutputError) as ctx:
            validate_sql_schema(queries_only)
        self.assertIn("hiçbir tablo oluşturmuyor", str(ctx.exception))

    def test_validate_forbidden_statements_denied(self):
        forbidden_payloads = [
            "ATTACH DATABASE 'evil.db' AS evil; CREATE TABLE evil.t (x INT);",
            "PRAGMA writable_schema = 1; CREATE TABLE t (x INT);",
            "VACUUM; CREATE TABLE t (x INT);",
            "DETACH DATABASE evil; CREATE TABLE t (x INT);",
        ]
        for payload in forbidden_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ModelOutputError) as ctx:
                    validate_sql_schema(payload)
                self.assertIn("izin verilmeyen ifade", str(ctx.exception).lower())

    def test_validate_rejects_check_constraints_by_default(self):
        check_payloads = [
            "CREATE TABLE orders (id INTEGER PRIMARY KEY, status TEXT CHECK (status IN ('open', 'closed')));",
            "CREATE TABLE items (id INTEGER PRIMARY KEY, price REAL, CONSTRAINT chk_p CHECK(price > 0));",
            "CREATE TABLE users (id INTEGER PRIMARY KEY, age INTEGER CHECK\n  (age >= 18));",
            "CREATE TABLE broken (id INTEGER PRIMARY KEY, status TEXT CHECK (status IN ('a', 'b') NOT NULL);",
        ]
        for payload in check_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ModelOutputError) as ctx:
                    validate_sql_schema(payload)
                self.assertIn("CHECK", str(ctx.exception))

    def test_validate_allows_check_in_identifiers_comments_strings_and_opt_in(self):
        safe_sql = """
        -- Do NOT use CHECK (x > 0) here
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY,
            check_in_date TEXT NOT NULL,
            note TEXT DEFAULT 'check(ok)'
        );
        """
        objs = validate_sql_schema(safe_sql)
        self.assertEqual(objs["tables"], ["bookings"])

        with_check = "CREATE TABLE t (id INTEGER PRIMARY KEY, s TEXT CHECK (s IN ('a', 'b')));"
        objs_allowed = validate_sql_schema(with_check, allow_check=True)
        self.assertEqual(objs_allowed["tables"], ["t"])


class TestDatabaseAgentExecution(unittest.TestCase):

    def test_successful_ollama_execution(self):
        client = fixed_llm_reply(VALID_SQL_REPLY)
        agent = DatabaseAgent(use_ollama=True, llm_client=client)

        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(len(client.calls), 1)
        self.assertIn("users", result.output_artifacts["tables_designed"])
        self.assertIn("documents", result.output_artifacts["tables_designed"])
        self.assertEqual(result.output_artifacts["generation_mode"], "ollama")
        self.assertEqual(result.output_artifacts["model_used"], "llama3.2:3b")

        files = result.output_artifacts.get("files", [])
        self.assertEqual(len(files), 1)
        self.assertTrue(files[0]["filename"].endswith(".sql"))
        self.assertIn("CREATE TABLE IF NOT EXISTS users", files[0]["content"])

    def test_broken_model_output_fails_task(self):
        # Case 1: Plain text / invalid SQL syntax
        client_syntax = fixed_llm_reply("Sorry, I cannot generate database schemas.")
        agent_syntax = DatabaseAgent(use_ollama=True, llm_client=client_syntax)
        result_syntax = agent_syntax.execute_task(SAMPLE_DB_TASK)
        self.assertEqual(result_syntax.status, "FAILED")
        self.assertIn("geçerli SQLite SQL değil", result_syntax.error_message)

        # Case 2: Valid SQL syntax but no table created
        client_no_table = fixed_llm_reply("SELECT 1 + 1;")
        agent_no_table = DatabaseAgent(use_ollama=True, llm_client=client_no_table)
        result_no_table = agent_no_table.execute_task(SAMPLE_DB_TASK)
        self.assertEqual(result_no_table.status, "FAILED")
        self.assertIn("hiçbir tablo oluşturmuyor", result_no_table.error_message)

    def test_ollama_unavailable_with_fallback_enabled(self):
        client = failing_llm_client("CONNECTION_REFUSED")
        agent = DatabaseAgent(use_ollama=True, fallback_enabled=True, llm_client=client)

        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(result.output_artifacts["generation_mode"], "fallback")
        self.assertIn("users", result.output_artifacts["tables_designed"])
        self.assertEqual(result.output_artifacts["status"], "DATABASE_SCHEMA_FALLBACK")
        self.assertEqual(result.output_artifacts["fallback_reason"], "CONNECTION_REFUSED")

    def test_ollama_unavailable_with_fallback_disabled_raises(self):
        client = failing_llm_client("TIMEOUT")
        agent = DatabaseAgent(use_ollama=True, fallback_enabled=False, llm_client=client)

        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "FAILED")
        self.assertIn("Simulated TIMEOUT", result.error_message)

    def test_ollama_disabled_returns_template(self):
        agent = DatabaseAgent(use_ollama=False)
        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(result.output_artifacts["generation_mode"], "template")
        self.assertIn("users", result.output_artifacts["tables_designed"])

    def test_build_prompt_explicitly_forbids_check_constraints(self):
        agent = DatabaseAgent(use_ollama=False)
        prompt = agent.build_prompt(SAMPLE_DB_TASK)
        self.assertIn("Do NOT use CHECK constraints", prompt)
        self.assertNotIn("CHECK and FOREIGN KEY", prompt)

    def test_check_violation_is_caught_and_retried_until_clean(self):
        bad_with_check = """```sql
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('open', 'closed'))
);
```"""
        replies = iter([bad_with_check, VALID_SQL_REPLY])
        calls = []

        def sequence_client(prompt: str) -> str:
            calls.append(prompt)
            return next(replies)

        agent = DatabaseAgent(use_ollama=True, llm_client=sequence_client, max_validation_retries=2)
        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(len(calls), 2)
        self.assertIn("CHECK", calls[1])
        self.assertIn("orders", calls[1])
        self.assertEqual(result.output_artifacts["validation_retries"], 1)
        self.assertNotIn("CHECK", result.output_artifacts["generated_sql"].upper())
        self.assertTrue(any("CHECK" in line for line in result.logs))

    def test_check_violation_fails_after_exhausting_retries(self):
        always_check = fixed_llm_reply(
            "```sql\nCREATE TABLE items (id INTEGER PRIMARY KEY, qty INTEGER CHECK (qty > 0));\n```"
        )
        agent = DatabaseAgent(use_ollama=True, llm_client=always_check, max_validation_retries=2)
        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "FAILED")
        self.assertEqual(len(always_check.calls), 3)
        self.assertIn("CHECK", result.error_message)

    def test_syntax_error_is_caught_and_retried_until_valid(self):
        replies = iter(["```sql\nCREATE TABLE broken (id INTEGER PRIMARY\n```", VALID_SQL_REPLY])
        calls = []

        def sequence_client(prompt: str) -> str:
            calls.append(prompt)
            return next(replies)

        agent = DatabaseAgent(use_ollama=True, llm_client=sequence_client, max_validation_retries=1)
        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(len(calls), 2)
        self.assertEqual(result.output_artifacts["validation_retries"], 1)

    def test_no_such_column_error_shows_failing_statement_and_tables_then_retries(self):
        gym_bad_sql = """```sql
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    plan_name TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memberships_user ON memberships(user_id);
```"""
        gym_fixed_sql = """```sql
CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY,
    full_name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY,
    member_id INTEGER NOT NULL REFERENCES members(id),
    plan_name TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memberships_member ON memberships(member_id);
```"""
        replies = iter([gym_bad_sql, gym_fixed_sql])
        calls = []

        def sequence_client(prompt: str) -> str:
            calls.append(prompt)
            return next(replies)

        agent = DatabaseAgent(use_ollama=True, llm_client=sequence_client, max_validation_retries=2)
        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(len(calls), 2)
        self.assertIn("no such column: user_id", calls[1])
        self.assertIn("idx_memberships_user", calls[1])
        self.assertIn("memberships(id, member_id, plan_name)", calls[1])
        self.assertIn("CREATE INDEX or FOREIGN KEY", calls[1])
        self.assertEqual(result.output_artifacts["validation_retries"], 1)
        self.assertIn("idx_memberships_member", result.output_artifacts["indexes_created"])

    def test_no_such_table_error_is_shown_and_retried_until_valid(self):
        bad_table_sql = """```sql
CREATE TABLE IF NOT EXISTS members (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_ghost ON ghost_table(member_id);
```"""
        replies = iter([bad_table_sql, VALID_SQL_REPLY])
        calls = []

        def sequence_client(prompt: str) -> str:
            calls.append(prompt)
            return next(replies)

        agent = DatabaseAgent(use_ollama=True, llm_client=sequence_client, max_validation_retries=2)
        result = agent.execute_task(SAMPLE_DB_TASK)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(len(calls), 2)
        self.assertIn("no such table", calls[1])
        self.assertIn("ghost_table", calls[1])
        self.assertIn("idx_ghost", calls[1])
        self.assertIn("members(id, name)", calls[1])
        self.assertEqual(result.output_artifacts["validation_retries"], 1)

    def test_missing_contract_relation_columns_are_caught_and_retried(self):
        contract = {
            "entities": [
                {"name": "User", "table": "users", "fields": [
                    {"name": "id", "type": "integer"}, {"name": "username", "type": "text"},
                    {"name": "password", "type": "text"},
                ]},
                {"name": "Recipe", "table": "recipes", "fields": [
                    {"name": "id", "type": "integer"}, {"name": "user_id", "type": "integer"},
                    {"name": "title", "type": "text"},
                ]},
                {"name": "Event", "table": "events", "fields": [
                    {"name": "id", "type": "integer"}, {"name": "user_id", "type": "integer"},
                    {"name": "title", "type": "text"},
                ]},
            ]
        }
        task = dict(SAMPLE_DB_TASK, context_artifacts={"project_title": "Community", "shared_contract": contract})
        # Attempt 1 drops user_id from recipes and events (real bug from recipes/events tests)
        missing_user_id_sql = """```sql
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT NOT NULL, password_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS recipes (id INTEGER PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, title TEXT NOT NULL);
```"""
        # Attempt 2 includes user_id on both tables (and password_hash satisfies password)
        complete_sql = """```sql
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT NOT NULL, password_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS recipes (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    title TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_recipes_user ON recipes(user_id);
CREATE INDEX IF NOT EXISTS idx_events_user ON events(user_id);
```"""
        replies = iter([missing_user_id_sql, complete_sql])
        calls = []

        def sequence_client(prompt: str) -> str:
            calls.append(prompt)
            return next(replies)

        agent = DatabaseAgent(use_ollama=True, llm_client=sequence_client, max_validation_retries=2)
        result = agent.execute_task(task)

        self.assertEqual(result.status, "SUCCESS")
        self.assertEqual(len(calls), 2)
        # First prompt explicitly lists required tables and user_id
        self.assertIn("recipes: id (integer), user_id (integer), title (text)", calls[0])
        # Retry prompt specifically flags missing user_id on both recipes and events
        self.assertIn("recipes", calls[1])
        self.assertIn("events", calls[1])
        self.assertIn("user_id", calls[1])
        self.assertEqual(result.output_artifacts["validation_retries"], 1)

    def test_missing_contract_table_raises_validation_error(self):
        contract = {
            "entities": [
                {"name": "User", "table": "users", "fields": ["id", "username"]},
                {"name": "Event", "table": "events", "fields": ["id", "user_id", "title"]},
            ]
        }
        only_users = "CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, username TEXT);"
        with self.assertRaises(ModelOutputError) as ctx:
            validate_sql_schema(only_users, shared_contract=contract)
        self.assertIn("eksik tablo 'events'", str(ctx.exception))
        self.assertIn("user_id", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
