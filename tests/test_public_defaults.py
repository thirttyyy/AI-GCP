"""Checks for the public demo. No real endpoint, deployments or credentials required."""
import os
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from app.agent.llm_base import LLMFailure
from app.agent.llm_client import LLMClient, probe
from app.config import Settings


def isolated_settings(**values):
    with patch.dict(os.environ, {}, clear=True):
        return Settings(_env_file=None, **values)


class TestDemoSettings(unittest.TestCase):
    def test_blank_keys_are_ephemeral(self):
        a = isolated_settings()
        b = isolated_settings(secret_key="")
        self.assertTrue(a.secret_key and b.secret_key)
        self.assertNotEqual(a.secret_key, b.secret_key)
        self.assertEqual(isolated_settings(secret_key=a.secret_key).secret_key, a.secret_key)

    def test_configuration_is_not_serialized(self):
        cfg = isolated_settings(
            llm_base_url="https://model.example.invalid/v1", llm_api_key="placeholder",
            llm_review_model="review",
        )
        self.assertTrue(cfg.llm_configured)
        for key in ("secret_key", "llm_api_key", "llm_base_url", "database_url"):
            self.assertNotIn(key, cfg.model_dump())
            self.assertNotIn(getattr(cfg, key), repr(cfg))

    def test_model_calls_never_leave_the_process_by_default(self):
        with patch.object(httpx.Client, "send", side_effect=AssertionError("network call")):
            for overrides in ({}, {"llm_api_key": "placeholder", "llm_review_model": "review"},
                              {"llm_base_url": "https://model.example.invalid", "llm_api_key": "placeholder"}):
                cfg = isolated_settings(**overrides)
                self.assertEqual(cfg.llm_cache, "off")
                self.assertFalse(cfg.llm_configured)
                self.assertEqual(probe(cfg)["review"]["code"], "NOT_CONFIGURED")
                client = LLMClient(cfg)
                try:
                    with self.assertRaises(LLMFailure):
                        client.complete([])
                    with self.assertRaises(LLMFailure):
                        list(client.stream([]))
                finally:
                    client.close()

    def test_unsafe_or_malformed_settings_are_rejected(self):
        for url in ("file:///abc", "https://user@example.invalid", "https://example.invalid/?key=private"):
            with self.assertRaises(ValidationError):
                isolated_settings(llm_base_url=url)
        with self.assertRaises(ValidationError):
            isolated_settings(permission_mode="unknown")

    def test_model_selection_and_provider_errors(self):
        cfg = isolated_settings(llm_base_url="https://model.example.invalid/v1", llm_api_key="placeholder",
                                llm_review_model="review", llm_extract_model="extract")
        client = LLMClient(cfg)
        try:
            self.assertEqual(client.model_for("ae_extract"), "extract")
            self.assertEqual(client.model_for("visit_qc"), "review")
            response = httpx.Response(403, json={"error": {"message": "provider echoed sensitive input"}})
            with patch.object(client.http, "post", return_value=response):
                with self.assertRaises(LLMFailure) as caught:
                    client.complete([], retries=0)
            self.assertEqual(caught.exception.detail, "HTTP 403")
        finally:
            client.close()


class TestJobErrors(unittest.TestCase):
    def test_only_explicit_job_messages_are_sent_to_the_browser(self):
        from app.services import jobs

        def unexpected(job):
            job.progress("read", "running")
            raise OSError("private server detail")

        def expected(job):
            raise jobs.JobError("Check the draft")

        with self.assertLogs(jobs.log, level="WARNING"):
            failed = jobs.start("demo", "user", [("read", "Read")], unexpected, inline=True)
            known = jobs.start("demo", "user", [], expected, inline=True)
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.steps[0]["status"], "failed")
        self.assertNotIn("private server detail", str(failed.as_dict()))
        self.assertIn(failed.id, failed.error)
        self.assertEqual(known.error, "Check the draft")


class TestDatabaseStartup(unittest.TestCase):
    def test_incompatible_database_is_left_untouched(self):
        from sqlalchemy import create_engine, text

        with patch.dict(os.environ, {"DATABASE_URL": "sqlite:///:memory:"}):
            from app import db

        engine = create_engine("sqlite:///:memory:")
        try:
            with engine.begin() as conn:
                conn.execute(text("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)"))
                conn.execute(text("INSERT INTO unrelated VALUES (42)"))
            with patch.object(db, "engine", engine), self.assertRaisesRegex(RuntimeError, "数据库版本"):
                db.init_db()
            with engine.connect() as conn:
                self.assertEqual(conn.scalar(text("SELECT id FROM unrelated")), 42)
        finally:
            engine.dispose()
