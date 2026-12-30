"""数据库引擎与会话（SQLAlchemy 2.0）。原型用 SQLite，产品期换 PostgreSQL，模型不变。

移植自 allMessAI app/db.py。增加：
- 相对路径的 SQLite 文件放在项目根目录下，并自动建目录。
- SQLite 打开外键约束与 WAL。
- 稽查表 audit_events 在数据库层面只追加：建表后加触发器，任何 UPDATE / DELETE 都会被拒绝。
  （ORM 层另有一道检查，见 models.py。）
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def _database_url() -> str:
    url = get_settings().database_url
    prefix = "sqlite:///"
    if url.startswith(prefix) and url != "sqlite:///:memory:":
        p = Path(url[len(prefix):])
        if not p.is_absolute():
            p = get_settings().resolve(str(p))
        p.parent.mkdir(parents=True, exist_ok=True)
        return prefix + p.as_posix()
    return url


DATABASE_URL = _database_url()
IS_SQLITE = DATABASE_URL.startswith("sqlite")
_kwargs: dict = {"future": True}
if IS_SQLITE:
    _kwargs["connect_args"] = {"check_same_thread": False}
else:
    _kwargs["pool_pre_ping"] = True
engine = create_engine(DATABASE_URL, **_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _record) -> None:  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA journal_mode=WAL")
        cur.close()


AUDIT_TRIGGERS = (
    """CREATE TRIGGER IF NOT EXISTS audit_events_no_update BEFORE UPDATE ON audit_events
       BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS audit_events_no_delete BEFORE DELETE ON audit_events
       BEGIN SELECT RAISE(ABORT, 'audit_events is append-only'); END""",
)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _stamped_version() -> str | None:
    from sqlalchemy import inspect
    if "meta" not in inspect(engine).get_table_names():
        return None
    with engine.connect() as conn:
        row = conn.execute(text("SELECT value FROM meta WHERE key = 'schema_version'")).first()
    return row[0] if row else None


def init_db() -> None:
    """Only initialize an empty database or open the matching schema.

    Never drop existing tables during startup. The operator can preserve an old
    volume and run the demo against a new, empty database instead.
    """
    from sqlalchemy import inspect

    from app import models

    has_tables = bool(inspect(engine).get_table_names())
    if has_tables and _stamped_version() != models.SCHEMA_VERSION:
        raise RuntimeError(
            "数据库版本与当前代码不匹配，已停止启动并保留原数据。"
            "请先备份，再选择空数据库或新卷运行演示。参见 deploy/DEPLOY.md。"
        )
    Base.metadata.create_all(engine)
    with engine.begin() as conn:
        if IS_SQLITE:
            for ddl in AUDIT_TRIGGERS:
                conn.execute(text(ddl))
        if not has_tables:
            conn.execute(text("INSERT INTO meta (key, value) VALUES ('schema_version', :v)"),
                         {"v": models.SCHEMA_VERSION})


KEEP_ON_RESET = ("llm_cache", "meta")   # 显式重置保留演示缓存和表结构版本


def drop_all(*, keep_cache: bool = True) -> None:
    """仅用于重置演示数据：触发器随表一起删除。"""
    from app import models  # noqa: F401

    tables = [t for t in Base.metadata.sorted_tables if not (keep_cache and t.name in KEEP_ON_RESET)]
    Base.metadata.drop_all(engine, tables=tables)
